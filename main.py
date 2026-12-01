import socket
import threading

# Initialize Socket settings and stuff
# 11197 is the official PG port.
PORT = 11197  # !!!9& === !!!PG

# How long to wait for someone to answer a handshake before hanging up.
HANDSHAKE_TIMEOUT = 10.0
# Long downloads get a little more patience than handshakes.
SITE_TIMEOUT = 30.0

# Nobody needs a site bigger than this, and 50 MB of "TEST SUCCESSFUL" is a lie.
SITE_BYTES_LIMIT = 1024 * 1024

# User Site Data. This is what other people get when they run `view`.
usersitedata = "TEST SUCESSFULL"

myHostname = socket.gethostname()
myIP = None  # filled in by detect_local_ip()

# Only one chat at a time. The slot is guarded so two people can't both be "1"'d.
activechat = None
activechat_lock = threading.Lock()


def detect_local_ip():
    """Find the IP we actually reach the network with, not 127.0.1.1."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))  # UDP connect sends no packets, it just picks a route
        return probe.getsockname()[0]
    except OSError:
        pass
    finally:
        probe.close()
    try:
        return socket.gethostbyname(myHostname)
    except OSError:
        return "127.0.0.1"


def send_line(sock, text):
    sock.sendall((text + "\n").encode("utf-8"))


def close_quietly(sock):
    try:
        sock.close()
    except OSError:
        pass


class LineReader:
    """Newline-framed UTF-8 reads from one socket.

    Keeps its own buffer so reading a line and then a byte count (the SITE
    payload) doesn't lose whatever arrived in the same packet.
    """

    def __init__(self, sock):
        self.sock = sock
        self.buffer = b""

    def read_line(self):
        while b"\n" not in self.buffer:
            chunk = self.sock.recv(4096)
            if not chunk:
                if not self.buffer:
                    return None
                line, self.buffer = self.buffer, b""
                return line.decode("utf-8", "replace").rstrip("\r")
            self.buffer += chunk
        line, _, self.buffer = self.buffer.partition(b"\n")
        return line.decode("utf-8", "replace").rstrip("\r")

    def read_exactly(self, count):
        while len(self.buffer) < count:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError(f"connection closed with {len(self.buffer)} of {count} bytes")
            self.buffer += chunk
        data, self.buffer = self.buffer[:count], self.buffer[count:]
        return data


class ChatSession:
    """A live chat over one socket: reads in a thread, writes from the prompt."""

    def __init__(self, sock, reader, peer_ip):
        self.sock = sock
        self.reader = reader
        self.peer_ip = peer_ip
        self.closed = False

    def start(self):
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self):
        while not self.closed:
            try:
                line = self.reader.read_line()
            except OSError:
                line = None
            if line is None:
                print(f"\n{self.peer_ip} left the chat. Rude.")
                self.close()
                return
            if line == "QUIT":
                print(f"\n{self.peer_ip} ended the chat.")
                self.close()
                return
            if line.startswith("MSG "):
                print(f"\n{self.peer_ip}: {line[4:]}")
            else:
                print(f"\n{self.peer_ip}: {line}")

    def send(self, text):
        send_line(self.sock, "MSG " + text)

    def end(self):
        """Hang up politely, then close."""
        if self.closed:
            return
        try:
            send_line(self.sock, "QUIT")
        except OSError:
            pass
        print("You ended the chat.")
        self.close()

    def close(self):
        global activechat
        if self.closed:
            return
        self.closed = True
        close_quietly(self.sock)
        with activechat_lock:
            if activechat is self:
                activechat = None


def check_sitehost(listener):
    """Accept loop. Runs in the background for the life of the program."""
    while True:
        try:
            clientsocket, clientaddress = listener.accept()
        except OSError as error:
            print("Stopped listening:", error)
            return
        try:
            handle_connection(clientsocket, clientaddress)
        except Exception as error:
            print(f"Connection from {clientaddress[0]} failed: {error}")
            close_quietly(clientsocket)


def handle_connection(clientsocket, clientaddress):
    peer_ip = clientaddress[0]
    reader = LineReader(clientsocket)
    clientsocket.settimeout(HANDSHAKE_TIMEOUT)

    # Read the greeting exactly once. The old code called recv() twice and ate it.
    request = reader.read_line()
    if request is None:
        close_quietly(clientsocket)
        return

    if request == "SITE":
        serve_site(clientsocket, peer_ip)
    elif request == "CHAT":
        accept_chat(clientsocket, reader, peer_ip)
    else:
        try:
            send_line(clientsocket, "UNKNOWN")
        except OSError:
            pass
        close_quietly(clientsocket)


def serve_site(clientsocket, peer_ip):
    payload = usersitedata.encode("utf-8")[:SITE_BYTES_LIMIT]
    try:
        # Length header first, so the reader never has to guess where the site ends.
        send_line(clientsocket, f"SITE {len(payload)}")
        clientsocket.sendall(payload)
        print(f"Site data sent to {peer_ip}")
    except OSError as error:
        print(f"Couldn't send the site to {peer_ip}: {error}")
    finally:
        close_quietly(clientsocket)


def accept_chat(clientsocket, reader, peer_ip):
    global activechat

    with activechat_lock:
        busy = activechat is not None
        session = None
        if not busy:
            session = ChatSession(clientsocket, reader, peer_ip)
            activechat = session  # claim the slot before replying

    if busy:
        try:
            send_line(clientsocket, "0")
        except OSError:
            pass
        close_quietly(clientsocket)
        print(f"Told {peer_ip} you're busy.")
        return

    try:
        send_line(clientsocket, "1")
    except OSError:
        session.close()
        return

    clientsocket.settimeout(None)
    session.start()
    print(f"\n{peer_ip} joined the chat. Type /quit to end it.")


def request_user_site(IPAddress):
    viewer = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    viewer.settimeout(HANDSHAKE_TIMEOUT)
    reader = LineReader(viewer)
    try:
        viewer.connect((IPAddress, PORT))
        print(f"{viewer.getsockname()} on {myHostname} connected to {IPAddress}:{PORT}!")
        print(f"{viewer.getsockname()} on {myHostname} requesting {IPAddress}'s site...")

        send_line(viewer, "SITE")
        header = reader.read_line()
        if header is None:
            print("They hung up without saying anything.")
            return
        if not header.startswith("SITE "):
            print(f"Unexpected reply: {header}")
            return
        try:
            size = int(header.split(" ", 1)[1])
        except ValueError:
            print(f"Unexpected reply: {header}")
            return
        if size < 0 or size > SITE_BYTES_LIMIT:
            print(f"They claim their site is {size} bytes. Not downloading that.")
            return

        viewer.settimeout(SITE_TIMEOUT)
        payload = reader.read_exactly(size)
        print(f"--- {IPAddress}'s site ---")
        print(payload.decode("utf-8", "replace"))
    except OSError as error:
        print("Failed to request site. Please try again.")
        print(error)
    finally:
        close_quietly(viewer)


def establish_chat(IPAddress):
    global activechat

    with activechat_lock:
        if activechat is not None:
            print("You're already in a chat. Finish that one first.")
            return

    facehole = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    facehole.settimeout(HANDSHAKE_TIMEOUT)
    reader = LineReader(facehole)
    try:
        facehole.connect((IPAddress, PORT))
        print(f"{facehole.getsockname()} on {myHostname} connected to {IPAddress}:{PORT}!")
        print(f"{facehole.getsockname()} on {myHostname} requesting {IPAddress}'s chat...")
        send_line(facehole, "CHAT")
        reply = reader.read_line()
    except OSError as error:
        print("Failed to reach the chat. Please try again.")
        print(error)
        close_quietly(facehole)
        return

    if reply != "1":
        print("Hmm... Welp. Looks like this person's busy right now. Didn't you know it's rude to interrupt people mid-conversation?")
        close_quietly(facehole)
        return

    facehole.settimeout(None)
    session = ChatSession(facehole, reader, IPAddress)
    with activechat_lock:
        if activechat is not None:  # someone dialled us while we were dialling them
            print("Somebody started a chat with you while you were dialling. Hanging up on the past.")
            close_quietly(facehole)
            return
        activechat = session

    session.start()
    print(f"You're chatting with {IPAddress}. Type /quit to end it.")


def start_listener():
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind(("0.0.0.0", PORT))
    except OSError as error:
        close_quietly(listener)
        print(f"Couldn't start listening on {PORT}: {error}")
        print("Something else is already using the port. Probably you, with another PeanutGallery.")
        raise SystemExit(1)
    listener.listen(20)
    threading.Thread(target=check_sitehost, args=(listener,), daemon=True).start()
    return listener


def print_help():
    print('''+--  PeanutGallery Commands:
        |  > view        Views somebody's site. Requests their IP Address after run. Might not work.
        |  > chat        Chat with your friends! Or strangers! We don't care! Requests IP address after run and waits for handshake.
        |  > facehole    The fancy name for 'Chat'. Does the same thing. Wow.
        |  > quit        Take a wild guess. Quits the program, duh! Does NOT request IP address. Duh.
        |    While a chat is open, everything you type goes to the other person.
        |    Type /quit to hang up and get your prompt back.
        |    PeanutGallery does not assure privacy or anything of the sort. Sorrynotsorrygood luck!''')


def main():
    global myIP

    myIP = detect_local_ip()
    start_listener()

    print("Welcome to PeanutGallery!")
    print(f"Your IP Address is {myIP}. Share it with your friends!")
    print("Type 'help' for a list of commands.")

    while True:
        try:
            if activechat is not None:
                userin = input("you> ")
            else:
                userin = input(f"{myIP}@PG> ")
        except (EOFError, KeyboardInterrupt):
            print()
            break

        userin = userin.strip()

        # In a chat, typing is talking. No commands except hanging up.
        if activechat is not None:
            if userin.lower() in ("/quit", "quit"):
                activechat.end()
            elif userin:
                try:
                    activechat.send(userin)
                except OSError:
                    print("The chat dropped. Sorry!")
                    activechat.close()
            continue

        if not userin:
            continue
        command = userin.lower()

        if command == "help":
            print_help()
        elif command == "view":
            ip = input("IP> ").strip()
            if ip:
                request_user_site(ip)
        elif command in ("chat", "facehole"):
            ip = input("IP> ").strip()
            if ip:
                establish_chat(ip)
        elif command == "quit":
            print("Aww... Gone so soon? It's probably for the better.")
            break
        else:
            print(f"'{command}' is not a command. Type 'help'.")

    if activechat is not None:
        activechat.end()


if __name__ == "__main__":
    main()

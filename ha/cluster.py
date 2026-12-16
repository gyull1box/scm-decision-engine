"""Virtual Ethernet hub and serial control. Only lab guests can be interrupted."""
import http.server
import re
import socket
import socketserver
import struct
import subprocess
import threading
import time
from pathlib import Path

guests = {}
peers = set()
lock = threading.Lock()


class Ethernet(socketserver.StreamRequestHandler):
    def handle(self):
        with lock:
            peers.add(self.request)
        try:
            while header := self.rfile.read(4):
                size, = struct.unpack("!I", header)
                if size > 65536:
                    return
                data = self.rfile.read(size)
                with lock:
                    for peer in peers - {self.request}:
                        try:
                            peer.sendall(header + data)
                        except OSError:
                            continue
        finally:
            with lock:
                peers.discard(self.request)


def render(text, resolve=socket.gethostbyname):
    # Resolve Docker aliases on the lab bridge, outside the guest LAN.
    slots = set(re.findall(r"\b(?:blue|green)-(?:api|ui)\b", text))
    if not slots or text.count("add_header X-SP-Route ") != 2:
        raise ValueError("Missing Blue-Green upstreams")
    for slot in slots:
        text = text.replace(slot, resolve(slot))
    return text.replace("add_header X-SP-Route", "add_header X-HA-Node @NODE always;\n    add_header X-SP-Route")


class Config(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            body = render(Path("/slots/default.conf").read_text()).encode()
        except (OSError, ValueError):
            self.send_error(503)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def boot(node):
    if node in guests and guests[node].poll() is None:
        raise RuntimeError("Guest already running")
    net = "user,id=app"
    if node == 13:
        net += ",hostfwd=tcp::8000-:8000,hostfwd=tcp::8501-:8501"
    else:
        net += f",hostfwd=tcp:127.0.0.1:{9000+node}-:8000"
    cmd = ["qemu-system-x86_64", "-accel", "tcg", "-cpu", "max", "-m", "320",
           "-kernel", "/kernel", "-initrd", "/guest.gz", "-append", f"console=ttyS0 quiet node={node}",
           "-display", "none", "-no-reboot", "-serial", "stdio", "-monitor", "none",
           "-netdev", "socket,id=lan,connect=127.0.0.1:9111",
           "-device", f"virtio-net-pci,netdev=lan,mac=52:54:00:00:aa:{node}",
           "-netdev", net, "-device", f"virtio-net-pci,netdev=app,mac=52:54:00:00:bb:{node}"]
    with open(f"/tmp/node{node}.log", "ab", buffering=0) as log:
        guests[node] = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=log, stderr=log)
    print("boot", node, guests[node].pid)


class Control(socketserver.StreamRequestHandler):
    def handle(self):
        action, name = self.rfile.readline(64).decode().strip().split()
        if name not in ("edge-11", "edge-12"):
            return
        node = int(name[-2:])
        proc = guests[node]
        if action == "poweroff":
            proc.kill()
            proc.wait(timeout=5)
        elif action == "boot":
            boot(node)
        elif action in ("stop", "start"):
            proc.stdin.write((action + "\n").encode())
            proc.stdin.flush()
        else:
            return
        print(time.monotonic(), action, node)
        self.wfile.write(b"ok\n")


def main():
    for server in (socketserver.ThreadingTCPServer(("127.0.0.1", 9111), Ethernet),
                   http.server.ThreadingHTTPServer(("127.0.0.1", 9101), Config)):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    for node in (11, 12, 13):
        boot(node)
    Path("/tmp/control.sock").unlink(missing_ok=True)
    socketserver.UnixStreamServer("/tmp/control.sock", Control).serve_forever()


if __name__ == "__main__":
    main()

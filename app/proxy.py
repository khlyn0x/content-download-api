"""Local forward proxy that only connects to public IP addresses.

All outbound traffic (yt-dlp, ffmpeg, httpx) goes through it, so redirects and
manifest URLs cannot reach localhost, the private network or cloud metadata.
"""
import ipaddress
import select
import socket
import socketserver
import threading
from urllib.parse import urlsplit


def public_address(host: str, port: int) -> tuple:
    """Resolve host and return a socket address, refusing anything non-public."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for *_, addr in infos:
        ip = ipaddress.ip_address(addr[0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast:
            raise PermissionError(f"{host} is not a public address")
    return infos[0][4]


class _Handler(socketserver.StreamRequestHandler):
    timeout = 60
    rbufsize = 0  # leave bytes after the headers on the socket for the relay

    def handle(self):
        try:
            method, target, version = self.rfile.readline(65536).decode("latin-1").split()
            headers = []
            while (line := self.rfile.readline(65536)) not in (b"\r\n", b"\n", b""):
                headers.append(line)
            url = urlsplit(f"//{target}" if method == "CONNECT" else target)
            port = url.port or (443 if method == "CONNECT" else 80)
            # Connect to the checked IP itself, so DNS cannot change in between.
            address = public_address(url.hostname, port)
            upstream = socket.create_connection(address[:2], timeout=30)
        except PermissionError:
            self.wfile.write(b"HTTP/1.1 403 Blocked address\r\nConnection: close\r\n\r\n")
            return
        except (OSError, ValueError, TypeError):
            self.wfile.write(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
            return

        with upstream:
            if method == "CONNECT":
                self.wfile.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                path = url.path or "/"
                if url.query:
                    path += f"?{url.query}"
                kept = [h for h in headers if not h.lower().startswith((b"proxy-", b"connection:"))]
                upstream.sendall(
                    f"{method} {path} {version}\r\n".encode("latin-1")
                    + b"".join(kept) + b"Connection: close\r\n\r\n"
                )
            self._relay(self.connection, upstream)

    @staticmethod
    def _relay(a, b):
        peers = {a: b, b: a}
        try:
            while True:
                ready, _, _ = select.select(list(peers), [], [], 60)
                if not ready:
                    return
                for sock in ready:
                    data = sock.recv(65536)
                    if not data:
                        return
                    peers[sock].sendall(data)
        except OSError:
            return


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True


def start_proxy() -> str:
    server = _Server(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}"

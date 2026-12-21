"""A stand-in for cloudflared, for the tunnel smoke test (scripts/tunnel_smoke.py). CI only.

It takes cloudflared's place in deploy/cloudflare/compose.tunnel.yml (same service, same fixed
address on the frontend network) and does to each request what cloudflared does with the public
hostname settings in docs/self-hosting.md, section 15.3 (option B):

* connects to https://proxy:443 with SNI = the public host name (originServerName) and does not
  verify the certificate (noTLSVerify: Caddy's internal CA);
* sends the public host name as Host, as a browser on that name does (cloudflared keeps it);
* adds the headers Cloudflare's edge adds: CF-Connecting-IP with the visitor's address (fixed
  here: STANDIN_CLIENT_IP), X-Forwarded-For with that address appended, X-Forwarded-Proto https;
* streams request and response bodies both ways without buffering them (uploads, SSE).

The visitor side is plain HTTP on port 8080, published on the runner's loopback interface only.
Standard library only; runs in the server image as its unprivileged user.
"""

from __future__ import annotations

import http.client
import http.server
import os
import socket
import ssl
import sys

ORIGIN_HOST = os.environ.get("STANDIN_ORIGIN_HOST", "proxy")
ORIGIN_PORT = int(os.environ.get("STANDIN_ORIGIN_PORT", "443"))
SNI = os.environ["STANDIN_SNI"]
CLIENT_IP = os.environ.get("STANDIN_CLIENT_IP", "203.0.113.7")
LISTEN_PORT = int(os.environ.get("STANDIN_PORT", "8080"))
CHUNK = 64 * 1024

# Hop-by-hop headers (RFC 9110 7.6.1) are not forwarded in either direction.
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-connection",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}
# Set by Cloudflare's edge: whatever the visitor sent under these names is replaced.
EDGE_SET = {"cf-connecting-ip", "x-forwarded-proto", "cf-ray", "cf-visitor"}

TLS = ssl.create_default_context()
TLS.check_hostname = False
TLS.verify_mode = ssl.CERT_NONE  # noTLSVerify, as configured for the real tunnel


class OriginConnection(http.client.HTTPSConnection):
    """HTTPS to proxy:443 with the public host name as SNI (originServerName)."""

    def connect(self) -> None:
        sock = socket.create_connection((self.host, self.port), self.timeout)
        self.sock = TLS.wrap_socket(sock, server_hostname=SNI)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        sys.stderr.write(f"standin: {self.command} {self.path} {format % args}\n")

    def forward(self) -> None:
        length = self.headers.get("Content-Length")
        if self.headers.get("Transfer-Encoding"):
            self.send_error(411, "chunked request bodies are not supported by the stand-in")
            return
        origin = OriginConnection(ORIGIN_HOST, ORIGIN_PORT, timeout=600)
        try:
            origin.putrequest(self.command, self.path, skip_host=True, skip_accept_encoding=True)
            # A browser on the tunnel's public hostname sends it as Host; cloudflared keeps it.
            origin.putheader("Host", SNI)
            prior_xff = []
            for name, value in self.headers.items():
                lower = name.lower()
                if lower in HOP_BY_HOP or lower in EDGE_SET or lower == "host":
                    continue
                if lower == "x-forwarded-for":
                    prior_xff.append(value)
                    continue
                origin.putheader(name, value)
            origin.putheader("CF-Connecting-IP", CLIENT_IP)
            origin.putheader("X-Forwarded-For", ", ".join([*prior_xff, CLIENT_IP]))
            origin.putheader("X-Forwarded-Proto", "https")
            origin.endheaders()
            remaining = int(length) if length else 0
            while remaining > 0:
                chunk = self.rfile.read(min(CHUNK, remaining))
                if not chunk:
                    break
                origin.send(chunk)
                remaining -= len(chunk)
            response = origin.getresponse()
            self.send_response_only(response.status, response.reason)
            for name, value in response.getheaders():
                if name.lower() not in HOP_BY_HOP:
                    self.send_header(name, value)
            # The body is relayed as it arrives and ends with the connection.
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                while chunk := response.read1(CHUNK):
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except (OSError, http.client.HTTPException) as exc:
            sys.stderr.write(f"standin: origin error: {exc!r}\n")
            try:
                self.send_error(502, "origin unreachable")
            except OSError:
                pass
        finally:
            self.close_connection = True
            origin.close()

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = forward  # noqa: N815


def main() -> None:
    server = http.server.ThreadingHTTPServer(("0.0.0.0", LISTEN_PORT), Handler)  # noqa: S104
    server.daemon_threads = True
    sys.stderr.write(
        f"standin: :{LISTEN_PORT} -> https://{ORIGIN_HOST}:{ORIGIN_PORT} (SNI {SNI})\n"
    )
    server.serve_forever()


if __name__ == "__main__":
    main()

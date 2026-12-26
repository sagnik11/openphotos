"""A small SMTP server that keeps what it is sent. Standard library only.

In the tests: ``with FakeSmtp() as smtp: ...; smtp.messages``. In the full-stack run it is a
container of its own (e2e-stack/compose.mail.yml): ``python fakesmtp.py`` listens for SMTP on
2525 and shows the messages as JSON on port 8025.
"""

import base64
import json
import socketserver
import ssl
import threading
from contextlib import suppress
from dataclasses import dataclass, field
from email import message_from_bytes, policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass
class Received:
    sender: str
    to: list[str]
    raw: bytes
    login: tuple[str, str] | None
    encrypted: bool

    @property
    def message(self) -> Any:
        return message_from_bytes(self.raw, policy=policy.default)

    @property
    def text(self) -> str:
        return self.message.get_content().replace("\r\n", "\n")

    def as_json(self) -> dict[str, Any]:
        return {"to": self.to, "subject": self.message["Subject"], "text": self.text}


class _Handler(socketserver.StreamRequestHandler):
    server: "_Server"  # pyright: ignore[reportIncompatibleVariableOverride]

    def reply(self, line: str) -> None:
        self.wfile.write(line.encode() + b"\r\n")

    def refused(self, step: str) -> bool:
        if answer := self.server.fake.refuse.get(step):
            self.reply(answer)
        return answer is not None

    def secure(self) -> None:
        assert self.server.fake.tls is not None
        self.connection = self.server.fake.tls.wrap_socket(self.connection, server_side=True)
        self.rfile = self.connection.makefile("rb")
        self.wfile = self.connection.makefile("wb", 0)

    def handle(self) -> None:
        with suppress(OSError):  # the client hung up, or did not trust the certificate
            self.talk()

    def talk(self) -> None:
        fake = self.server.fake
        encrypted = fake.implicit_tls
        if encrypted:
            self.secure()
        login: tuple[str, str] | None = None
        sender, to = "", list[str]()
        self.reply("220 fake.test ESMTP")
        while line := self.rfile.readline():
            words = line.decode().strip()
            verb = words[:4].upper()
            if verb == "EHLO":
                offers = ["fake.test"]
                if fake.tls is not None and not encrypted:
                    offers.append("STARTTLS")
                if fake.auth:
                    offers.append("AUTH PLAIN LOGIN")
                for offer in offers:
                    self.reply(f"250-{offer}")
                self.reply("250 8BITMIME")
            elif verb == "STAR":
                self.reply("220 go ahead")
                self.secure()
                encrypted = True
            elif verb == "AUTH":
                if self.refused("AUTH"):
                    continue
                _, user, password = base64.b64decode(words.split()[2]).decode().split("\0")
                login = (user, password)
                self.reply("235 welcome")
            elif verb == "MAIL":
                if not self.refused("MAIL"):
                    sender = words.partition("<")[2].partition(">")[0]
                    self.reply("250 ok")
            elif verb == "RCPT":
                if not self.refused("RCPT"):
                    to.append(words.partition("<")[2].partition(">")[0])
                    self.reply("250 ok")
            elif verb == "DATA":
                self.reply("354 go on")
                lines = list[bytes]()
                while (part := self.rfile.readline()) not in (b".\r\n", b""):
                    lines.append(part[1:] if part.startswith(b"..") else part)
                if not self.refused("DATA"):
                    raw = b"".join(lines)
                    fake.messages.append(Received(sender, to, raw, login, encrypted))
                    self.reply("250 kept")
                to = []
            elif verb == "QUIT":
                if not self.refused("QUIT"):
                    self.reply("221 bye")
                return
            else:
                self.reply("250 ok")


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    fake: "FakeSmtp"


@dataclass
class FakeSmtp:
    """``refuse``: the line to answer to AUTH, MAIL, RCPT, DATA or QUIT instead of accepting it."""

    refuse: dict[str, str] = field(default_factory=dict)
    auth: bool = True
    tls: ssl.SSLContext | None = None
    implicit_tls: bool = False
    address: tuple[str, int] = ("127.0.0.1", 0)
    messages: list[Received] = field(default_factory=list)

    def __enter__(self) -> "FakeSmtp":
        self._server = _Server(self.address, _Handler)
        self._server.fake = self
        threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    @property
    def port(self) -> int:
        return self._server.server_address[1]


def main() -> None:
    with FakeSmtp(address=("0.0.0.0", 2525)) as smtp:  # noqa: S104 - in a container

        class Messages(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps([m.as_json() for m in list(smtp.messages)]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        ThreadingHTTPServer(("0.0.0.0", 8025), Messages).serve_forever()  # noqa: S104


if __name__ == "__main__":
    main()

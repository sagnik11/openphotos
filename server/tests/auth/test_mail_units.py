"""Mail without a database: delivery to a real (small) SMTP server, what is said when it fails, and
the texts of the mails about accounts."""

import datetime as dt
import ipaddress
import smtplib
import socket
import ssl
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fakesmtp import FakeSmtp
from pydantic import SecretStr

from openphotos import mail
from openphotos.auth import mail as account_mail
from openphotos.config import Settings

PASSWORD = "smtp-password-that-nobody-may-see"


def settings(port: int, **kwargs: Any) -> Settings:
    values: dict[str, Any] = {
        "public_url": "https://photos.example.test",
        "smtp_host": "127.0.0.1",
        "smtp_port": port,
        "smtp_starttls": False,
        "smtp_from": "OpenPhotos <photos@example.test>",
        "smtp_user": "api_token",
        "smtp_password": SecretStr(PASSWORD),
        "smtp_timeout_seconds": 5,
    }
    return Settings(**{**values, **kwargs})


def deliver(config: Settings) -> mail.Failure | None:
    try:
        mail.send_message(config, account_mail.test_mail(config, to="olive@example.test"))
    except Exception as exc:
        return mail.failure(exc)
    return None


@pytest.fixture
def tls(tmp_path: Path) -> tuple[ssl.SSLContext, Path]:
    """A certificate for 127.0.0.1, and the file to trust it with."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fake smtp")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path / "cert.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    keyfile = tmp_path / "key.pem"
    keyfile.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem, keyfile)
    return context, pem


def test_plain_delivery() -> None:
    with FakeSmtp() as smtp:
        assert deliver(settings(smtp.port)) is None
    (got,) = smtp.messages
    assert got.sender == "photos@example.test" and got.to == ["olive@example.test"]
    assert got.login == ("api_token", PASSWORD) and not got.encrypted


def test_a_mail_that_was_taken_is_sent_whatever_the_server_says_at_the_end() -> None:
    with FakeSmtp(refuse={"QUIT": "421 going away"}) as smtp:
        assert deliver(settings(smtp.port)) is None
    assert len(smtp.messages) == 1


def test_starttls_comes_before_the_password(
    tls: tuple[ssl.SSLContext, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    context, trusted = tls
    with FakeSmtp(tls=context) as smtp:
        untrusted = deliver(settings(smtp.port, smtp_starttls=True))
        assert untrusted == mail.Failure("encryption_failed")
        monkeypatch.setenv("SSL_CERT_FILE", str(trusted))
        assert deliver(settings(smtp.port, smtp_starttls=True)) is None
    (got,) = smtp.messages
    assert got.encrypted and got.login == ("api_token", PASSWORD)
    with FakeSmtp() as without:
        assert deliver(settings(without.port, smtp_starttls=True)) == mail.Failure("not_supported")
    assert without.messages == []


def test_port_465_is_encrypted_from_the_first_byte(
    tls: tuple[ssl.SSLContext, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The way Cloudflare Email Service takes mail: 465, no STARTTLS, user name ``api_token``."""
    context, trusted = tls
    monkeypatch.setenv("SSL_CERT_FILE", str(trusted))
    real = smtplib.SMTP_SSL
    with FakeSmtp(tls=context, implicit_tls=True) as smtp:

        def connect(host: str, port: int, **kwargs: Any) -> smtplib.SMTP_SSL:
            assert port == 465
            return real(host, smtp.port, **kwargs)

        monkeypatch.setattr(mail.smtplib, "SMTP_SSL", connect)
        assert deliver(settings(465, smtp_starttls=True)) is None
    (got,) = smtp.messages
    assert got.encrypted and got.login == ("api_token", PASSWORD)


@pytest.mark.parametrize(
    ("step", "answer", "said"),
    [
        ("AUTH", f"535 5.7.8 no such password: {PASSWORD}", mail.Failure("login_refused", 535)),
        ("AUTH", "454 4.7.0 later", mail.Failure("try_later", 454)),
        ("MAIL", "550 5.7.1 not your domain", mail.Failure("sender_refused", 550)),
        ("RCPT", "550 5.7.1 not verified", mail.Failure("recipient_refused", 550)),
        ("RCPT", "451 4.7.1 daily limit", mail.Failure("try_later", 451)),
        ("DATA", "554 5.6.0 no", mail.Failure("rejected", 554)),
        ("DATA", "421 4.3.0 busy", mail.Failure("try_later", 421)),
    ],
)
def test_a_refusal_is_told_in_fixed_words(step: str, answer: str, said: mail.Failure) -> None:
    with FakeSmtp(refuse={step: answer}) as smtp:
        failed = deliver(settings(smtp.port))
    assert failed == said and PASSWORD not in str(failed)
    assert smtp.messages == []


def test_a_server_that_is_not_there(monkeypatch: pytest.MonkeyPatch) -> None:
    with FakeSmtp() as smtp:
        port = smtp.port
    assert deliver(settings(port)) == mail.Failure("unreachable")

    with FakeSmtp(auth=False) as smtp:
        assert deliver(settings(smtp.port)) == mail.Failure("not_supported")

    def unknown(*_args: object, **_kwargs: object) -> None:
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(mail.smtplib, "SMTP", unknown)
    assert deliver(settings(25)) == mail.Failure("host_not_found")
    assert mail.failure(TimeoutError()) == mail.Failure("unreachable")
    assert mail.failure(smtplib.SMTPServerDisconnected("x")) == mail.Failure("unreachable")
    assert mail.failure(ValueError(PASSWORD)) == mail.Failure("failed")


def test_headers() -> None:
    config = settings(587)
    msg = account_mail.test_mail(config, to="olive@example.test")
    assert msg["Auto-Submitted"] == "auto-generated"
    assert msg["Message-ID"].endswith("@example.test>") and msg["Date"]
    # Cloudflare sets these itself.
    cloudflare = settings(465, smtp_host="smtp.mx.cloudflare.net")
    msg = account_mail.test_mail(cloudflare, to="olive@example.test")
    assert msg["Message-ID"] is None and msg["Date"] is None


def test_the_reset_mail_has_the_link_and_the_changed_mail_has_none_that_does_anything() -> None:
    config = settings(587)
    reset = account_mail.reset_mail(config, to="olive@example.test", token="tok_en-1")
    assert reset["To"] == "olive@example.test" and "tok_en-1" not in reset["Subject"]
    assert reset.get_content_type() == "text/plain"
    assert "\nhttps://photos.example.test/reset#tok_en-1\n" in reset.get_content()
    assert "within one hour" in reset.get_content()

    changed = account_mail.changed_mail(config, to="olive@example.test", at="2026-12-26 14:05")
    body = changed.get_content()
    assert "2026-12-26 14:05 (UTC)" in body
    assert "/reset" not in body and "#" not in body

#!/usr/bin/env python3
"""End-to-end smoke test of the production stack (compose.yml), through the proxy only.

Brings the stack up with the SeaweedFS profile and freshly generated secrets, then:

* checks the container hardening (non-root, read-only root, cap_drop ALL, no-new-privileges, log
  rotation), that only the proxy publishes ports, the network isolation, and that the worker's
  video scratch directory is a private tmpfs;
* checks the HTTP to HTTPS redirect, the security headers on /, /api/health and /api/auth/*, the
  SPA fallback, compression (text assets yes, API and media no) and the request body limits;
* runs first-run setup, signs in (with a spoofed X-Forwarded-For), sets up the keys (kit and
  confirmation), connects the SeaweedFS bucket, uploads a JPEG in two parts through the real
  upload API, waits for the thumbnail job, checks the stored objects, fetches the thumbnail
  and a Range of the original through the proxy, uploads a short H.264 clip and fetches a Range
  of its processed video, runs an encrypted backup with the image's pg_dump 16, and checks that
  the audit log recorded the real client address.

With ``--external-key`` (CF-2) the stack runs as Cloudflare Containers runs the server image,
through the overlay scripts/compose.external-key.yml: the master key is OPENPHOTOS_MASTER_KEY,
made by ``openphotos keys init`` in a container with no network and checked with ``openphotos
keys check``, and no keys volume exists; setup registers that key and confirms two groups of the
printed kit; master-key rotation answers 409; the worker's scratch is a plain directory on the
container's disk; Postgres is reached over verified TLS (sslmode=verify-full); and the worker's
GET /healthz is probed.

Linux with Docker and the compose plugin (2.24.4 or later for --external-key); uses sudo for the
key directory (owned by uid 10001) unless run as root. Standard library only, plus openssl for
--external-key. Usage, from the repository root:

    python3 scripts/deploy_smoke.py                 # build, test, tear down (volumes included)
    python3 scripts/deploy_smoke.py --keep          # leave the stack running afterwards
    python3 scripts/deploy_smoke.py --no-build      # use images built before
    python3 scripts/deploy_smoke.py --external-key  # the Cloudflare-style variant above

Exit status 0 means every check passed.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECT = "openphotos-smoke"
DOMAIN = "localhost"
BASE = f"https://{DOMAIN}"
PROXY_IP = "172.31.253.10"
SPOOFED_IP = "203.0.113.7"
BUCKET = "openphotos-smoke"
SERVICES_HEALTHY = ["db", "seaweedfs", "auth", "api", "proxy"]
SERVICES_ALL = [*SERVICES_HEALTHY, "worker", "migrate"]
EXTERNAL_OVERLAY = ROOT / "scripts" / "compose.external-key.yml"
SERVER_IMAGE = "openphotos-server:local"
WORKER_HEALTH_PORT = 8082
CSRF = {"X-OpenPhotos-CSRF": "1"}

# A 96 x 64 gradient JPEG (made with libvips). The upload pads it with random bytes after the EOI
# marker to just over one 8 MiB part, so it travels as two parts; decoders stop at EOI.
JPEG = base64.b64decode(
    "/9j/2wBDAAYEBQYFBAYGBQYHBwYIChAKCgkJChQODwwQFxQYGBcUFhYaHSUfGhsjHBYWICwgIyYnKSopGR8tMC0oMCUo"
    "KSj/2wBDAQcHBwoIChMKChMoGhYaKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgo"
    "KCj/wAARCABAAGADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUF"
    "BAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdI"
    "SUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJ"
    "ytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREA"
    "AgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2"
    "Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3"
    "uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD5kjtvarUdt7Vox23tVqK2"
    "9qUZmVHEmdHbe1W4rb2rRitvarUdt7VtGZ61HEmdHbe1W4rb2rQjtvarcdt7VtGZ61HEmdHbe1W47b2rQitvarcdt7Vv"
    "GZ61HEmdHbe1Wo7b2rRjtvarUdt7VtGZ61HEmfHbe1Wo7b2rRjtvarUVt7VvGZ61HEnlEdt7VajtvatGO29qtR23tXys"
    "Zn84UcSZ0Vt7VbitvatCO29qtxW3tW0ZnrUcSZ0dt7VbjtvatCO29qtx23tW8ZnrUcSZ0dt7VaitvatGK29qtR23tW0Z"
    "nrUcSZ8dt7VajtvatGO29qtR23tW8ZnrUcSZ8dt7VajtvatGO29qtR23tW0ZnrUcSeUR23tVqO29q0Y7b2q1Hbe1fKxm"
    "fzhRxJnRW3tVuO29q0I7b2q3Fbe1bxmetRxJnR23tVuO29q0I7b2q3Hbe1bRmetRxJnR23tVqK29q0Yrb2q1Hbe1bxme"
    "tRxJnx23tVqO29q0Y7b2q1Hbe1bRmetRxJnxW3tVqO29q0Y7b2q1Fbe1bRmetRxJ5RHbe1Wo7b2rRjtvarUdt7V8tGZ/"
    "OFHEmdFbe1W47b2rQjtvarcVt7VtGZ61HEmdHbe1W47b2rQjtvarcdt7VtGZ61HEmdHbe1Worb2rRitvarUdt7VvGZ61"
    "HEmfHbe1Wo7b2rRjtvarUdt7VtGZ61HEmfFbe1Wo7b2rRjtvarUVt7VvGZ61HEn/2Q=="
)
PART_BYTES = 8 * 1024 * 1024


class SmokeFailure(Exception):
    pass


def check(condition: object, message: str) -> None:
    if not condition:
        raise SmokeFailure(message)


def log(message: str) -> None:
    print(f"[smoke] {message}", flush=True)


# --- shell helpers ------------------------------------------------------------------------------


def run(
    cmd: list[str], *, check_rc: bool = True, input_bytes: bytes | None = None, timeout: float = 900
) -> subprocess.CompletedProcess[bytes]:
    proc = subprocess.run(cmd, input=input_bytes, capture_output=True, timeout=timeout)
    if check_rc and proc.returncode != 0:
        raise SmokeFailure(
            f"command failed ({proc.returncode}): {' '.join(cmd)}\n"
            f"{proc.stdout.decode(errors='replace')}\n{proc.stderr.decode(errors='replace')}"
        )
    return proc


def sudo(cmd: list[str]) -> list[str]:
    return cmd if os.geteuid() == 0 else ["sudo", "-n", *cmd]


@dataclass
class Stack:
    env_file: Path
    overlays: list[Path] = field(default_factory=list)

    def compose(self, *args: str) -> list[str]:
        files = [arg for f in (ROOT / "compose.yml", *self.overlays) for arg in ("-f", str(f))]
        return [
            "docker",
            "compose",
            "--project-name",
            PROJECT,
            "--env-file",
            str(self.env_file),
            *files,
            "--profile",
            "seaweedfs",
            *args,
        ]

    def container(self, service: str) -> str:
        out = run(self.compose("ps", "--all", "-q", service)).stdout.decode().split()
        check(out, f"no container for service {service}")
        return out[0]

    def inspect(self, service: str) -> dict:
        return json.loads(run(["docker", "inspect", self.container(service)]).stdout)[0]


# --- HTTP ---------------------------------------------------------------------------------------


@dataclass
class Response:
    status: int
    headers: http.client.HTTPMessage
    body: bytes

    def json(self) -> dict:
        return json.loads(self.body)

    def header(self, name: str) -> str | None:
        return self.headers.get(name)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


@dataclass
class Client:
    ca_file: Path
    cookie: str | None = None
    opener: urllib.request.OpenerDirector = field(init=False)
    context: ssl.SSLContext = field(init=False)

    def __post_init__(self) -> None:
        self.context = ssl.create_default_context(cafile=str(self.ca_file))
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=self.context), NoRedirect()
        )

    def status_for_size(self, method: str, path: str, size: int) -> int:
        """The status for a request that announces `size` body bytes but sends none."""
        conn = http.client.HTTPSConnection(DOMAIN, 443, context=self.context, timeout=30)
        try:
            conn.putrequest(method, path)
            for name, value in (CSRF | {"Origin": BASE}).items():
                conn.putheader(name, value)
            conn.putheader("Content-Type", "application/octet-stream")
            conn.putheader("Content-Length", str(size))
            conn.endheaders()
            return conn.getresponse().status
        finally:
            conn.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        json_body: object | None = None,
        headers: dict[str, str] | None = None,
        base: str = BASE,
        timeout: float = 120,
    ) -> Response:
        all_headers = {"Accept": "application/json"}
        if method not in ("GET", "HEAD"):
            all_headers |= CSRF | {"Origin": BASE}
        if json_body is not None:
            body = json.dumps(json_body).encode()
            all_headers["Content-Type"] = "application/json"
        if self.cookie:
            all_headers["Cookie"] = self.cookie
        all_headers |= headers or {}
        req = urllib.request.Request(base + path, data=body, method=method, headers=all_headers)
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                response = Response(resp.status, resp.headers, resp.read())
        except urllib.error.HTTPError as err:
            response = Response(err.code, err.headers, err.read())
        self._keep_cookie(response)
        return response

    def _keep_cookie(self, response: Response) -> None:
        for value in response.headers.get_all("Set-Cookie") or []:
            name, _, rest = value.partition("=")
            if name == "__Host-openphotos.session_token":
                token = rest.split(";", 1)[0]
                self.cookie = f"{name}={token}" if token else None


def expect(response: Response, status: int | tuple[int, ...], what: str) -> Response:
    wanted = status if isinstance(status, tuple) else (status,)
    check(
        response.status in wanted,
        f"{what}: HTTP {response.status}, expected {wanted}: {response.body[:2000]!r}",
    )
    return response


# --- the checks ---------------------------------------------------------------------------------


def expected_csp() -> str:
    match = re.search(
        r'^\s*\??Content-Security-Policy "([^"]+)"\s*$',
        (ROOT / "deploy" / "Caddyfile").read_text(encoding="utf-8"),
        re.M,
    )
    check(match, "no Content-Security-Policy in deploy/Caddyfile")
    assert match is not None
    return match.group(1)


# The media endpoint sends stricter values of its own, which the proxy must keep.
MEDIA_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Referrer-Policy": "no-referrer",
}


def check_security_headers(
    response: Response, what: str, overrides: dict[str, str] | None = None
) -> None:
    csp = expected_csp()
    want = {
        "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
        "Content-Security-Policy": csp,
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Resource-Policy": "same-origin",
    } | (overrides or {})
    for name, value in want.items():
        got = response.headers.get_all(name) or []
        check(got == [value], f"{what}: {name} is {got!r}, expected [{value!r}]")
    permissions = response.header("Permissions-Policy") or ""
    for item in (
        "camera=()",
        "microphone=()",
        "geolocation=()",
        "publickey-credentials-get=(self)",
    ):
        check(item in permissions, f"{what}: Permissions-Policy lacks {item}: {permissions!r}")
    check("frame-ancestors 'none'" in csp, "CSP lacks frame-ancestors 'none'")
    check(response.header("Server") is None, f"{what}: Server header present")


def check_hardening(stack: Stack) -> None:
    for service in SERVICES_ALL:
        info = stack.inspect(service)
        config, host = info["Config"], info["HostConfig"]
        user = config.get("User") or ""
        check(
            user and user.split(":")[0] not in ("0", "root"), f"{service}: runs as root ({user!r})"
        )
        check(host.get("ReadonlyRootfs") is True, f"{service}: root filesystem is writable")
        check("ALL" in (host.get("CapDrop") or []), f"{service}: capabilities not dropped")
        check(not host.get("CapAdd"), f"{service}: capabilities added {host.get('CapAdd')}")
        check(
            any(o.startswith("no-new-privileges") for o in host.get("SecurityOpt") or []),
            f"{service}: no-new-privileges missing",
        )
        check(not host.get("Privileged"), f"{service}: privileged")
        check(host.get("Memory", 0) > 0, f"{service}: no memory limit")
        check((host.get("PidsLimit") or 0) > 0, f"{service}: no PID limit")
        log_config = host.get("LogConfig") or {}
        check(log_config.get("Config", {}).get("max-size"), f"{service}: no log rotation")
        published = {
            port: bindings
            for port, bindings in (host.get("PortBindings") or {}).items()
            if bindings
        }
        if service == "proxy":
            check(
                set(published) == {"80/tcp", "443/tcp", "443/udp"},
                f"proxy publishes {sorted(published)}",
            )
        else:
            check(not published, f"{service} publishes ports: {published}")
        log(f"hardening ok: {service} (user {user})")


def check_ports_closed() -> None:
    for port in (5432, 8080, 8081, 8333, 8888, 9333):
        with socket.socket() as sock:
            sock.settimeout(2)
            check(
                sock.connect_ex(("127.0.0.1", port)) != 0, f"port {port} is reachable on the host"
            )
    log("db, auth, api and SeaweedFS ports are not reachable from the host")


def check_isolation(stack: Stack) -> None:
    # The proxy shares no network with the database: the name does not even resolve (curl 6).
    proc = run(
        stack.compose("exec", "-T", "proxy", "curl", "-sS", "-m", "5", "http://db:5432/"),
        check_rc=False,
    )
    check(proc.returncode == 6, f"proxy -> db: curl exited {proc.returncode}, expected 6 (no DNS)")
    # The auth service has no route to the internet (internal networks only).
    script = (
        "fetch('https://1.1.1.1/', {signal: AbortSignal.timeout(5000)})"
        ".then(() => process.exit(0), () => process.exit(1))"
    )
    proc = run(stack.compose("exec", "-T", "auth", "node", "-e", script), check_rc=False)
    check(proc.returncode == 1, "auth reached the internet")
    log("network isolation ok (proxy cannot resolve db, auth has no egress)")


def check_web(client: Client) -> None:
    redirect = client.request("GET", "/", base=f"http://{DOMAIN}")
    check(
        redirect.status in (301, 308) and redirect.header("Location") == f"{BASE}/",
        f"http:// -> {redirect.status} {redirect.header('Location')}",
    )

    index = expect(
        client.request("GET", "/", headers={"Accept": "text/html", "Accept-Encoding": "gzip"}),
        200,
        "/",
    )
    check_security_headers(index, "/")
    check(
        index.header("Cache-Control") == "no-cache",
        f"/: Cache-Control {index.header('Cache-Control')}",
    )
    page = index.body
    if index.header("Content-Encoding") == "gzip":
        import gzip

        page = gzip.decompress(page)
    check(b'<div id="root">' in page, "/ is not the web client")

    asset = re.search(rb'src="(/assets/[^"]+\.js)"', page)
    check(asset, "no script asset in index.html")
    assert asset is not None
    js = expect(
        client.request("GET", asset.group(1).decode(), headers={"Accept-Encoding": "gzip, zstd"}),
        200,
        "script asset",
    )
    check(
        js.header("Content-Encoding") in ("gzip", "zstd"),
        f"script asset not compressed: {js.header('Content-Encoding')}",
    )
    check("immutable" in (js.header("Cache-Control") or ""), "script asset not immutable")

    spa = expect(
        client.request("GET", "/settings/storage", headers={"Accept": "text/html"}),
        200,
        "SPA route",
    )
    check((spa.header("Content-Type") or "").startswith("text/html"), "SPA fallback is not HTML")
    expect(client.request("GET", "/assets/does-not-exist.js"), 404, "missing asset")
    expect(client.request("GET", "/api/internal/anything"), 404, "/api/internal")
    # Connected apps: the api answers, not the web client (docs/design/connecting-agents.md).
    door = expect(client.request("GET", "/mcp"), 401, "/mcp")
    check("resource_metadata=" in (door.header("WWW-Authenticate") or ""), "/mcp: no challenge")
    for path, status in (
        ("oauth-protected-resource/mcp", 200),
        ("oauth-authorization-server/api/auth", 200),
        ("openid-configuration", 404),
    ):
        found = expect(client.request("GET", f"/.well-known/{path}"), status, path)
        check((found.header("Content-Type") or "").startswith("application/json"), path)

    health = expect(
        client.request("GET", "/api/health", headers={"Accept-Encoding": "gzip"}),
        200,
        "/api/health",
    )
    check(health.json().get("status") == "ok", f"/api/health: {health.body!r}")
    check(health.header("Content-Encoding") is None, "API response compressed")
    check_security_headers(health, "/api/health")

    auth_health = expect(client.request("GET", "/api/auth/health"), 200, "/api/auth/health")
    check_security_headers(auth_health, "/api/auth/health")
    status = expect(client.request("GET", "/api/auth/setup/status"), 200, "setup status")
    check_security_headers(status, "/api/auth/setup/status")
    check(status.json().get("needsSetup") is True, f"setup status: {status.body!r}")

    # Caddy refuses an oversized Content-Length before reading the body, then closes the connection;
    # announce the size and read the answer without sending the body.
    for method, path, size in (
        ("POST", "/api/uploads/check", 2 * 1024 * 1024),
        ("PUT", f"/api/uploads/{uuid.uuid4()}/parts/1", 17 * 1024 * 1024),
    ):
        status_code = client.status_for_size(method, path, size)
        check(status_code == 413, f"{method} {path} with {size} bytes: HTTP {status_code}, not 413")
    log("web client, redirect, headers, compression and body limits ok")


def check_maps(client: Client) -> None:
    """OP-044: the bundled world archive is served with Range, behind sign-in, with no third party."""
    anonymous = Client(client.ca_file)
    expect(anonymous.request("GET", "/api/maps"), 401, "/api/maps without a session")
    info = expect(client.request("GET", "/api/maps"), 200, "/api/maps").json()
    check("OpenStreetMap" in info["attribution"]["text"], f"map attribution: {info['attribution']!r}")
    world = info["world"]
    url = world["url"]
    expect(anonymous.request("GET", url, headers={"Range": "bytes=0-126"}), 401, "archive, anonymous")
    head = expect(
        client.request("GET", url, headers={"Range": "bytes=0-126"}), 206, "archive range"
    )
    check(head.body.startswith(b"PMTiles\x03") and len(head.body) == 127, "archive header bytes")
    size = world["sizeBytes"]
    check(
        head.header("Content-Range") == f"bytes 0-126/{size}",
        f"Content-Range: {head.header('Content-Range')!r}",
    )
    check(head.header("Accept-Ranges") == "bytes", "Accept-Ranges")
    tail = expect(client.request("GET", url, headers={"Range": "bytes=-16"}), 206, "suffix range")
    check(len(tail.body) == 16, "suffix range length")
    expect(client.request("GET", url, headers={"Range": f"bytes={size}-"}), 416, "range past the end")
    style = expect(client.request("GET", "/api/maps/style.json"), 200, "map style").json()
    refs = [style["glyphs"], *(src["url"] for src in style["sources"].values())]
    check(
        all(ref.removeprefix("pmtiles://").startswith(BASE + "/") for ref in refs),
        f"map style names a foreign host: {refs!r}",
    )
    glyphs = client.request("GET", "/api/maps/fonts/Noto%20Sans%20Regular/0-255.pbf")
    expect(glyphs, 200, "glyphs")
    log("bundled world map served with Range, style and glyphs from this origin")


def psql(stack: Stack, sql: str) -> str:
    return (
        run(
            stack.compose(
                "exec", "-T", "db", "psql", "-U", "openphotos", "-d", "openphotos", "-tA", "-c", sql
            )
        )
        .stdout.decode()
        .strip()
    )


def upload_file(client: Client, name: str, data: bytes, mime: str) -> tuple[str, int]:
    """Uploads through the real resumable upload API. Returns (asset id, number of parts)."""
    created = expect(
        client.request(
            "POST",
            "/api/uploads",
            json_body={
                "fileName": name,
                "size": len(data),
                "mime": mime,
                "sha256": hashlib.sha256(data).hexdigest(),
                "lastModified": int(time.time() * 1000),
            },
        ),
        201,
        f"create upload {name}",
    ).json()
    upload = created["upload"]
    check(upload, f"{name}: no upload created: {created!r}")
    part_size, part_count = upload["partSize"], upload["partCount"]
    for n in range(1, part_count + 1):
        chunk = data[(n - 1) * part_size : n * part_size]
        part = client.request(
            "PUT",
            f"/api/uploads/{upload['id']}/parts/{n}",
            body=chunk,
            headers={"Content-Type": "application/octet-stream"},
        )
        expect(part, 200, f"{name}: part {n}")
        check(part.json()["size"] == len(chunk), f"{name}: part {n} size")
    done = client.request(
        "POST", f"/api/uploads/{upload['id']}/complete", json_body={}, timeout=300
    )
    expect(done, (200, 202), f"complete upload {name}")
    result = done.json()
    deadline = time.monotonic() + 180
    while result.get("state") != "complete":
        check(time.monotonic() < deadline, f"{name}: upload never completed: {result!r}")
        check(result.get("state") in ("verifying", None), f"{name}: upload failed: {result!r}")
        time.sleep(2)
        result = expect(
            client.request("GET", f"/api/uploads/{upload['id']}"), 200, "upload status"
        ).json()
    check(result.get("assetId"), f"{name}: no asset id: {result!r}")
    return result["assetId"], part_count


def wait_for_stage(client: Client, stage: str, timeout: float = 300) -> None:
    """Waits until a job of `stage` succeeded; fails at once on any dead job."""
    deadline = time.monotonic() + timeout
    while True:
        stats = expect(client.request("GET", "/api/admin/jobs/stats"), 200, "job stats").json()
        stages = {s["stage"]: s for s in stats["stages"]}
        if stats["deadTotal"]:
            raise SmokeFailure(f"dead jobs: {json.dumps(stats['deadJobs'])}")
        if stages.get(stage, {}).get("succeeded", 0) >= 1:
            return
        check(time.monotonic() < deadline, f"no {stage} job finished: {json.dumps(stats)}")
        time.sleep(3)


def check_scratch(stack: Stack, *, on_disk: bool = False) -> None:
    """The worker's video scratch directory is a private, writable tmpfs of the configured size;
    with ``on_disk`` (external-key variant) a private directory on the container's disk."""
    script = (
        "import os, pathlib, shutil\n"
        "from openphotos.jobs.scratch import filesystem_kind\n"
        "p = pathlib.Path(os.environ['OPENPHOTOS_SCRATCH_DIR'])\n"
        "f = p / 'smoke-probe'\n"
        "f.write_bytes(b'x'); f.unlink()\n"
        "s = p.stat()\n"
        "print(filesystem_kind(p), oct(s.st_mode & 0o777), s.st_uid, shutil.disk_usage(p).total)\n"
    )
    out = run(stack.compose("exec", "-T", "worker", "python", "-c", script)).stdout.decode().split()
    if on_disk:
        check(out[:3] == ["disk", "0o700", "10001"], f"worker scratch directory: {out}")
        log("worker video scratch is a plain directory on disk, mode 0700, owned by uid 10001")
        return
    check(out[:3] == ["tmpfs", "0o700", "10001"], f"worker scratch directory: {out}")
    check(int(out[3]) == 2 * 1024**3, f"worker scratch size {out[3]}, expected 2 GiB")
    log("worker video scratch is a 2 GiB tmpfs, mode 0700, owned by uid 10001")


def check_cache(stack: Stack) -> None:
    """The API's ciphertext cache holds the thumbnails just served, as the bucket stores them
    (OPHE objects, no WebP bytes), in a private directory owned by the service user."""
    script = (
        "import os, pathlib\n"
        "p = pathlib.Path(os.environ['OPENPHOTOS_CIPHERTEXT_CACHE_DIR'])\n"
        "s = p.stat()\n"
        "held = [f.read_bytes() for f in p.rglob('*') if f.is_file()]\n"
        "print(oct(s.st_mode & 0o777), s.st_uid, len(held),\n"
        "      all(h[:4] == b'OPHE' for h in held), any(b'WEBP' in h for h in held))\n"
    )
    out = run(stack.compose("exec", "-T", "api", "python", "-c", script)).stdout.decode().split()
    check(out[:2] == ["0o700", "10001"], f"api cache directory: {out}")
    check(int(out[2]) >= 2 and out[3:] == ["True", "False"], f"api cache contents: {out}")
    log(f"api ciphertext cache holds {out[2]} thumbnails, all still encrypted")


def check_deep_zoom(stack: Stack, client: Client) -> None:
    """A photo over the 4096 px threshold gets a deep-zoom pyramid (OP-039): thumb queues the
    tiles stage, the worker streams the tiles into one encrypted pack, the asset lists a tiles
    variant, and the manifest and a tile come back through the proxy with the API's own cache
    headers."""
    script = (
        "import sys, pyvips\n"
        "w, h = 5200, 3400\n"
        "b = (pyvips.Image.xyz(w, h)[0] * 0.01).sin() * 100 + 128\n"
        "n = pyvips.Image.gaussnoise(w, h, mean=0, sigma=10, seed=1)\n"
        "im = (b + n).bandjoin([b * 0.7, b * 0.4]).cast('uchar').copy(interpretation='srgb')\n"
        "sys.stdout.buffer.write(im.jpegsave_buffer(Q=85))\n"
    )
    big = run(stack.compose("exec", "-T", "worker", "python", "-c", script), timeout=120).stdout
    check(big[:3] == b"\xff\xd8\xff", f"pyvips did not write a JPEG ({len(big)} bytes)")
    big_id, _ = upload_file(client, "smoke-large.jpg", big, "image/jpeg")
    wait_for_stage(client, "tiles", timeout=420)
    facts = psql(
        stack,
        "SELECT t.width, t.height, t.format, t.source, length(t.offsets) / 4 - 1"
        f" FROM asset_tiles t WHERE t.asset_id = '{big_id}'",
    )
    check(facts.startswith("5200|3400|webp|image|"), f"asset_tiles: {facts!r}")
    detail = expect(client.request("GET", f"/api/assets/{big_id}"), 200, "large asset").json()
    version = detail["variants"].get("tiles", {}).get("version")
    check(version, f"no tiles variant: {detail['variants']!r}")
    manifest_url = f"/api/assets/{big_id}/tiles/manifest?v={version}"
    manifest = expect(client.request("GET", manifest_url), 200, "tile manifest")
    check(
        manifest.header("Cache-Control") == "private, max-age=31536000, immutable",
        f"manifest Cache-Control: {manifest.header('Cache-Control')}",
    )
    body = manifest.json()
    check(
        (body["width"], body["height"], body["tileSize"], body["format"])
        == (5200, 3400, 512, "webp"),
        f"manifest: {body!r}",
    )
    check(str(body["tileCount"]) == facts.split("|")[-1], f"tile count {body['tileCount']}")
    tile_url = body["tileUrl"].format(level=body["maxLevel"], x=1, y=1)
    for _ in range(2):  # the second is a ciphertext-cache hit
        tile = expect(client.request("GET", tile_url, headers={"Accept": "*/*"}), 200, "tile")
        check(tile.body[:4] == b"RIFF" and tile.body[8:12] == b"WEBP", "tile is not WebP")
        check(tile.header("Content-Encoding") is None, "tile compressed")
        check(
            tile.header("Cache-Control") == "private, max-age=31536000, immutable",
            f"tile Cache-Control: {tile.header('Cache-Control')}",
        )
        check_security_headers(tile, tile_url, MEDIA_HEADERS)
    log(f"deep zoom: {body['tileCount']} tiles over {len(body['levels'])} levels ({facts})")


def kit_groups(kit: str) -> list[str]:
    parts = kit.strip().split("-")
    check(parts[0] == "OPK1" and len(parts) == 13, f"unexpected kit format ({len(parts)} parts)")
    return parts[1:]


@dataclass
class ExternalKey:
    """A key from ``openphotos keys init``: the env value (which is the kit) and its key id."""

    value: str
    key_id: str


def keys_init() -> ExternalKey:
    """Runs ``openphotos keys init`` in the server image with no network and no writable disk,
    then ``openphotos keys check --stdin`` on its output and on a truncated value."""
    sandbox = ["docker", "run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL"]
    check_cmd = [*sandbox, "-i", SERVER_IMAGE, "openphotos", "keys", "check", "--stdin"]
    out = run([*sandbox, SERVER_IMAGE, "openphotos", "keys", "init"], input_bytes=b"").stdout
    text = out.decode()
    values = [line for line in text.splitlines() if line and not line.startswith("#")]
    check(len(values) == 1, f"keys init printed {len(values)} lines that are not comments")
    name, _, value = values[0].partition("=")
    check(name == "OPENPHOTOS_MASTER_KEY", f"keys init printed {name!r}")
    if os.environ.get("GITHUB_ACTIONS"):
        print(f"::add-mask::{value}", flush=True)
    check("nobody can recover your photos" in text, "keys init printed no warning")
    key_id = re.search(r"Key id: ([0-9a-f]{16})", text)
    check(key_id, "keys init printed no key id")
    assert key_id is not None
    checked = run(check_cmd, input_bytes=out).stdout.decode()
    check(key_id.group(1) in checked and value not in checked, "keys check did not accept it")
    refused = run(check_cmd, input_bytes=value[:-6].encode(), check_rc=False)
    check(refused.returncode == 2, f"keys check accepted a truncated key ({refused.returncode})")
    check(value.encode() not in refused.stdout + refused.stderr, "keys check printed the key")
    log(f"keys init made key {key_id.group(1)}; keys check accepts it, refuses a truncated one")
    return ExternalKey(value, key_id.group(1))


def make_db_tls(work: Path) -> Path:
    """A throwaway CA and a server certificate for the host name "db" (for verify-full)."""
    tls = work / "db-tls"
    tls.mkdir()
    ca_key, ca, key, csr, cert, ext = (
        tls / name
        for name in ("ca.key", "ca.crt", "server.key", "server.csr", "server.crt", "server.ext")
    )
    new_key = ["openssl", "req", "-newkey", "rsa:2048", "-nodes"]
    run([*new_key, "-x509", "-days", "2", "-subj", "/CN=openphotos smoke db CA"]
        + ["-keyout", str(ca_key), "-out", str(ca)])  # fmt: skip
    run([*new_key, "-subj", "/CN=db", "-keyout", str(key), "-out", str(csr)])
    ext.write_text("subjectAltName=DNS:db\nextendedKeyUsage=serverAuth\n", encoding="utf-8")
    run(["openssl", "x509", "-req", "-in", str(csr), "-CA", str(ca), "-CAkey", str(ca_key)]
        + ["-CAcreateserial", "-days", "2", "-extfile", str(ext), "-out", str(cert)])  # fmt: skip
    ca_key.unlink()
    ca.chmod(0o644)
    cert.chmod(0o644)
    # Postgres refuses a key that others can read; it runs as uid 999.
    run(sudo(["chown", "999:999", str(key)]))
    run(sudo(["chmod", "600", str(key)]))
    return tls


def check_external_mounts(stack: Stack) -> None:
    """No keys volume anywhere; the master key arrives only in the environment."""
    for service in ("api", "worker"):
        mounts = [m.get("Destination", "") for m in stack.inspect(service).get("Mounts") or []]
        check(
            not any(m.startswith("/run/openphotos/keys") for m in mounts),
            f"{service} has a keys mount: {mounts}",
        )
        env = run(
            stack.compose("exec", "-T", service, "printenv", "OPENPHOTOS_MASTER_KEY_FILE"),
            check_rc=False,
        )
        check(not env.stdout.strip(), f"{service}: OPENPHOTOS_MASTER_KEY_FILE is set")
    log("api and worker have no keys volume and no key file")


def check_db_tls(stack: Stack) -> None:
    """Every TCP connection to Postgres is TLS (the services use sslmode=verify-full)."""
    rows = psql(
        stack,
        "SELECT a.application_name || ':' || s.ssl FROM pg_stat_ssl s"
        " JOIN pg_stat_activity a USING (pid)"
        " WHERE a.backend_type = 'client backend' AND a.client_addr IS NOT NULL",
    ).split()
    check(rows, "no TCP connections to Postgres")
    plain = [row for row in rows if row.rpartition(":")[2] not in ("t", "true")]
    check(not plain, f"connections without TLS: {plain}")
    log(f"all {len(rows)} TCP connections to Postgres use TLS (verify-full)")


def check_worker_health(stack: Stack) -> None:
    script = (
        "import json, urllib.request\n"
        f"r = urllib.request.urlopen('http://127.0.0.1:{WORKER_HEALTH_PORT}/healthz', timeout=5)\n"
        "print(r.status, json.dumps(json.load(r)))\n"
    )
    out = run(stack.compose("exec", "-T", "worker", "python", "-c", script)).stdout.decode()
    status, _, body = out.strip().partition(" ")
    health = json.loads(body)
    check(status == "200" and health["status"] == "ok", f"worker /healthz: {out!r}")
    check(health["database"] == "ok" and health["loop"] == "alive", f"worker /healthz: {health}")
    log(f"worker GET /healthz: {health}")


def flow(
    stack: Stack,
    client: Client,
    setup_token: str,
    s3_key: str,
    s3_secret: str,
    key_dir: Path,
    external: ExternalKey | None = None,
) -> None:
    email, password = "owner@example.com", "smoke-" + secrets.token_urlsafe(24)
    setup = client.request(
        "POST",
        "/api/auth/setup",
        json_body={
            "setupToken": setup_token,
            "email": email,
            "name": "Smoke Owner",
            "password": password,
        },
    )
    expect(setup, (200, 201), "first-run setup")
    check(client.cookie, "setup did not set the __Host- session cookie")
    check_security_headers(setup, "/api/auth/setup")

    # A fresh sign-in, with a spoofed X-Forwarded-For that must not become the client address.
    client.cookie = None
    sign_in = client.request(
        "POST",
        "/api/auth/sign-in/email",
        json_body={"email": email, "password": password},
        headers={"X-Forwarded-For": SPOOFED_IP},
    )
    expect(sign_in, 200, "sign-in")
    check(client.cookie, "sign-in did not set the session cookie")
    session = expect(client.request("GET", "/api/auth/get-session"), 200, "get-session").json()
    check(session and session["user"]["email"] == email, f"get-session: {session!r}")
    me = expect(client.request("GET", "/api/me"), 200, "/api/me").json()
    check(me.get("libraryId"), f"/api/me: {me!r}")
    log("owner created, signed in, library created")
    check_maps(client)

    keys = expect(client.request("GET", "/api/admin/keys"), 200, "key status").json()
    check(keys["status"] == "setup_required", f"key status: {keys['status']}")
    if external is not None:
        check(keys.get("keySource") == "environment", f"key source: {keys.get('keySource')}")
        check(keys.get("masterKeyId") == external.key_id, f"key id: {keys.get('masterKeyId')}")
        check(keys.get("diskEncryptionAckRequired") is False, "disk ack asked in external mode")
    kit = expect(client.request("POST", "/api/admin/keys/setup", json_body={}), 201, "key setup")
    check("no-store" in (kit.header("Cache-Control") or ""), "kit response is cacheable")
    kit_body = kit.json()
    if external is not None:
        # Nothing to show: the owner already holds the kit keys init printed.
        check(kit_body["kit"] is None and kit_body["external"] is True, f"setup: {kit_body!r}")
        check(external.value.encode() not in kit.body, "setup echoed the external key")
        groups = kit_groups(external.value)
    else:
        groups = kit_groups(kit_body["kit"])
    answer = [groups[n - 1] for n in kit_body["challenge"]["groups"]]
    confirmed = expect(
        client.request("POST", "/api/admin/keys/confirm", json_body={"groups": answer}),
        200,
        "kit confirm",
    ).json()
    check(confirmed["status"] == "ready", f"after confirm: {confirmed['status']}")
    if external is not None:
        rotation = expect(
            client.request("POST", "/api/admin/keys/rotation", json_body={}), 409, "rotation"
        ).json()
        check(rotation["detail"]["code"] == "master_key_external", f"rotation: {rotation!r}")
        log("external key registered and kit confirmed; master-key rotation answers 409")
    else:
        expect(
            client.request(
                "PUT", "/api/admin/keys/acknowledgements", json_body={"diskEncryption": True}
            ),
            200,
            "disk encryption ack",
        )
        mode_owner = run(sudo(["stat", "-c", "%a %u", str(key_dir / "master.key")])).stdout
        check(
            mode_owner.decode().split() == ["600", "10001"],
            f"master.key mode/owner: {mode_owner.decode().strip()}",
        )
        log("keys set up and kit confirmed; master.key is 0600, uid 10001")

    storage = client.request(
        "PUT",
        "/api/admin/storage",
        json_body={
            "provider": "s3",
            "bucket": BUCKET,
            "region": "us-east-1",
            "endpoint": "http://seaweedfs:8333",
            "pathStyle": True,
            "prefix": "",
            "credentials": {"accessKeyId": s3_key, "secretAccessKey": s3_secret},
        },
        timeout=180,
    )
    expect(storage, 200, "connect bucket")
    check(s3_secret.encode() not in storage.body, "bucket secret echoed in the response")
    log("bucket connected")

    original = JPEG + secrets.token_bytes(PART_BYTES + 64 * 1024 - len(JPEG))
    asset_id, part_count = upload_file(client, "smoke.jpg", original, "image/jpeg")
    check(part_count >= 2, f"expected at least 2 parts, got {part_count}")
    log(f"uploaded {len(original)} bytes in {part_count} parts; asset {asset_id}")

    wait_for_stage(client, "thumb")
    rows = psql(
        stack, f"SELECT role FROM stored_objects WHERE asset_id = '{asset_id}' ORDER BY role"
    ).split()
    wanted = {"original", "thumb256", "thumb_s", "thumb_m", "preview2048"}
    check(wanted <= set(rows), f"stored objects: {rows}")
    status = psql(
        stack, f"SELECT preview_status, width, height FROM assets WHERE id = '{asset_id}'"
    )
    check(status == "ready|96|64", f"asset preview status: {status!r}")
    log(f"thumbnail job done; stored objects {rows}")

    # Media through the proxy (OP-029): the decrypted thumbnail, uncompressed, with the media
    # endpoint's own CSP; a Range request on the original passes through as 206.
    thumb_url = f"/api/assets/{asset_id}/thumb"
    thumb = expect(
        client.request(
            "GET", thumb_url, headers={"Accept": "image/webp,*/*", "Accept-Encoding": "gzip, zstd"}
        ),
        200,
        "thumbnail",
    )
    check(thumb.body[:4] == b"RIFF" and thumb.body[8:12] == b"WEBP", "thumbnail is not WebP")
    check(thumb.header("Content-Encoding") is None, "media response compressed")
    check_security_headers(thumb, thumb_url, MEDIA_HEADERS)
    # The sized thumbnails; the second request for thumb_s is answered from the API's ciphertext
    # cache.
    for variant in ("thumb_s", "thumb_m", "thumb_s"):
        sized = expect(
            client.request("GET", f"/api/assets/{asset_id}/{variant}", headers={"Accept": "*/*"}),
            200,
            variant,
        )
        check(sized.body[:4] == b"RIFF" and sized.body[8:12] == b"WEBP", f"{variant} is not WebP")
    check_cache(stack)
    ranged = expect(
        client.request(
            "GET",
            f"/api/assets/{asset_id}/original",
            headers={"Accept": "*/*", "Range": "bytes=0-1023", "Accept-Encoding": "gzip, zstd"},
        ),
        206,
        "original (Range)",
    )
    check(ranged.body == original[:1024], "Range response is not the start of the original")
    check(
        ranged.header("Content-Range") == f"bytes 0-1023/{len(original)}",
        f"Content-Range: {ranged.header('Content-Range')}",
    )
    check(ranged.header("Content-Encoding") is None, "original compressed")
    check_security_headers(ranged, "original (Range)", MEDIA_HEADERS)
    log(f"thumbnail ({len(thumb.body)} bytes) and a Range of the original served via the proxy")

    # Video (OP-028): a short H.264 clip with its index at the end (so it cannot be served as is),
    # made by the image's own ffmpeg. The worker probes and transcodes it in the scratch tmpfs;
    # the video variant then streams through the proxy with Range, uncompressed.
    clip = run(
        stack.compose(
            "exec",
            "-T",
            "worker",
            "sh",
            "-c",
            "ffmpeg -nostdin -v error -f lavfi -i testsrc=duration=3:size=320x240:rate=15"
            " -c:v libx264 -pix_fmt yuv420p -y /tmp/smoke.mp4 >&2"
            " && cat /tmp/smoke.mp4; rm -f /tmp/smoke.mp4",
        ),
        timeout=120,
    ).stdout
    check(clip[4:8] == b"ftyp", f"ffmpeg did not write an MP4 ({len(clip)} bytes)")
    video_id, _ = upload_file(client, "smoke.mp4", clip, "video/mp4")
    wait_for_stage(client, "video")
    video_facts = psql(
        stack,
        "SELECT a.preview_status, a.width, a.height, v.proxy_status FROM assets a"
        f" JOIN asset_videos v ON v.asset_id = a.id WHERE a.id = '{video_id}'",
    )
    check(video_facts.startswith("ready|320|240|"), f"video asset: {video_facts!r}")
    video = expect(
        client.request(
            "GET",
            f"/api/assets/{video_id}/video",
            headers={"Accept": "*/*", "Range": "bytes=0-99", "Accept-Encoding": "gzip, zstd"},
        ),
        206,
        "video (Range)",
    )
    check(len(video.body) == 100, f"video Range returned {len(video.body)} bytes")
    check(video.header("Content-Type") == "video/mp4", f"video type {video.header('Content-Type')}")
    check((video.header("Content-Range") or "").startswith("bytes 0-99/"), "video Content-Range")
    check(video.header("Content-Encoding") is None, "video compressed")
    check_security_headers(video, "video (Range)", MEDIA_HEADERS)
    log(f"video probed and processed ({video_facts}); Range of the video served via the proxy")

    check_deep_zoom(stack, client)

    backup = run(
        stack.compose("exec", "-T", "worker", "openphotos", "backup", "create"), timeout=300
    ).stdout.decode()
    check("stored at backups/" in backup, f"backup output: {backup!r}")
    log(f"encrypted backup ok: {backup.strip()}")

    audit = expect(client.request("GET", "/api/admin/audit-log?limit=200"), 200, "audit log").json()
    entries = audit if isinstance(audit, list) else audit.get("entries", [])
    seen = {}
    for entry in entries:
        detail = entry.get("detail") or {}
        if entry["action"] == "auth.login.success" and detail.get("method") == "password":
            seen.setdefault("auth", detail.get("ip"))
        if entry["action"] == "storage.save":
            seen.setdefault("api", detail.get("ip"))
    for service in ("auth", "api"):
        ip = seen.get(service)
        check(ip, f"no client address recorded by {service}: {seen}")
        ipaddress.ip_address(ip)
        check(ip != SPOOFED_IP, f"{service} trusted a spoofed X-Forwarded-For ({ip})")
        check(ip != PROXY_IP, f"{service} recorded the proxy's address, not the client's")
    log(f"client address as seen through the proxy: auth {seen['auth']}, api {seen['api']}")


# --- orchestration ------------------------------------------------------------------------------


def write_env(work: Path) -> tuple[Path, dict[str, str]]:
    values = {
        "OPENPHOTOS_DOMAIN": DOMAIN,
        "POSTGRES_PASSWORD": secrets.token_hex(32),
        "BETTER_AUTH_SECRET": base64.b64encode(secrets.token_bytes(32)).decode(),
        "OPENPHOTOS_SETUP_TOKEN": secrets.token_hex(24),
        "OPENPHOTOS_KEY_DIR": str(work / "keys"),
        "OPENPHOTOS_SEAWEEDFS_S3_CONFIG": str(work / "seaweedfs-s3.json"),
        "OPENPHOTOS_PROXY_IP": PROXY_IP,
        # Not on every address: some GitHub runners have a listener of their own on 127.0.0.2:443
        # ("outbound-proxy"), and binding 0.0.0.0:443 then fails with "address already in use".
        "OPENPHOTOS_PUBLISH_HTTPS": "127.0.0.1:443",
        # They would download the models. tests/ml and the CI job "ML models" are for that.
        "OPENPHOTOS_SMART_SEARCH": "off",
        "OPENPHOTOS_FACES": "off",
        "OPENPHOTOS_TEXT": "off",
        "S3_KEY": "smoke" + secrets.token_hex(8),
        "S3_SECRET": secrets.token_urlsafe(32),
    }
    if os.environ.get("GITHUB_ACTIONS"):
        for name in (
            "POSTGRES_PASSWORD",
            "BETTER_AUTH_SECRET",
            "OPENPHOTOS_SETUP_TOKEN",
            "S3_SECRET",
        ):
            print(f"::add-mask::{values[name]}", flush=True)
    env_file = work / ".env"
    env_file.write_text(
        "".join(f"{k}={v}\n" for k, v in values.items() if not k.startswith("S3_")),
        encoding="utf-8",
    )
    env_file.chmod(0o600)
    s3_config = {
        "identities": [
            {
                "name": "openphotos",
                "credentials": [{"accessKey": values["S3_KEY"], "secretKey": values["S3_SECRET"]}],
                "actions": ["Admin", "Read", "Write", "List", "Tagging"],
            }
        ]
    }
    (work / "seaweedfs-s3.json").write_text(json.dumps(s3_config), encoding="utf-8")
    run(sudo(["chown", "1000:1000", str(work / "seaweedfs-s3.json")]))
    run(sudo(["chmod", "600", str(work / "seaweedfs-s3.json")]))
    run(sudo(["install", "-d", "-o", "10001", "-g", "10001", "-m", "700", str(work / "keys")]))
    return env_file, values


def wait_healthy(stack: Stack, timeout: float = 420, *, worker_probe: bool = False) -> None:
    deadline = time.monotonic() + timeout
    services = [*SERVICES_HEALTHY, "worker"] if worker_probe else SERVICES_HEALTHY
    while True:
        states = {}
        for service in services:
            state = stack.inspect(service)["State"]
            states[service] = (state.get("Health") or {}).get("Status", state["Status"])
        migrate = stack.inspect("migrate")["State"]
        worker = stack.inspect("worker")["State"]
        check(
            not (migrate["Status"] == "exited" and migrate["ExitCode"] != 0),
            f"migrate failed with exit code {migrate['ExitCode']}",
        )
        if (
            all(s == "healthy" for s in states.values())
            and worker["Status"] == "running"
            and migrate["Status"] == "exited"
        ):
            log(f"stack healthy: {states}")
            return
        check(time.monotonic() < deadline, f"stack not healthy in time: {states}")
        time.sleep(3)


def create_bucket(stack: Stack) -> None:
    command = f"s3.bucket.create --name {BUCKET}"
    deadline = time.monotonic() + 120
    while True:
        proc = run(
            stack.compose("exec", "-T", "seaweedfs", "weed", "shell"),
            check_rc=False,
            input_bytes=command.encode() + b"\n",
        )
        listed = run(
            stack.compose("exec", "-T", "seaweedfs", "weed", "shell"),
            check_rc=False,
            input_bytes=b"s3.bucket.list\n",
        ).stdout.decode()
        if BUCKET in listed:
            log(f"bucket {BUCKET} created in SeaweedFS")
            return
        check(
            time.monotonic() < deadline,
            f"could not create the bucket: {proc.stdout!r} {proc.stderr!r} {listed!r}",
        )
        time.sleep(3)


def fetch_ca(stack: Stack, work: Path) -> Path:
    target = work / "caddy-root.crt"
    deadline = time.monotonic() + 60
    while True:
        proc = run(
            stack.compose("cp", "proxy:/data/caddy/pki/authorities/local/root.crt", str(target)),
            check_rc=False,
        )
        if proc.returncode == 0 and target.exists():
            return target
        check(time.monotonic() < deadline, "Caddy's local root certificate did not appear")
        time.sleep(2)


def start(stack: Stack) -> None:
    """``docker compose up -d``. When it fails, says first who holds the host's ports: "address
    already in use" does not name the process, and the runner is gone afterwards."""
    try:
        run(stack.compose("up", "-d"), timeout=900)
    except SmokeFailure:
        dump_port_holders()
        raise


def dump_port_holders() -> None:
    """The listeners on 80 and 443 with their processes, and every container, stopped ones too."""
    for cmd in (
        sudo(["ss", "-Hltnup", "sport = :80 or sport = :443"]),
        ["docker", "ps", "-a", "--no-trunc", "--format", "{{.Names}}\t{{.Status}}\t{{.Ports}}"],
    ):
        proc = run(cmd, check_rc=False)
        said = (proc.stdout + proc.stderr).decode(errors="replace").strip()
        log(f"$ {' '.join(cmd)}\n{said or '(nothing)'}")


def dump_logs(stack: Stack) -> None:
    proc = run(stack.compose("logs", "--no-color", "--timestamps"), check_rc=False)
    sys.stdout.write(proc.stdout.decode(errors="replace"))
    sys.stdout.write(proc.stderr.decode(errors="replace"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--keep", action="store_true", help="leave the stack running")
    parser.add_argument("--no-build", action="store_true", help="do not build the images")
    parser.add_argument(
        "--external-key",
        action="store_true",
        help="external master key, disk scratch, Postgres TLS (scripts/compose.external-key.yml)",
    )
    args = parser.parse_args()

    work = Path(tempfile.mkdtemp(prefix="openphotos-smoke-"))
    env_file, values = write_env(work)
    stack = Stack(env_file)
    external: ExternalKey | None = None
    ok = False
    try:
        run(stack.compose("config", "--quiet"))
        log("compose.yml is valid")
        if not args.no_build:
            log("building images")
            run(stack.compose("build"), timeout=3600)
        if args.external_key:
            external = keys_init()
            tls = make_db_tls(work)
            with env_file.open("a", encoding="utf-8") as f:
                f.write(f"OPENPHOTOS_MASTER_KEY={external.value}\n")
                f.write(f"OPENPHOTOS_SMOKE_DB_TLS={tls}\n")
            stack.overlays.append(EXTERNAL_OVERLAY)
            run(stack.compose("config", "--quiet"))
            log("compose.yml with scripts/compose.external-key.yml is valid")
        start(stack)
        wait_healthy(stack, worker_probe=external is not None)
        check_hardening(stack)
        check_ports_closed()
        check_isolation(stack)
        check_scratch(stack, on_disk=external is not None)
        if external is not None:
            check_external_mounts(stack)
            check_db_tls(stack)
            check_worker_health(stack)
        create_bucket(stack)
        client = Client(fetch_ca(stack, work))
        check_web(client)
        flow(
            stack,
            client,
            values["OPENPHOTOS_SETUP_TOKEN"],
            values["S3_KEY"],
            values["S3_SECRET"],
            work / "keys",
            external,
        )
        if external is not None:
            check_db_tls(stack)
            check_worker_health(stack)
        ok = True
        log("ALL CHECKS PASSED")
        return 0
    except SmokeFailure as exc:
        log(f"FAILED: {exc}")
        return 1
    finally:
        if not ok:
            dump_logs(stack)
        if not args.keep:
            run(stack.compose("down", "--volumes", "--remove-orphans"), check_rc=False)
            run(sudo(["rm", "-rf", str(work)]), check_rc=False)
            shutil.rmtree(work, ignore_errors=True)
        else:
            log(f"stack left running; env file {env_file}")


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Smoke test of the Cloudflare Tunnel overlay (deploy/cloudflare/compose.tunnel.yml).

There is no Cloudflare account in CI, so everything except Cloudflare's own network is tested:
the cloudflared service is replaced by a stand-in at the same fixed address
(scripts/tunnel_smoke/compose.standin.yml and standin.py) that does what cloudflared does with the
documented public hostname settings: HTTPS to proxy:443 with SNI = the public host name, no
certificate check, and CF-Connecting-IP set to a visitor address (203.0.113.7).

Checks:

* `docker compose config` of compose.yml + the overlay: the proxy publishes no ports and is on the
  frontend network only; cloudflared is pinned by digest, has the same hardening as the other
  services, the fixed frontend address and `tunnel --no-autoupdate run`; the token is required.
* Running stack (SeaweedFS profile): every service hardened, the proxy publishes no host ports and
  nothing answers on the host's ports 80 and 443.
* Through the stand-in: /api/health, the sign-in page and the setup status, with the security
  headers (HSTS included); first-run setup sets the __Host- Secure session cookie; sign-in, keys,
  the SeaweedFS bucket, an upload of an 8 MiB part plus a second part, and an SSE stream on
  /api/events that delivers `hello` and a heartbeat.
* The client address the auth service and the API record (audit log) is the visitor address from
  CF-Connecting-IP, never a spoofed X-Forwarded-For, cloudflared's or the proxy's address.
* Another container on the frontend network that sends CF-Connecting-IP and X-Forwarded-For
  directly to the proxy is not trusted: its own address is recorded.

Linux with Docker and the compose plugin (2.24.4 or later), sudo for the key directory unless run
as root. Standard library only; reuses scripts/deploy_smoke.py. From the repository root:

    python3 scripts/tunnel_smoke.py            # build, test, tear down
    python3 scripts/tunnel_smoke.py --keep     # leave the stack running
    python3 scripts/tunnel_smoke.py --no-build # use images built before
"""

from __future__ import annotations

import argparse
import http.client
import json
import re
import secrets
import shutil
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import deploy_smoke as ds  # noqa: E402

ds.PROJECT = "openphotos-tunnel"
# A real-looking name, so a missing `tls internal` would show (Caddy would try ACME and fail).
ds.DOMAIN = "photos.example.com"
DOMAIN = ds.DOMAIN
ORIGIN = f"https://{DOMAIN}"
STANDIN_PORT = 18080
STANDIN = f"http://127.0.0.1:{STANDIN_PORT}"
VISITOR_IP = "203.0.113.7"  # what the stand-in puts in CF-Connecting-IP
SPOOFED_XFF = "192.0.2.55"  # what a visitor puts in X-Forwarded-For
CLOUDFLARED_IP = "172.31.253.20"  # the overlay's default
STRANGER_IP = "172.31.253.99"  # another container on the frontend network
STRANGER_CLAIM = "198.51.100.23"  # what it claims in CF-Connecting-IP
TOKEN = "ci-tunnel-token-not-a-real-one"
OVERLAY = ds.ROOT / "deploy" / "cloudflare" / "compose.tunnel.yml"
STANDIN_COMPOSE = HERE / "tunnel_smoke" / "compose.standin.yml"
STANDIN_SCRIPT = HERE / "tunnel_smoke" / "standin.py"
HARDENING_KEYS = ("read_only", "cap_drop", "security_opt", "tmpfs", "logging", "restart")


def log(message: str) -> None:
    print(f"[tunnel-smoke] {message}", flush=True)


@dataclass
class TunnelStack(ds.Stack):
    standin: bool = True

    def compose(self, *args: str) -> list[str]:
        files = [ds.ROOT / "compose.yml", OVERLAY, *([STANDIN_COMPOSE] if self.standin else [])]
        cmd = ["docker", "compose", "--project-name", ds.PROJECT, "--env-file", str(self.env_file)]
        for path in files:
            cmd += ["-f", str(path)]
        return [*cmd, "--profile", "seaweedfs", *args]


@dataclass
class Client:
    """HTTP to the stand-in, as a browser on https://photos.example.com would send it to
    Cloudflare. Same interface as deploy_smoke.Client, so its upload helper works with it."""

    cookie: str | None = None

    def request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        json_body: object | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 120,
    ) -> ds.Response:
        all_headers = {"Accept": "application/json", "Host": DOMAIN}
        if method not in ("GET", "HEAD"):
            all_headers |= ds.CSRF | {"Origin": ORIGIN}
        if json_body is not None:
            body = json.dumps(json_body).encode()
            all_headers["Content-Type"] = "application/json"
        if self.cookie:
            all_headers["Cookie"] = self.cookie
        all_headers |= headers or {}
        req = urllib.request.Request(STANDIN + path, data=body, method=method, headers=all_headers)
        opener = urllib.request.build_opener(ds.NoRedirect())
        try:
            with opener.open(req, timeout=timeout) as resp:
                response = ds.Response(resp.status, resp.headers, resp.read())
        except urllib.error.HTTPError as err:
            response = ds.Response(err.code, err.headers, err.read())
        ds.Client._keep_cookie(self, response)  # type: ignore[arg-type]
        return response


# --- configuration ------------------------------------------------------------------------------


def check_config(stack: TunnelStack) -> None:
    """The overlay as Compose resolves it, without the CI stand-in."""
    real = TunnelStack(stack.env_file, standin=False)
    ds.run(real.compose("config", "--quiet"))
    config = json.loads(ds.run(real.compose("config", "--format", "json")).stdout)
    services = config["services"]
    proxy, cloudflared = services["proxy"], services["cloudflared"]

    ds.check(not proxy.get("ports"), f"proxy publishes ports: {proxy.get('ports')}")
    ds.check(set(proxy["networks"]) == {"frontend"}, f"proxy networks: {proxy['networks']}")
    ds.check(
        proxy["networks"]["frontend"]["ipv4_address"] == ds.PROXY_IP, "proxy lost its fixed address"
    )
    env = proxy["environment"]
    ds.check(env.get("OPENPHOTOS_EDGE") == "cloudflare-tunnel", f"proxy edge mode: {env}")
    ds.check(env.get("OPENPHOTOS_CLOUDFLARED_IP") == CLOUDFLARED_IP, f"trusted address: {env}")

    image = cloudflared["image"]
    ds.check(
        re.fullmatch(r"cloudflare/cloudflared:\d{4}\.\d+\.\d+@sha256:[0-9a-f]{64}", image),
        f"cloudflared image is not pinned by version and digest: {image}",
    )
    ds.check(
        cloudflared.get("command") == ["tunnel", "--no-autoupdate", "run"],
        f"cloudflared command: {cloudflared.get('command')}",
    )
    ds.check(cloudflared["environment"].get("TUNNEL_TOKEN") == TOKEN, "tunnel token not passed")
    ds.check(not cloudflared.get("ports"), "cloudflared publishes ports")
    ds.check(
        cloudflared["networks"]["frontend"]["ipv4_address"] == CLOUDFLARED_IP
        and "edge" in cloudflared["networks"],
        f"cloudflared networks: {cloudflared['networks']}",
    )
    for key in HARDENING_KEYS:
        ds.check(
            cloudflared.get(key) == proxy.get(key),
            f"cloudflared {key} differs from the other services: "
            f"{cloudflared.get(key)!r} != {proxy.get(key)!r}",
        )
    ds.check(
        cloudflared.get("user") == "65532:65532", f"cloudflared user {cloudflared.get('user')}"
    )
    limits = cloudflared.get("deploy", {}).get("resources", {}).get("limits", {})
    ds.check(limits.get("memory") and limits.get("pids"), f"cloudflared limits: {limits}")

    # Without the overlay nothing changes: the default edge mode, ports published.
    default = json.loads(
        ds.run(
            [
                "docker",
                "compose",
                "--project-name",
                ds.PROJECT,
                "--env-file",
                str(stack.env_file),
                "-f",
                str(ds.ROOT / "compose.yml"),
                "config",
                "--format",
                "json",
            ]
        ).stdout
    )["services"]["proxy"]
    ds.check(default["environment"].get("OPENPHOTOS_EDGE") == "direct", "default edge mode")
    ds.check(len(default.get("ports") or []) == 3, "default proxy ports changed")
    ds.check(set(default["networks"]) == {"edge", "frontend"}, "default proxy networks changed")

    # The token is required.
    no_token = stack.env_file.with_name("no-token.env")
    no_token.write_text(
        "".join(
            line + "\n"
            for line in stack.env_file.read_text(encoding="utf-8").splitlines()
            if not line.startswith("OPENPHOTOS_CLOUDFLARE_TUNNEL_TOKEN=")
        ),
        encoding="utf-8",
    )
    proc = ds.run(TunnelStack(no_token, standin=False).compose("config", "--quiet"), check_rc=False)
    ds.check(
        proc.returncode != 0 and b"OPENPHOTOS_CLOUDFLARE_TUNNEL_TOKEN" in proc.stderr,
        f"config without a token: exit {proc.returncode}, {proc.stderr!r}",
    )
    log("overlay config ok: no proxy ports, frontend only, cloudflared pinned and hardened")


# --- running stack ------------------------------------------------------------------------------


def check_containers(stack: TunnelStack) -> None:
    for service in [*ds.SERVICES_ALL, "cloudflared"]:
        info = stack.inspect(service)
        config, host = info["Config"], info["HostConfig"]
        user = config.get("User") or ""
        ds.check(user and user.split(":")[0] not in ("0", "root"), f"{service}: runs as root")
        ds.check(host.get("ReadonlyRootfs") is True, f"{service}: root filesystem is writable")
        ds.check("ALL" in (host.get("CapDrop") or []), f"{service}: capabilities not dropped")
        ds.check(
            any(o.startswith("no-new-privileges") for o in host.get("SecurityOpt") or []),
            f"{service}: no-new-privileges missing",
        )
        ds.check(
            host.get("Memory", 0) > 0 and (host.get("PidsLimit") or 0) > 0, f"{service}: limits"
        )
        published = {p: b for p, b in (host.get("PortBindings") or {}).items() if b}
        live = {p: b for p, b in (info["NetworkSettings"].get("Ports") or {}).items() if b}
        if service == "cloudflared":  # the CI stand-in's visitor side, loopback only
            ds.check(
                [b["HostIp"] for bindings in live.values() for b in bindings] == ["127.0.0.1"],
                f"stand-in published {live}",
            )
        else:
            ds.check(not published and not live, f"{service} publishes ports: {published} {live}")
    proxy_networks = set(stack.inspect("proxy")["NetworkSettings"]["Networks"])
    ds.check(proxy_networks == {f"{ds.PROJECT}_frontend"}, f"proxy networks: {proxy_networks}")
    cloudflared = stack.inspect("cloudflared")["NetworkSettings"]["Networks"]
    address = cloudflared[f"{ds.PROJECT}_frontend"].get("IPAddress")
    ds.check(address == CLOUDFLARED_IP, f"cloudflared frontend address {address}")
    for port in (80, 443):
        with socket.socket() as sock:
            sock.settimeout(2)
            ds.check(sock.connect_ex(("127.0.0.1", port)) != 0, f"port {port} open on the host")
    log("containers hardened; the proxy publishes nothing and has no network but frontend")


def check_web(client: Client) -> None:
    health = ds.expect(client.request("GET", "/api/health"), 200, "/api/health")
    ds.check(health.json().get("status") == "ok", f"/api/health: {health.body!r}")
    ds.check_security_headers(health, "/api/health")
    page = ds.expect(
        client.request("GET", "/sign-in", headers={"Accept": "text/html"}), 200, "/sign-in"
    )
    ds.check(b'<div id="root">' in page.body, "/sign-in is not the web client")
    ds.check_security_headers(page, "/sign-in")
    status = ds.expect(client.request("GET", "/api/auth/setup/status"), 200, "setup status")
    ds.check(status.json().get("needsSetup") is True, f"setup status: {status.body!r}")
    ds.check_security_headers(status, "/api/auth/setup/status")
    log("health, sign-in page and setup status answer through the tunnel, with HSTS and CSP")


def check_events(client: Client) -> None:
    """/api/events streams through the stand-in and Caddy: `hello`, then a heartbeat comment."""
    conn = http.client.HTTPConnection("127.0.0.1", STANDIN_PORT, timeout=45)
    try:
        conn.request(
            "GET",
            "/api/events",
            headers={"Host": DOMAIN, "Accept": "text/event-stream", "Cookie": client.cookie or ""},
        )
        response = conn.getresponse()
        ds.check(response.status == 200, f"/api/events: HTTP {response.status}")
        kind = response.getheader("Content-Type") or ""
        ds.check(kind.startswith("text/event-stream"), f"/api/events content type {kind}")
        started, seen = time.monotonic(), []
        while time.monotonic() - started < 40:
            line = response.readline().decode().rstrip("\r\n")
            seen.append(line)
            if line.startswith(":"):
                break
        ds.check("event: hello" in seen, f"no hello event: {seen}")
        ds.check(seen and seen[-1].startswith(":"), f"no heartbeat within 40 s: {seen}")
        log(f"SSE ok: hello and a heartbeat after {time.monotonic() - started:.1f} s")
    finally:
        conn.close()


def flow(stack: TunnelStack, client: Client, values: dict[str, str]) -> tuple[str, str]:
    email, password = "owner@example.com", "tunnel-" + secrets.token_urlsafe(24)
    setup = client.request(
        "POST",
        "/api/auth/setup",
        json_body={
            "setupToken": values["OPENPHOTOS_SETUP_TOKEN"],
            "email": email,
            "name": "Tunnel Owner",
            "password": password,
        },
    )
    ds.expect(setup, (200, 201), "first-run setup")
    cookies = [c for c in setup.headers.get_all("Set-Cookie") or [] if c.startswith("__Host-")]
    ds.check(cookies, "setup did not set a __Host- cookie")
    attributes = {a.strip().split("=")[0].lower() for a in cookies[0].split(";")[1:]}
    ds.check({"secure", "httponly", "path"} <= attributes, f"session cookie: {cookies[0]!r}")

    client.cookie = None
    sign_in = client.request(
        "POST",
        "/api/auth/sign-in/email",
        json_body={"email": email, "password": password},
        headers={"X-Forwarded-For": SPOOFED_XFF},
    )
    ds.expect(sign_in, 200, "sign-in")
    ds.check(client.cookie, "sign-in did not set the session cookie")
    ds.expect(client.request("GET", "/api/me"), 200, "/api/me")
    log("owner created and signed in through the tunnel")

    kit = ds.expect(client.request("POST", "/api/admin/keys/setup", json_body={}), 201, "keys")
    body = kit.json()
    groups = ds.kit_groups(body["kit"])
    answer = [groups[n - 1] for n in body["challenge"]["groups"]]
    ds.expect(
        client.request("POST", "/api/admin/keys/confirm", json_body={"groups": answer}),
        200,
        "kit confirm",
    )
    ds.create_bucket(stack)
    storage = client.request(
        "PUT",
        "/api/admin/storage",
        json_body={
            "provider": "s3",
            "bucket": ds.BUCKET,
            "region": "us-east-1",
            "endpoint": "http://seaweedfs:8333",
            "pathStyle": True,
            "prefix": "",
            "credentials": {
                "accessKeyId": values["S3_KEY"],
                "secretAccessKey": values["S3_SECRET"],
            },
        },
        timeout=180,
    )
    ds.expect(storage, 200, "connect bucket")
    log("keys set up and bucket connected")

    # One full 8 MiB part and a small second one, through Caddy's 16 MiB upload-part limit.
    original = ds.JPEG + secrets.token_bytes(ds.PART_BYTES + 64 * 1024 - len(ds.JPEG))
    asset_id, parts = ds.upload_file(client, "tunnel.jpg", original, "image/jpeg")  # type: ignore[arg-type]
    ds.check(parts == 2, f"expected 2 parts, got {parts}")
    log(f"uploaded {len(original)} bytes in {parts} parts (8 MiB + 64 KiB); asset {asset_id}")

    check_map_ranges(client)
    check_events(client)
    return email, password


def check_map_ranges(client: Client) -> None:
    """The bundled world map archive (/api/maps/*.pmtiles) keeps its byte ranges through the
    tunnel: 206 with the right Content-Range, a strong ETag, and no compression, although the
    request offers every encoding a browser does."""
    world = ds.expect(client.request("GET", "/api/maps"), 200, "/api/maps").json()["world"]
    url, size = world["url"], world["sizeBytes"]
    ds.check(url.endswith(".pmtiles"), f"world map url {url!r}")
    browser = {"Accept": "*/*", "Accept-Encoding": "gzip, deflate, br, zstd"}
    head = ds.expect(
        client.request("GET", url, headers=browser | {"Range": "bytes=0-126"}), 206, "map range"
    )
    ds.check(head.body.startswith(b"PMTiles\x03") and len(head.body) == 127, "map header bytes")
    ds.check(
        head.header("Content-Range") == f"bytes 0-126/{size}",
        f"map Content-Range {head.header('Content-Range')!r}",
    )
    ds.check(
        head.header("Content-Encoding") is None, f"map range {head.header('Content-Encoding')}"
    )
    etag = head.header("ETag") or ""
    ds.check(etag.startswith('"'), f"map ETag is not strong: {etag!r}")
    tail = ds.expect(
        client.request("GET", url, headers=browser | {"Range": "bytes=-16"}), 206, "map suffix"
    )
    ds.check(
        len(tail.body) == 16
        and tail.header("Content-Range") == f"bytes {size - 16}-{size - 1}/{size}",
        f"map suffix range: {len(tail.body)} bytes, {tail.header('Content-Range')!r}",
    )
    ds.check(tail.header("Content-Encoding") is None, "map suffix range compressed")
    log(f"map archive ranges pass through uncompressed ({url}, {size} bytes)")


STRANGER = r"""
import http.client, json, os, socket, ssl
domain, claim = os.environ["DOMAIN"], os.environ["CLAIM"]
tls = ssl.create_default_context()
tls.check_hostname = False
tls.verify_mode = ssl.CERT_NONE

def call(method, path, body=None, cookie=None):
    conn = http.client.HTTPSConnection("proxy", 443, timeout=60)
    raw = socket.create_connection(("proxy", 443), 10)
    conn.sock = tls.wrap_socket(raw, server_hostname=domain)
    headers = {"Host": domain, "CF-Connecting-IP": claim, "X-Forwarded-For": claim,
               "Origin": "https://" + domain, "X-OpenPhotos-CSRF": "1",
               "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if cookie:
        headers["Cookie"] = cookie
    conn.request(method, path, body=data, headers=headers)
    response = conn.getresponse()
    return response.status, response.getheaders(), response.read()

status, headers, _ = call("POST", "/api/auth/sign-in/email",
                          {"email": os.environ["EMAIL"], "password": os.environ["PASSWORD"]})
cookie = next(v.split(";")[0] for k, v in headers
              if k.lower() == "set-cookie" and v.startswith("__Host-openphotos.session_token="))
recheck, _, _ = call("POST", "/api/admin/storage/recheck", {}, cookie)
print(json.dumps({"signIn": status, "recheck": recheck}))
"""


def check_stranger(email: str, password: str) -> None:
    """A container on the frontend network that is not cloudflared claims an address in
    CF-Connecting-IP and X-Forwarded-For, signs in and rechecks the bucket."""
    proc = ds.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            f"{ds.PROJECT}_frontend",
            "--ip",
            STRANGER_IP,
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "-e",
            f"DOMAIN={DOMAIN}",
            "-e",
            f"CLAIM={STRANGER_CLAIM}",
            "-e",
            f"EMAIL={email}",
            "-e",
            f"PASSWORD={password}",
            "--entrypoint",
            "python",
            "openphotos-server:local",
            "-I",
            "-c",
            STRANGER,
        ],
        timeout=180,
    )
    result = json.loads(proc.stdout.decode().strip().splitlines()[-1])
    ds.check(result == {"signIn": 200, "recheck": 200}, f"stranger requests: {result}")
    log("a second container on the frontend network signed in and rechecked, sending CF headers")


def check_addresses(client: Client) -> None:
    audit = ds.expect(client.request("GET", "/api/admin/audit-log?limit=200"), 200, "audit").json()
    entries = audit if isinstance(audit, list) else audit.get("entries", [])
    seen: dict[str, list[str]] = {}
    for entry in entries:
        detail = entry.get("detail") or {}
        if entry["action"] in ("auth.login.success", "storage.save", "storage.recheck"):
            seen.setdefault(entry["action"], []).append(detail.get("ip"))
    log(f"recorded client addresses: {seen}")
    # The auth service: setup and sign-in via the tunnel, the stranger's sign-in direct.
    ds.check(
        set(seen.get("auth.login.success", [])) == {VISITOR_IP, STRANGER_IP},
        f"auth recorded {seen.get('auth.login.success')}, "
        f"expected {VISITOR_IP} (tunnel) and {STRANGER_IP} (direct)",
    )
    # The API: the bucket saved via the tunnel, rechecked by the stranger.
    ds.check(
        set(seen.get("storage.save", [])) == {VISITOR_IP},
        f"api recorded {seen.get('storage.save')}",
    )
    ds.check(
        set(seen.get("storage.recheck", [])) == {STRANGER_IP},
        f"api recorded {seen.get('storage.recheck')}",
    )
    log(
        f"auth and api record {VISITOR_IP} from CF-Connecting-IP via cloudflared, and the "
        f"stranger's own {STRANGER_IP} (not {STRANGER_CLAIM}); never {SPOOFED_XFF}, "
        f"{CLOUDFLARED_IP} or {ds.PROXY_IP}"
    )


# --- orchestration ------------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--keep", action="store_true", help="leave the stack running")
    parser.add_argument("--no-build", action="store_true", help="do not build the images")
    args = parser.parse_args()

    work = Path(tempfile.mkdtemp(prefix="openphotos-tunnel-"))
    env_file, values = ds.write_env(work)
    with env_file.open("a", encoding="utf-8") as env:
        env.write(f"OPENPHOTOS_CLOUDFLARE_TUNNEL_TOKEN={TOKEN}\n")
        env.write(f"OPENPHOTOS_STANDIN_SCRIPT={STANDIN_SCRIPT}\n")
        env.write(f"OPENPHOTOS_STANDIN_PORT={STANDIN_PORT}\n")
        env.write(f"OPENPHOTOS_STANDIN_CLIENT_IP={VISITOR_IP}\n")
    stack = TunnelStack(env_file)
    ok = False
    try:
        check_config(stack)
        if not args.no_build:
            log("building images")
            ds.run(stack.compose("build"), timeout=3600)
        ds.run(stack.compose("up", "-d"), timeout=900)
        ds.wait_healthy(stack)
        ds.check(stack.inspect("cloudflared")["State"]["Status"] == "running", "stand-in down")
        check_containers(stack)
        client = Client()
        check_web(client)
        email, password = flow(stack, client, values)
        check_stranger(email, password)
        check_addresses(client)
        ok = True
        log("ALL CHECKS PASSED")
        return 0
    except ds.SmokeFailure as exc:
        log(f"FAILED: {exc}")
        return 1
    finally:
        if not ok:
            ds.dump_logs(stack)
        if not args.keep:
            ds.run(stack.compose("down", "--volumes", "--remove-orphans"), check_rc=False)
            ds.run(ds.sudo(["rm", "-rf", str(work)]), check_rc=False)
            shutil.rmtree(work, ignore_errors=True)
        else:
            log(f"stack left running; env file {env_file}")


if __name__ == "__main__":
    sys.exit(main())

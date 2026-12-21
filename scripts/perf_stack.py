"""Shared helpers for the performance scripts: the production stack (compose.yml), reused from the
deploy smoke test, a first-run setup, container resource samplers and small statistics.

Nothing here runs by itself; scripts/perf_bench.py is the entry point. Linux with Docker, as in
scripts/deploy_smoke.py (which this imports: the same compose project, secrets, proxy and CA).
"""

from __future__ import annotations

import json
import secrets
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import deploy_smoke as ds  # noqa: E402  (the stack bring-up lives there)

ROOT = ds.ROOT


def log(message: str) -> None:
    print(f"[perf] {message}", flush=True)


# --- statistics ------------------------------------------------------------------------------


def percentile(values: list[float], q: float) -> float | None:
    """Linear-interpolated percentile (q in 0..100); None for an empty list."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * q / 100
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def summarize(values: list[float], digits: int = 3) -> dict[str, float | int | None]:
    if not values:
        return {"n": 0, "p50": None, "p95": None, "max": None, "mean": None}
    return {
        "n": len(values),
        "p50": round(percentile(values, 50) or 0, digits),
        "p95": round(percentile(values, 95) or 0, digits),
        "max": round(max(values), digits),
        "mean": round(statistics.fmean(values), digits),
    }


# --- container samplers ----------------------------------------------------------------------


@dataclass
class Sampler:
    """Streams perf_sampler.py from inside one compose service and keeps every sample."""

    stack: ds.Stack
    service: str
    interval: float = 0.1
    samples: list[dict] = field(default_factory=list)
    _proc: subprocess.Popen | None = None
    _thread: threading.Thread | None = None

    def start(self) -> Sampler:
        script = open(HERE / "perf_sampler.py", "rb")  # noqa: SIM115
        self._proc = subprocess.Popen(  # noqa: S603
            self.stack.compose("exec", "-T", self.service, "python", "-", str(self.interval)),
            stdin=script,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        script.close()
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 30
        while not self.samples and time.monotonic() < deadline:
            time.sleep(0.1)
        if not self.samples:
            raise ds.SmokeFailure(f"the {self.service} sampler produced nothing")
        return self

    def _read(self) -> None:
        assert self._proc and self._proc.stdout
        for raw in self._proc.stdout:
            try:
                self.samples.append(json.loads(raw))
            except ValueError:
                continue

    def stop(self) -> None:
        if self._proc:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        if self._thread:
            self._thread.join(timeout=5)

    def window(self, start: float, end: float) -> list[dict]:
        return [s for s in self.samples if start <= s["t"] <= end]

    def peaks(self, start: float, end: float) -> dict[str, float | None]:
        """Peak memory in MiB over [start, end]: the main process, decoder children, ffmpeg,
        and the whole container's cgroup."""
        out: dict[str, float] = {}
        for s in self.window(start, end):
            for _pid, kind, rss, hwm in s["procs"]:
                value = hwm if kind in ("decoder", "ffmpeg", "tool") else rss
                out[kind] = max(out.get(kind, 0), value / 1024)
            if s.get("cg") is not None:
                out["cgroup"] = max(out.get("cgroup", 0), s["cg"] / MIB)
        return {k: round(v, 1) for k, v in out.items()}

    def rx_bytes(self, iface_mac: str, at: float) -> int | None:
        """Bytes received on the interface with this MAC, at the first sample at or after ``at``."""
        for s in self.samples:
            if s["t"] >= at:
                for iface, mac in s["mac"].items():
                    if mac == iface_mac:
                        return s["rx"][iface]
        return None


MIB = 1024 * 1024


# --- the stack -------------------------------------------------------------------------------


@dataclass
class PerfStack:
    stack: ds.Stack
    client: ds.Client
    values: dict[str, str]
    work: Path
    env_file: Path

    def worker_bucket_mac(self) -> str:
        info = self.stack.inspect("worker")
        nets = info["NetworkSettings"]["Networks"]
        for name, net in nets.items():
            if name.endswith("_bucket"):
                return net["MacAddress"]
        raise ds.SmokeFailure(f"worker has no bucket network: {list(nets)}")

    def psql(self, sql: str) -> str:
        return ds.psql(self.stack, sql)

    def psql_copy(self, sql: str) -> list[list[str]]:
        out = self.psql(sql)
        return [line.split("|") for line in out.splitlines() if line]


def bring_up(*, build: bool = True, extra_env: dict[str, str] | None = None) -> PerfStack:
    """Starts the production stack with the SeaweedFS profile, as deploy_smoke.py does, and signs
    in a fresh owner whose keys are set up and bucket is connected."""
    work = Path(tempfile.mkdtemp(prefix="openphotos-perf-"))
    env_file, values = ds.write_env(work)
    if extra_env:
        with open(env_file, "a", encoding="utf-8") as f:
            f.writelines(f"{k}={v}\n" for k, v in extra_env.items())
    stack = ds.Stack(env_file)
    ds.run(stack.compose("config", "--quiet"))
    if build:
        log("building images")
        ds.run(stack.compose("build"), timeout=3600)
    ds.run(stack.compose("up", "-d"), timeout=900)
    ds.wait_healthy(stack)
    ds.create_bucket(stack)
    client = ds.Client(ds.fetch_ca(stack, work))
    setup_instance(client, values["OPENPHOTOS_SETUP_TOKEN"], values["S3_KEY"], values["S3_SECRET"])
    return PerfStack(stack, client, values, work, env_file)


def setup_instance(client: ds.Client, setup_token: str, s3_key: str, s3_secret: str) -> None:
    email, password = "owner@example.com", "perf-" + secrets.token_urlsafe(24)
    ds.expect(
        client.request(
            "POST",
            "/api/auth/setup",
            json_body={
                "setupToken": setup_token,
                "email": email,
                "name": "Perf Owner",
                "password": password,
            },
        ),
        (200, 201),
        "first-run setup",
    )
    client.cookie = None
    ds.expect(
        client.request(
            "POST", "/api/auth/sign-in/email", json_body={"email": email, "password": password}
        ),
        200,
        "sign-in",
    )
    client.password = password  # type: ignore[attr-defined]  # for the browser scenarios
    client.email = email  # type: ignore[attr-defined]
    ds.expect(client.request("GET", "/api/me"), 200, "/api/me")
    kit = ds.expect(
        client.request("POST", "/api/admin/keys/setup", json_body={}), 201, "key setup"
    ).json()
    groups = ds.kit_groups(kit["kit"])
    answer = [groups[n - 1] for n in kit["challenge"]["groups"]]
    ds.expect(
        client.request("POST", "/api/admin/keys/confirm", json_body={"groups": answer}),
        200,
        "kit confirm",
    )
    ds.expect(
        client.request(
            "PUT", "/api/admin/keys/acknowledgements", json_body={"diskEncryption": True}
        ),
        200,
        "disk encryption ack",
    )
    ds.expect(
        client.request(
            "PUT",
            "/api/admin/storage",
            json_body={
                "provider": "s3",
                "bucket": ds.BUCKET,
                "region": "us-east-1",
                "endpoint": "http://seaweedfs:8333",
                "pathStyle": True,
                "prefix": "",
                "credentials": {"accessKeyId": s3_key, "secretAccessKey": s3_secret},
            },
            timeout=180,
        ),
        200,
        "connect bucket",
    )
    log("owner signed in, keys set up, bucket connected")


def tear_down(perf: PerfStack, *, ok: bool, keep: bool) -> None:
    if not ok:
        ds.dump_logs(perf.stack)
    if keep:
        log(f"stack left running; env file {perf.env_file}")
        return
    ds.run(perf.stack.compose("down", "--volumes", "--remove-orphans"), check_rc=False)
    ds.run(ds.sudo(["rm", "-rf", str(perf.work)]), check_rc=False)


def stack_info(perf: PerfStack) -> dict:
    """What the numbers were measured on: runner size and the stack's limits."""
    import os
    import platform

    mem_kb = 0
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            mem_kb = int(f.readline().split()[1])
    except OSError:
        pass
    limits = {}
    for service in ("api", "worker", "db"):
        try:
            host = perf.stack.inspect(service)["HostConfig"]
            limits[service] = {
                "memory_mb": round(host.get("Memory", 0) / MIB),
                "cpus": round(host.get("NanoCpus", 0) / 1e9, 2),
            }
        except Exception:  # noqa: BLE001
            continue
    env = perf.stack.inspect("worker")["Config"]["Env"]
    worker_env = dict(e.split("=", 1) for e in env if e.startswith("OPENPHOTOS_"))
    return {
        "cpu_count": os.cpu_count(),
        "mem_gb": round(mem_kb / 1024 / 1024, 1),
        "platform": platform.platform(),
        "limits": limits,
        "worker_concurrency": worker_env.get("OPENPHOTOS_WORKER_MAX_CONCURRENCY"),
        "worker_scratch_size": perf.values.get("OPENPHOTOS_SCRATCH_SIZE", "2g (default)"),
    }

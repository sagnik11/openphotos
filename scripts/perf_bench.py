#!/usr/bin/env python3
"""Server performance benchmarks (OP-033): upload and thumbnail pipeline, library listing, thumbnail
serving. Brings up the production stack like scripts/deploy_smoke.py does, generates or reads a
synthetic library (scripts/synth_library.py) and writes one JSON result file.

Scenarios (``--scenarios``, comma separated, default ``pipeline,grid``):

pipeline   uploads the files of a profile through the real upload API (8 MiB parts, client-default
           concurrency: 3 files at once, 2 parts each) one class at a time, from the lightest to
           the heaviest. For every class: upload throughput, time from "upload complete" to
           "thumbnail ready" (the first file alone, the rest queued behind each other), how each
           file ended (ready, failed with its error code, unsupported), peak memory of the worker,
           of the decoder children and of the worker container, peak memory of the API, and bytes
           the worker read from the bucket for the one file uploaded alone (proves the ranged
           embedded-preview read for RAW).
grid       seeds ``--seed-count`` assets straight into Postgres (synth_library.py seed, run inside
           the api container), then measures GET /api/assets listing pages across cursors (skipped
           with a message while the endpoint does not exist, OP-030) and the media endpoint:
           thumbnail latency (p50/p95) and thumbnails per second at 8 connections.
sweep      upload-only throughput for several (files, parts per file) settings with 12 MP JPEGs.

    python3 scripts/perf_bench.py --profile smoke --out perf-results/server.json
    python3 scripts/perf_bench.py --scenarios pipeline --files-dir /tmp/synth --no-build --keep

Exit status 0 when the scenarios ran (even when a heavy file failed: that is a result, see the
JSON); non-zero when the stack or the harness itself broke.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import deploy_smoke as ds  # noqa: E402
import perf_stack as ps  # noqa: E402
from perf_stack import MIB, log, summarize  # noqa: E402

PART_BYTES = 8 * MIB
CLIENT_FILES, CLIENT_PARTS = 3, 2  # DEFAULT_OPTIONS in src/upload/engine.ts
# Lightest first, so a heavy failure cannot hide the light classes.
CLASS_ORDER = (
    "phone_jpeg",
    "phone_heic",
    "screenshot_png",
    "dslr_jpeg_24",
    "video",
    "raw_24mp",
    "jpeg_60mp",
    "raw_60mp",
    "raw_mf_100mp",
    "raw_mf_150mp",
    "tiff16_56mp",
    "pixelshift_250mp",
    "tiff16_100mp",
    "tiff16_333mp",
)


# --- uploads ---------------------------------------------------------------------------------


def _retrying(call, what: str, attempts: int = 6):  # noqa: ANN001, ANN202
    for attempt in range(attempts):
        response = call()
        if response.status in (429, 502, 503, 504) and attempt < attempts - 1:
            wait = response.header("Retry-After")
            time.sleep(min(float(wait) if wait and wait.isdigit() else 1 + attempt, 20))
            continue
        return response
    raise ds.SmokeFailure(f"{what}: gave up")


def upload_one(client: ds.Client, spec: dict, parts_per_file: int) -> dict:
    """Uploads one file through the resumable upload API. Returns its timings (epoch seconds)."""
    t0 = time.time()
    path = Path(spec["path"])
    created = ds.expect(
        _retrying(
            lambda: client.request(
                "POST",
                "/api/uploads",
                json_body={
                    "fileName": spec["name"],
                    "size": spec["bytes"],
                    "mime": spec["mime"],
                    "sha256": spec["sha256"],
                    "lastModified": int(time.time() * 1000),
                },
            ),
            "create",
        ),
        (200, 201),
        f"create upload {spec['name']}",
    ).json()
    record = {"name": spec["name"], "cls": spec["cls"], "bytes": spec["bytes"], "t_start": t0}
    if created.get("duplicate") or not created.get("upload"):
        record |= {"asset_id": created.get("assetId"), "duplicate": True, "t_parts": time.time()}
        record["t_complete"] = record["t_parts"]
        return record
    upload = created["upload"]
    part_size, part_count = upload["partSize"], upload["partCount"]
    record["parts"] = part_count

    def send(n: int) -> None:
        with open(path, "rb") as f:
            f.seek((n - 1) * part_size)
            chunk = f.read(part_size)
        response = _retrying(
            lambda: client.request(
                "PUT",
                f"/api/uploads/{upload['id']}/parts/{n}",
                body=chunk,
                headers={"Content-Type": "application/octet-stream"},
                timeout=600,
            ),
            f"part {n}",
        )
        ds.expect(response, 200, f"{spec['name']}: part {n}")

    with ThreadPoolExecutor(parts_per_file) as pool:
        list(pool.map(send, range(1, part_count + 1)))
    record["t_parts"] = time.time()
    done = ds.expect(
        client.request("POST", f"/api/uploads/{upload['id']}/complete", json_body={}, timeout=600),
        (200, 202),
        f"complete {spec['name']}",
    )
    result = done.json()
    deadline = time.monotonic() + 900
    while result.get("state") != "complete":
        ds.check(time.monotonic() < deadline, f"{spec['name']}: never completed: {result!r}")
        ds.check(result.get("state") in ("verifying", None), f"{spec['name']}: {result!r}")
        time.sleep(0.2)
        result = ds.expect(
            client.request("GET", f"/api/uploads/{upload['id']}"), 200, "upload status"
        ).json()
    record["t_complete"] = time.time()
    record["asset_id"] = result.get("assetId")
    return record


class ThumbWatcher:
    """Polls assets until the thumbnail stage has an outcome; records when."""

    def __init__(self, client: ds.Client, interval: float = 0.25) -> None:
        self.client, self.interval = client, interval
        self.pending: dict[str, dict] = {}
        self.done: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def watch(self, record: dict) -> None:
        if record.get("asset_id"):
            with self._lock:
                self.pending[record["asset_id"]] = record

    def _run(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                ids = list(self.pending)
            for asset_id in ids:
                response = self.client.request("GET", f"/api/assets/{asset_id}", timeout=60)
                if response.status != 200:
                    continue
                body = response.json()
                if body.get("previewStatus") is not None:
                    with self._lock:
                        record = self.pending.pop(asset_id, None)
                    if record is not None:
                        record["t_settled"] = time.time()
                        record["status"] = body["previewStatus"]
                        record["error"] = body.get("previewError")
                        record["source"] = body.get("previewSource")
                        record["pixels"] = (body.get("width") or 0) * (body.get("height") or 0)
                        self.done[asset_id] = record
            time.sleep(self.interval)

    def wait(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if not self.pending:
                    return True
            time.sleep(0.25)
        return False

    def close(self) -> None:
        self._stop.set()


# --- pipeline --------------------------------------------------------------------------------


def run_phase(
    perf: ps.PerfStack,
    cls: str,
    specs: list[dict],
    samplers: dict[str, ps.Sampler],
    *,
    settle_timeout: float,
    delete_after: bool,
    mac: str,
) -> dict:
    client = perf.client
    watcher = ThumbWatcher(client)
    records: list[dict] = []
    phase_start = time.time()
    upload_wall = 0.0

    def finish(record: dict, spec: dict) -> None:
        records.append(record)
        watcher.watch(record)
        if delete_after:
            Path(spec["path"]).unlink(missing_ok=True)

    # The first file alone: its time to thumbnail has no queue in front of it, and the bytes the
    # worker reads from the bucket while it runs belong to that file.
    probe_spec, rest = specs[0], specs[1:]
    probe = upload_one(client, probe_spec, CLIENT_PARTS)
    finish(probe, probe_spec)
    upload_wall += probe["t_parts"] - probe["t_start"]
    probe_ok = watcher.wait(settle_timeout)
    t_idle = time.time()
    worker_rx = None
    if probe_ok and "t_settled" in probe:
        a = samplers["worker"].rx_bytes(mac, probe["t_complete"] + 0.3)
        b = samplers["worker"].rx_bytes(mac, probe["t_settled"] + 0.3)
        if a is not None and b is not None:
            worker_rx = b - a
    batch_start = time.time()
    if rest:
        with ThreadPoolExecutor(CLIENT_FILES) as pool:
            futures = [
                pool.submit(
                    lambda s=s: (upload_one(client, s, CLIENT_PARTS), s)  # noqa: B023
                )
                for s in rest
            ]
            for future in futures:
                record, spec = future.result()
                finish(record, spec)
        batch_wall = max(r["t_parts"] for r in records[1:]) - batch_start
        upload_wall += batch_wall
    settled = watcher.wait(settle_timeout)
    phase_end = time.time()
    watcher.close()

    def thumb_times(items: list[dict]) -> list[float]:
        return [
            r["t_settled"] - r["t_complete"]
            for r in items
            if "t_settled" in r and r.get("status") == "ready"
        ]

    batch_records = records[1:]
    outcomes: dict[str, int] = {}
    for r in records:
        key = r.get("status", "unsettled") + (f":{r['error']}" if r.get("error") else "")
        outcomes[key] = outcomes.get(key, 0) + 1
    total_bytes = sum(r["bytes"] for r in records)
    batch_bytes = sum(r["bytes"] for r in batch_records)
    sources = sorted({r["source"] for r in records if r.get("source")})
    result = {
        "files": len(records),
        "mean_mb": round(total_bytes / len(records) / 1e6, 1),
        "total_mb": round(total_bytes / 1e6, 1),
        "megapixels": round(max((r.get("pixels", 0) for r in records), default=0) / 1e6, 1),
        "upload_s": round(upload_wall, 2),
        "upload_mb_s": round(total_bytes / 1e6 / upload_wall, 1) if upload_wall > 0 else None,
        "batch_upload_mb_s": (
            round(batch_bytes / 1e6 / (upload_wall - (probe["t_parts"] - probe["t_start"])), 1)
            if rest and upload_wall > (probe["t_parts"] - probe["t_start"])
            else None
        ),
        "verify_s": summarize([r["t_complete"] - r["t_parts"] for r in records]),
        "thumb_isolated_s": (
            round(probe["t_settled"] - probe["t_complete"], 3) if "t_settled" in probe else None
        ),
        "thumb_queued_s": summarize(thumb_times(batch_records)),
        "outcomes": outcomes,
        "preview_sources": sources,
        "settled": settled,
        "bucket_read_mb_isolated": round(worker_rx / 1e6, 2) if worker_rx is not None else None,
        "bucket_read_ratio_isolated": (
            round(worker_rx / probe["bytes"], 4) if worker_rx is not None else None
        ),
        "memory_mb": {
            "worker": samplers["worker"].peaks(phase_start, phase_end),
            "api": samplers["api"].peaks(phase_start, phase_end),
        },
        "elapsed_s": round(phase_end - phase_start, 1),
    }
    _ = t_idle
    return result


def pipeline(perf: ps.PerfStack, files_dir: Path, args: argparse.Namespace) -> dict:
    manifest = json.loads((files_dir / "manifest.json").read_text(encoding="utf-8"))
    by_class: dict[str, list[dict]] = {}
    for spec in manifest["files"]:
        by_class.setdefault(spec["cls"], []).append(spec)
    mac = perf.worker_bucket_mac()
    samplers = {
        "worker": ps.Sampler(perf.stack, "worker").start(),
        "api": ps.Sampler(perf.stack, "api").start(),
    }
    out: dict = {"classes": {}}
    idle = {k: s.peaks(time.time() - 1, time.time()) for k, s in samplers.items()}
    out["idle_memory_mb"] = idle
    started = time.time()
    total_bytes = upload_wall = 0.0
    try:
        for cls in [c for c in CLASS_ORDER if c in by_class]:
            specs = by_class[cls]
            log(f"phase {cls}: {len(specs)} files, {sum(s['bytes'] for s in specs) / 1e6:.0f} MB")
            try:
                phase = run_phase(
                    perf,
                    cls,
                    specs,
                    samplers,
                    settle_timeout=args.settle_timeout,
                    delete_after=not args.keep_files,
                    mac=mac,
                )
            except ds.SmokeFailure as exc:
                log(f"phase {cls} failed: {exc}")
                phase = {"error": str(exc)[:500], "files": len(specs)}
            out["classes"][cls] = phase
            if "upload_s" in phase:
                total_bytes += phase["total_mb"] * 1e6
                upload_wall += phase["upload_s"]
            log(f"  {cls}: {json.dumps({k: v for k, v in phase.items() if k != 'memory_mb'})}")
            log(f"  {cls} memory: {json.dumps(phase.get('memory_mb'))}")
        out["overall"] = {
            "upload_mb_s": round(total_bytes / 1e6 / upload_wall, 1) if upload_wall else None,
            "total_mb": round(total_bytes / 1e6, 1),
            "elapsed_s": round(time.time() - started, 1),
        }
        out["worker_peak_cgroup_mb"] = samplers["worker"].peaks(started, time.time()).get("cgroup")
        stats = ds.expect(
            perf.client.request("GET", "/api/admin/jobs/stats"), 200, "job stats"
        ).json()
        out["dead_jobs"] = [
            {
                "stage": j["stage"],
                "attempts": j.get("attempts"),
                "error": (j.get("error") or "")[:200],
            }
            for j in stats.get("deadJobs", [])
        ]
        out["dead_total"] = stats.get("deadTotal", 0)
    finally:
        for sampler in samplers.values():
            sampler.stop()
    return out


# --- upload settings sweep -------------------------------------------------------------------


def sweep(perf: ps.PerfStack, sets: list[list[dict]], settings: list[tuple[int, int]]) -> dict:
    out = {}
    for specs, (files, parts) in zip(sets, settings, strict=False):
        t0 = time.time()
        with ThreadPoolExecutor(files) as pool:
            records = list(pool.map(lambda s, p=parts: upload_one(perf.client, s, p), specs))
        t1 = max(r["t_parts"] for r in records)
        total = sum(r["bytes"] for r in records)
        out[f"files{files}_parts{parts}"] = {
            "files": len(records),
            "mb": round(total / 1e6, 1),
            "upload_s": round(t1 - t0, 2),
            "upload_mb_s": round(total / 1e6 / (t1 - t0), 1),
            "files_per_s": round(len(records) / (t1 - t0), 2),
        }
        log(f"sweep files={files} parts={parts}: {out[f'files{files}_parts{parts}']}")
        time.sleep(5)
    return out


# --- grid: listing and media -----------------------------------------------------------------


def pages_of(body: object) -> tuple[list, str | None] | None:
    """(items, next cursor) from a listing response of a few plausible shapes, else None."""
    if isinstance(body, list):
        return body, None
    if isinstance(body, dict):
        items = next(
            (
                body[k]
                for k in ("items", "assets", "results", "data")
                if isinstance(body.get(k), list)
            ),
            None,
        )
        if items is None:
            return None
        cursor = next(
            (body[k] for k in ("nextCursor", "next_cursor", "cursor", "next") if body.get(k)), None
        )
        return items, cursor if isinstance(cursor, str) else None
    return None


def listing(perf: ps.PerfStack, args: argparse.Namespace) -> dict:
    client = perf.client
    probe = client.request("GET", "/api/assets?limit=100")
    if probe.status in (404, 405, 307, 308):
        return {
            "skipped": f"GET /api/assets answers HTTP {probe.status}: "
            "the listing endpoint does not exist yet (OP-030)"
        }
    if probe.status != 200:
        return {"skipped": f"GET /api/assets answers HTTP {probe.status}: {probe.body[:200]!r}"}
    first = pages_of(probe.json())
    if first is None:
        return {
            "skipped": f"GET /api/assets answers 200 with an unrecognised shape: {probe.body[:200]!r}"
        }
    items, cursor = first
    latencies: list[float] = []
    cursors: list[str | None] = [None]
    sizes: list[int] = [len(probe.body)]
    pages = 0
    t0 = time.time()
    next_cursor = None
    while pages < args.max_pages:
        path = "/api/assets?limit=100" + (f"&cursor={next_cursor}" if next_cursor else "")
        t = time.perf_counter()
        response = client.request("GET", path)
        latencies.append((time.perf_counter() - t) * 1000)
        if response.status != 200:
            return {"skipped": f"page {pages}: HTTP {response.status} {response.body[:200]!r}"}
        sizes.append(len(response.body))
        page = pages_of(response.json())
        pages += 1
        if page is None or not page[1]:
            break
        next_cursor = page[1]
        cursors.append(next_cursor)
    walk_s = time.time() - t0
    shallow = latencies[: max(1, len(latencies) // 10)]
    deep = latencies[len(latencies) // 2 :]
    # Random cursors at 8 connections.
    import random

    rng = random.Random(1)
    picks = [rng.choice(cursors) for _ in range(400)]
    concurrent: list[float] = []

    def fetch(cursor: str | None) -> None:
        path = "/api/assets?limit=100" + (f"&cursor={cursor}" if cursor else "")
        t = time.perf_counter()
        client.request("GET", path)
        concurrent.append((time.perf_counter() - t) * 1000)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(fetch, picks))
    return {
        "pages": pages,
        "items_first_page": len(items),
        "walk_s": round(walk_s, 1),
        "page_ms": summarize(latencies, 1),
        "page_ms_shallow": summarize(shallow, 1),
        "page_ms_deep": summarize(deep, 1),
        "page_ms_8_connections": summarize(concurrent, 1),
        "page_bytes_mean": round(sum(sizes) / len(sizes)),
    }


def media(perf: ps.PerfStack, args: argparse.Namespace) -> dict:
    """Thumbnail serving from the server: sequential latency, then throughput at 8 connections."""
    rows = perf.psql_copy(
        "SELECT a.id FROM assets a JOIN stored_objects o ON o.asset_id = a.id AND o.role = 'thumb256'"
        f" WHERE a.file_name LIKE 'SYN\\_%' ORDER BY a.taken_at_local DESC LIMIT {args.thumb_requests}"
    )
    ids = [r[0] for r in rows]
    if not ids:
        return {"skipped": "no seeded assets with thumbnails (seed with --derivatives)"}
    client = perf.client

    def get(asset_id: str) -> float:
        t = time.perf_counter()
        response = client.request(
            "GET",
            f"/api/assets/{asset_id}/thumb",
            headers={"Accept": "image/webp,*/*"},
        )
        elapsed = (time.perf_counter() - t) * 1000
        ds.check(response.status == 200, f"thumb {asset_id}: HTTP {response.status}")
        return elapsed

    get(ids[0])  # warm the key cache
    sequential = [get(i) for i in ids]
    t0 = time.perf_counter()
    with ThreadPoolExecutor(8) as pool:
        parallel = list(pool.map(get, ids * 2))
    wall = time.perf_counter() - t0
    # The same ids again: served from the server's cache and the bucket's page cache.
    return {
        "thumbs": len(ids),
        "sequential_ms": summarize(sequential, 1),
        "parallel8_ms": summarize(parallel, 1),
        "parallel8_per_s": round(len(parallel) / wall, 1),
    }


def seed(perf: ps.PerfStack, args: argparse.Namespace) -> float:
    """Runs scripts/synth_library.py seed inside the api container (it has the package, the keys
    and the database), reading the script from stdin."""
    t0 = time.time()
    script = (HERE / "synth_library.py").read_bytes()
    proc = ds.run(
        perf.stack.compose(
            "exec",
            "-T",
            "api",
            "python",
            "-",
            "seed",
            "--count",
            str(args.seed_count),
            "--derivatives",
            str(args.derivatives),
            "--replace",
        ),  # fmt: skip
        input_bytes=script,
        timeout=3600,
    )
    sys.stdout.write(proc.stdout.decode(errors="replace"))
    return time.time() - t0


def grid(perf: ps.PerfStack, args: argparse.Namespace) -> dict:
    seconds = seed(perf, args)
    count = perf.psql("SELECT count(*) FROM assets")
    log(f"seeded: {count} assets in the library in {seconds:.0f}s")
    out: dict = {"assets": int(count), "seed_s": round(seconds, 1)}
    out["listing"] = listing(perf, args)
    log(f"listing: {json.dumps(out['listing'])}")
    out["media"] = media(perf, args)
    log(f"media: {json.dumps(out['media'])}")
    return out


# --- main ------------------------------------------------------------------------------------


def git_commit() -> str:
    try:
        return subprocess.run(  # noqa: S603
            ["git", "rev-parse", "--short=12", "HEAD"],  # noqa: S607
            cwd=ps.ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return os.environ.get("GITHUB_SHA", "unknown")[:12]


def generate(profile: str, out: Path, seed_value: int) -> Path:
    log(f"generating the {profile} profile in {out}")
    ds.run(
        [sys.executable, str(HERE / "synth_library.py"), "files", str(out), "--profile", profile,
         "--seed", str(seed_value)],
        timeout=3600,
    )  # fmt: skip
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--profile", default="smoke", help="synth_library.py profile")
    parser.add_argument("--files-dir", type=Path, help="use files made by synth_library.py files")
    parser.add_argument("--scenarios", default="pipeline,grid")
    parser.add_argument("--out", type=Path, default=Path("perf-results/server.json"))
    parser.add_argument("--no-build", action="store_true")
    parser.add_argument("--keep", action="store_true", help="leave the stack running")
    parser.add_argument("--keep-files", action="store_true", help="do not delete files once sent")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--seed-count", type=int, default=100_000)
    parser.add_argument("--derivatives", type=int, default=2000)
    parser.add_argument("--max-pages", type=int, default=1500)
    parser.add_argument("--thumb-requests", type=int, default=300)
    parser.add_argument("--settle-timeout", type=float, default=1200)
    parser.add_argument("--scratch-size", help="OPENPHOTOS_SCRATCH_SIZE, e.g. 4g")
    parser.add_argument("--worker-memory", help="OPENPHOTOS_WORKER_MEMORY, e.g. 8g")
    parser.add_argument("--worker-concurrency", help="OPENPHOTOS_WORKER_MAX_CONCURRENCY")
    args = parser.parse_args()
    scenarios = {s.strip() for s in args.scenarios.split(",") if s.strip()}

    work = Path(tempfile.mkdtemp(prefix="openphotos-perf-files-"))
    files_dir = args.files_dir
    if files_dir is None and ("pipeline" in scenarios or "sweep" in scenarios):
        files_dir = generate(args.profile, work / "files", args.seed)
    extra = {}
    if args.scratch_size:
        extra["OPENPHOTOS_SCRATCH_SIZE"] = args.scratch_size
    if args.worker_memory:
        extra["OPENPHOTOS_WORKER_MEMORY"] = args.worker_memory
    if args.worker_concurrency:
        extra["OPENPHOTOS_WORKER_MAX_CONCURRENCY"] = args.worker_concurrency

    result: dict = {
        "schema": 1,
        "profile": args.profile,
        "commit": git_commit(),
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "notes": [],
    }
    perf = None
    ok = False
    try:
        perf = ps.bring_up(build=not args.no_build, extra_env=extra)
        result["stack"] = ps.stack_info(perf)
        if "pipeline" in scenarios:
            assert files_dir is not None
            result["pipeline"] = pipeline(perf, files_dir, args)
        if "sweep" in scenarios:
            settings = [(1, 1), (3, 2), (6, 2), (6, 4)]
            sets = []
            for i in range(len(settings)):
                folder = work / f"sweep{i}"
                ds.run(
                    [sys.executable, str(HERE / "synth_library.py"), "files", str(folder),
                     "--mix", "phone_jpeg=24", "--seed", str(500 + i), "--pair-rate", "0"],
                    timeout=900,
                )  # fmt: skip
                sets.append(json.loads((folder / "manifest.json").read_text())["files"])
            result["sweep"] = sweep(perf, sets, settings)
        if "grid" in scenarios:
            result["grid"] = grid(perf, args)
        ok = True
        return 0
    except ds.SmokeFailure as exc:
        log(f"FAILED: {exc}")
        result["error"] = str(exc)[:2000]
        return 1
    finally:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=1), encoding="utf-8")
        log(f"results in {args.out}")
        if perf is not None:
            ps.tear_down(perf, ok=ok, keep=args.keep)
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

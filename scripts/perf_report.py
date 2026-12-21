#!/usr/bin/env python3
"""Turns the performance result files into a Markdown report and compares them with the committed
baseline (perf/baseline.json). Standard library only.

    python3 scripts/perf_report.py --server perf-results/server.json --client perf-results/client.json \
        --profile ci --summary "$GITHUB_STEP_SUMMARY" --out perf-results/report.md

Exit status 1 when a metric is more than ``--max-regression`` (default 0.5: 50 %) worse than the
baseline and also worse by more than the metric's noise floor (so a 0.2 s step on a 0.3 s metric
does not fail the build). A metric that is not in the baseline is reported as new, never failed.
``--update-baseline`` writes the measured values as the new baseline instead of comparing (the
workflow's ``update_baseline`` input does this and uploads the file).

Runner variance: GitHub-hosted runners are shared VMs, so timings move 20 to 40 % between runs.
The threshold is deliberately loose; memory and byte counts are much steadier than times.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

# name -> (value, better, unit). better: "lower" or "higher".
Metric = tuple[float, str, str]
# Smallest change that counts, per unit: below it a "regression" is noise.
NOISE = {"kb": 100.0, "s": 0.5, "ms": 25.0, "mb": 64.0, "mb/s": 5.0, "count": 1.0, "ratio": 0.02, "/s": 5.0}


def load(path: str | None) -> dict | None:
    if not path or not Path(path).exists():
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))


def server_metrics(data: dict) -> dict[str, Metric]:
    out: dict[str, Metric] = {}

    def put(name: str, value: object, better: str, unit: str) -> None:
        if isinstance(value, int | float) and not isinstance(value, bool):
            out[name] = (float(value), better, unit)

    pipeline = data.get("pipeline") or {}
    for cls, c in (pipeline.get("classes") or {}).items():
        if "error" in c:
            put(f"pipeline.{cls}.harness_error", 1, "lower", "count")
            continue
        base = f"pipeline.{cls}"
        put(f"{base}.upload_mb_s", c.get("upload_mb_s"), "higher", "mb/s")
        put(f"{base}.thumb_isolated_s", c.get("thumb_isolated_s"), "lower", "s")
        put(f"{base}.thumb_queued_p95_s", (c.get("thumb_queued_s") or {}).get("p95"), "lower", "s")
        memory = c.get("memory_mb") or {}
        put(f"{base}.worker_rss_mb", (memory.get("worker") or {}).get("main"), "lower", "mb")
        put(f"{base}.decoder_rss_mb", (memory.get("worker") or {}).get("decoder"), "lower", "mb")
        put(f"{base}.worker_cgroup_mb", (memory.get("worker") or {}).get("cgroup"), "lower", "mb")
        put(f"{base}.api_rss_mb", (memory.get("api") or {}).get("main"), "lower", "mb")
        put(f"{base}.bucket_read_ratio", c.get("bucket_read_ratio_isolated"), "lower", "ratio")
        not_ready = sum(n for k, n in (c.get("outcomes") or {}).items() if k != "ready")
        put(f"{base}.not_ready", not_ready, "lower", "count")
    put("pipeline.overall.upload_mb_s", (pipeline.get("overall") or {}).get("upload_mb_s"), "higher", "mb/s")
    put("pipeline.dead_jobs", pipeline.get("dead_total"), "lower", "count")
    grid = data.get("grid") or {}
    listing = grid.get("listing") or {}
    if "skipped" not in listing and listing:
        put("grid.listing.page_p50_ms", (listing.get("page_ms") or {}).get("p50"), "lower", "ms")
        put("grid.listing.page_p95_ms", (listing.get("page_ms") or {}).get("p95"), "lower", "ms")
        put("grid.listing.deep_p95_ms", (listing.get("page_ms_deep") or {}).get("p95"), "lower", "ms")
        put(
            "grid.listing.page_p95_ms_8conn",
            (listing.get("page_ms_8_connections") or {}).get("p95"),
            "lower",
            "ms",
        )
    media = grid.get("media") or {}
    if "skipped" not in media and media:
        put("grid.media.thumb_p50_ms", (media.get("sequential_ms") or {}).get("p50"), "lower", "ms")
        put("grid.media.thumb_p95_ms", (media.get("sequential_ms") or {}).get("p95"), "lower", "ms")
        put("grid.media.thumbs_per_s_8conn", media.get("parallel8_per_s"), "higher", "/s")
    for name, s in (data.get("sweep") or {}).items():
        put(f"sweep.{name}.upload_mb_s", s.get("upload_mb_s"), "higher", "mb/s")
    return out


def client_metrics(data: dict) -> dict[str, Metric]:
    out: dict[str, Metric] = {}

    def put(name: str, value: object, better: str, unit: str) -> None:
        if isinstance(value, int | float) and not isinstance(value, bool):
            out[name] = (float(value), better, unit)

    scroll = data.get("scroll") or {}
    if scroll and "skipped" not in scroll:
        put("client.scroll.first_screen_thumb_kb", scroll.get("first_screen_thumb_bytes", 0) / 1000, "lower", "kb")
        put("client.scroll.requests_fast_scroll", scroll.get("requests_during_scroll"), "lower", "count")
        put("client.scroll.long_task_ms", scroll.get("long_task_total_ms"), "lower", "ms")
        put("client.scroll.frame_p95_ms", scroll.get("frame_ms_p95"), "lower", "ms")
        put("client.scroll.heap_mb", scroll.get("heap_mb_end"), "lower", "mb")
        put("client.scroll.dom_nodes", scroll.get("dom_nodes"), "lower", "count")
    for name, h in (data.get("hash") or {}).items():
        if isinstance(h, dict):
            put(f"client.hash.{name}.mb_s", h.get("mb_s"), "higher", "mb/s")
    return out


def compare(
    current: dict[str, Metric], baseline: dict[str, float], max_regression: float
) -> tuple[list[tuple], bool]:
    """Rows (name, current, baseline, change, verdict, unit) and whether anything regressed."""
    rows, failed = [], False
    for name in sorted(current):
        value, better, unit = current[name]
        base = baseline.get(name)
        if base is None:
            rows.append((name, value, None, None, "new", unit))
            continue
        # "worse" as a ratio above 1: for lower-is-better value/base, for higher-is-better base/value.
        if better == "lower":
            worse = (value / base) if base > 0 else (float("inf") if value > 0 else 1.0)
            delta = value - base
        else:
            worse = (base / value) if value > 0 else float("inf")
            delta = base - value
        verdict = "ok"
        if worse > 1 + max_regression and delta > NOISE.get(unit, 0):
            verdict, failed = "REGRESSION", True
        elif worse < 1 / (1 + max_regression) and -delta > NOISE.get(unit, 0):
            verdict = "better"
        rows.append((name, value, base, (worse - 1) * 100 if worse != float("inf") else None, verdict, unit))
    return rows, failed


def fmt(value: float | None, unit: str = "") -> str:
    if value is None:
        return "-"
    text = f"{value:,.0f}" if abs(value) >= 100 else f"{value:.3g}" if abs(value) < 1 else f"{value:.1f}"
    return text


def table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines)


def render(server: dict | None, client: dict | None, rows: list[tuple], profile: str) -> str:
    md = [f"## Performance results ({profile})", ""]
    if server:
        stack = server.get("stack") or {}
        md.append(
            f"Commit `{server.get('commit')}`, {stack.get('cpu_count')} CPUs, {stack.get('mem_gb')} GB RAM; "
            f"worker limit {((stack.get('limits') or {}).get('worker') or {}).get('memory_mb')} MB, "
            f"scratch {stack.get('worker_scratch_size')}, "
            f"worker concurrency {stack.get('worker_concurrency')}. "
            "Times on shared runners vary by 20 to 40 % between runs."
        )
        if server.get("error"):
            md += ["", f"**The run failed:** `{server['error'][:300]}`"]
        classes = (server.get("pipeline") or {}).get("classes") or {}
        if classes:
            md += ["", "### Upload and thumbnail pipeline", ""]
            body = []
            for cls, c in classes.items():
                if "error" in c:
                    body.append([cls, str(c.get("files")), "harness error: " + c["error"][:80], "", "", "", "", "", "", ""])
                    continue
                mem = c.get("memory_mb") or {}
                queued = c.get("thumb_queued_s") or {}
                outcomes = ", ".join(f"{n}x {k}" for k, n in (c.get("outcomes") or {}).items())
                body.append(
                    [
                        cls,
                        f"{c['files']}",
                        f"{fmt(c.get('mean_mb'))}",
                        f"{fmt(c.get('upload_mb_s'))}",
                        f"{fmt(c.get('thumb_isolated_s'))}",
                        f"{fmt(queued.get('p50'))} / {fmt(queued.get('p95'))}",
                        outcomes,
                        f"{fmt((mem.get('worker') or {}).get('main'))} / {fmt((mem.get('worker') or {}).get('decoder'))} / {fmt((mem.get('worker') or {}).get('cgroup'))}",
                        f"{fmt(c.get('bucket_read_mb_isolated'))} ({fmt((c.get('bucket_read_ratio_isolated') or 0) * 100)} %)",
                        f"{fmt((mem.get('api') or {}).get('main'))}",
                    ]
                )
            md.append(
                table(
                    [
                        "class", "files", "MB each", "upload MB/s", "thumb alone (s)",
                        "thumb queued p50 / p95 (s)", "outcome", "worker / decoder / container peak (MB)",
                        "bucket read, file alone (MB)", "API peak (MB)",
                    ],
                    body,
                )  # fmt: skip
            )
            overall = (server.get("pipeline") or {}).get("overall") or {}
            md += [
                "",
                f"Overall: {fmt(overall.get('total_mb'))} MB at {fmt(overall.get('upload_mb_s'))} MB/s; "
                f"dead jobs: {(server.get('pipeline') or {}).get('dead_total')}.",
            ]
            for job in (server.get("pipeline") or {}).get("dead_jobs", [])[:8]:
                md.append(f"- dead `{job['stage']}`: {job['error']}")
        if server.get("sweep"):
            md += ["", "### Upload concurrency (12 MP JPEGs, upload only)", ""]
            md.append(
                table(
                    ["setting", "files", "MB", "seconds", "MB/s", "files/s"],
                    [
                        [k, str(v["files"]), fmt(v["mb"]), fmt(v["upload_s"]), fmt(v["upload_mb_s"]), fmt(v["files_per_s"])]
                        for k, v in server["sweep"].items()
                    ],
                )
            )
        grid = server.get("grid") or {}
        if grid:
            md += ["", f"### Library of {grid.get('assets')} assets", ""]
            listing = grid.get("listing") or {}
            if "skipped" in listing:
                md.append(f"Listing: skipped. {listing['skipped']}")
            elif listing:
                md.append(
                    table(
                        ["listing", "p50 ms", "p95 ms", "max ms"],
                        [
                            [name, fmt(s.get("p50")), fmt(s.get("p95")), fmt(s.get("max"))]
                            for name, s in (
                                ("all pages", listing.get("page_ms") or {}),
                                ("first 10 %", listing.get("page_ms_shallow") or {}),
                                ("deepest half", listing.get("page_ms_deep") or {}),
                                ("8 connections, random cursors", listing.get("page_ms_8_connections") or {}),
                            )
                        ],
                    )
                )
            media = grid.get("media") or {}
            if "skipped" in media:
                md += ["", f"Media: skipped. {media['skipped']}"]
            elif media:
                md += [
                    "",
                    f"Thumbnails from the server ({media['thumbs']} requests): "
                    f"p50 {fmt(media['sequential_ms']['p50'])} ms, p95 {fmt(media['sequential_ms']['p95'])} ms "
                    f"one at a time; {fmt(media['parallel8_per_s'])} per second at 8 connections "
                    f"(p95 {fmt(media['parallel8_ms']['p95'])} ms).",
                ]
    if client:
        md += ["", "### Browser (Chromium)", ""]
        scroll = client.get("scroll") or {}
        if "skipped" in scroll:
            md.append(f"Scroll test: skipped. {scroll['skipped']}")
        elif scroll:
            md.append(
                table(
                    ["metric", "value"],
                    [
                        ["grid", str(scroll.get("grid_mode"))],
                        ["photos in the library", fmt(scroll.get("photos"))],
                        ["thumbnails requested at first paint", fmt(scroll.get("first_paint_thumbs"))],
                        ["first screen thumbnail bytes (kB)", fmt(scroll.get("first_screen_thumb_bytes", 0) / 1000)],
                        ["image requests during the fast scroll", fmt(scroll.get("requests_during_scroll"))],
                        ["thumbnail bytes during the fast scroll (MB)", fmt(scroll.get("scroll_thumb_bytes", 0) / 1e6)],
                        ["long tasks (count / total ms / max ms)", f"{scroll.get('long_tasks')} / {fmt(scroll.get('long_task_total_ms'))} / {fmt(scroll.get('long_task_max_ms'))}"],
                        ["frame time p50 / p95 / frames over 50 ms", f"{fmt(scroll.get('frame_ms_p50'))} / {fmt(scroll.get('frame_ms_p95'))} / {scroll.get('frames_over_50ms')} of {scroll.get('frames')}"],
                        ["JS heap at start / end (MB)", f"{fmt(scroll.get('heap_mb_start'))} / {fmt(scroll.get('heap_mb_end'))}"],
                        ["DOM nodes at the end", fmt(scroll.get("dom_nodes"))],
                        ["images in the DOM at the end", fmt(scroll.get("images_in_dom"))],
                    ],
                )
            )
        hashing = client.get("hash") or {}
        if hashing:
            md += [
                "",
                table(
                    ["hashing in the browser", "size", "MB/s", "seconds"],
                    [
                        [name, f"{h.get('mb')} MB", fmt(h.get("mb_s")), fmt(h.get("seconds"))]
                        for name, h in hashing.items()
                        if isinstance(h, dict)
                    ],
                ),
            ]
    md += ["", "### Against the baseline", ""]
    if rows:
        shown = [r for r in rows if r[4] != "ok"] or rows[:0]
        md.append(f"{len(rows)} metrics compared; {len(shown)} outside the noise band.")
        if shown:
            md.append("")
            md.append(
                table(
                    ["metric", "now", "baseline", "worse by %", "verdict"],
                    [
                        [n, fmt(v), fmt(b), "-" if c is None else f"{c:+.0f}", verdict]
                        for n, v, b, c, verdict, _ in shown
                    ],
                )
            )
    else:
        md.append("No baseline for this profile yet: the numbers above are the first measurement.")
    return "\n".join(md) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--server")
    parser.add_argument("--client")
    parser.add_argument("--profile", default="ci")
    parser.add_argument("--baseline", default="perf/baseline.json")
    parser.add_argument("--max-regression", type=float, default=0.5)
    parser.add_argument("--out")
    parser.add_argument("--summary", help="append the Markdown here (GITHUB_STEP_SUMMARY)")
    parser.add_argument("--update-baseline", action="store_true")
    parser.add_argument("--fail-on-regression", action=argparse.BooleanOptionalAction, default=True)
    args = parser.parse_args()

    server, client = load(args.server), load(args.client)
    if server is None and client is None:
        print("no result files", file=sys.stderr)
        return 2
    baseline_doc = load(args.baseline) or {"schema": 1, "runs": {}}
    runs = baseline_doc.setdefault("runs", {})
    client_key = "client-smoke" if args.profile == "smoke" else "client"
    groups = []
    if server:
        groups.append((args.profile, server_metrics(server), server))
    if client:
        groups.append((client_key, client_metrics(client), client))

    rows: list[tuple] = []
    failed = False
    for key, current, source in groups:
        if args.update_baseline:
            merged = dict((runs.get(key) or {}).get("metrics") or {})
            merged.update({k: round(v[0], 4) for k, v in current.items()})
            runs[key] = {
                "commit": source.get("commit"),
                "date": time.strftime("%Y-%m-%d"),
                "runner": (source.get("stack") or {}).get("platform"),
                "metrics": merged,
            }
            print(f"baseline for {key} updated ({len(current)} metrics)")
        else:
            base = (runs.get(key) or {}).get("metrics") or {}
            group_rows, group_failed = compare(current, base, args.max_regression)
            rows += group_rows
            failed = failed or group_failed
    if args.update_baseline:
        Path(args.baseline).write_text(
            json.dumps(baseline_doc, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )

    report = render(server, client, rows, args.profile)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(report, encoding="utf-8")
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as f:
            f.write(report)
    print(report)
    if failed and args.fail_on_regression:
        print("FAILED: a metric regressed by more than the allowed margin", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

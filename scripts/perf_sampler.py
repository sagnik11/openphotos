#!/usr/bin/env python3
"""Resource sampler that runs INSIDE a container (standard library only; Linux /proc and cgroup v2).

scripts/perf_stack.py pipes it into ``docker compose exec -T <service> python - <interval>``. Every
``interval`` seconds (default 0.1) it prints one JSON line:

    {"t": epoch seconds, "cg": memory.current bytes, "cgpeak": memory.peak bytes or null,
     "procs": [[pid, kind, rss_kb, hwm_kb], ...],
     "rx": {iface: received bytes}, "mac": {iface: mac}}

``kind`` is ``decoder`` (the sandboxed image child), ``ffmpeg`` (ffmpeg/ffprobe children), ``tool``
or ``main`` (every other process of the container except this one, tini and shells). ``rss_kb`` is
the resident set now, ``hwm_kb`` its peak since that process started (VmHWM): for a short-lived
decoder child the last sample before it exits holds its peak. The sampler stops when its pipe closes.
"""

import json
import os
import sys
import time

INTERVAL = float(sys.argv[1]) if len(sys.argv) > 1 else 0.1
ME = os.getpid()


def read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def kind_of(cmd: str) -> str | None:
    if not cmd:
        return None
    if "_decode_child" in cmd:
        return "decoder"
    if "ffmpeg" in cmd or "ffprobe" in cmd or "_tool_child" in cmd:
        return "ffmpeg" if "ff" in cmd else "tool"
    first = cmd.split("\0", 1)[0].rsplit("/", 1)[-1]
    if first in ("tini", "sh", "bash", "dash", "cat", "sleep"):
        return None
    return "main"


def processes() -> list[list]:
    out = []
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) == ME:
            continue
        cmd = read(f"/proc/{name}/cmdline")
        kind = kind_of(cmd)
        if kind is None:
            continue
        rss = hwm = 0
        for line in read(f"/proc/{name}/status").splitlines():
            if line.startswith("VmRSS:"):
                rss = int(line.split()[1])
            elif line.startswith("VmHWM:"):
                hwm = int(line.split()[1])
        if hwm:
            out.append([int(name), kind, rss, hwm])
    return out


def network() -> tuple[dict[str, int], dict[str, str]]:
    rx, mac = {}, {}
    for line in read("/proc/net/dev").splitlines()[2:]:
        iface, _, rest = line.partition(":")
        iface = iface.strip()
        if iface and iface != "lo":
            rx[iface] = int(rest.split()[0])
            mac[iface] = read(f"/sys/class/net/{iface}/address").strip()
    return rx, mac


def number(path: str) -> int | None:
    text = read(path).strip()
    return int(text) if text.isdigit() else None


def main() -> None:
    while True:
        rx, mac = network()
        line = {
            "t": time.time(),
            "cg": number("/sys/fs/cgroup/memory.current"),
            "cgpeak": number("/sys/fs/cgroup/memory.peak"),
            "procs": processes(),
            "rx": rx,
            "mac": mac,
        }
        try:
            sys.stdout.write(json.dumps(line, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        except (BrokenPipeError, OSError):
            return
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()

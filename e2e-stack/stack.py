#!/usr/bin/env python3
"""Brings the production stack (compose.yml, with SeaweedFS as the bucket) up and down for the
real-stack browser test (e2e-stack/). It reuses the helpers of scripts/deploy_smoke.py (secrets,
SeaweedFS identity, key directory, health wait, bucket creation) and writes what the browser test
needs to .stack/stack.json: the setup token, the bucket credentials and short clips made by
the worker image's own ffmpeg.

    python3 e2e-stack/stack.py up [--no-build] [--search-and-people]
    python3 e2e-stack/stack.py logs        # compose logs to .stack/compose.log
    python3 e2e-stack/stack.py memory api  # what a service uses and used at most, as JSON
    python3 e2e-stack/stack.py down

For the test of smart search and people (search/):

    python3 e2e-stack/stack.py watch            # memory of api and worker, until stopped
    python3 e2e-stack/stack.py restart          # api and worker, until they are healthy again
    python3 e2e-stack/stack.py jobs             # every job the worker did, and how long it took
    python3 e2e-stack/stack.py sql "SELECT ..." # the rows, as JSON
    python3 e2e-stack/stack.py objects KEY ...  # which of these are in the bucket, as JSON

Linux with Docker and the compose plugin, and sudo (or root) for the key directory.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))

import deploy_smoke as ds  # noqa: E402

ds.PROJECT = "openphotos-e2e"
STATE_DIR = HERE / ".stack"
STATE_FILE = STATE_DIR / "stack.json"
OVERLAYS = [HERE / "compose.mail.yml"]
# The settings of compose.yml for the mail server in that file.
MAIL = {
    "OPENPHOTOS_SMTP_HOST": "mail",
    "OPENPHOTOS_SMTP_PORT": "2525",
    "OPENPHOTOS_SMTP_USER": "api_token",
    "OPENPHOTOS_SMTP_PASSWORD": "any",
    "OPENPHOTOS_SMTP_FROM": "OpenPhotos <photos@example.com>",
    "OPENPHOTOS_SMTP_STARTTLS": "false",
}


def log(message: str) -> None:
    print(f"[e2e-stack] {message}", flush=True)


def load() -> tuple[dict, ds.Stack]:
    state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return state, ds.Stack(Path(state["envFile"]), OVERLAYS)


def make_clips(stack: ds.Stack) -> None:
    """A 3 s H.264 clip with its index at the end (so the worker has to transcode a proxy), and
    MPEG-2 clips in the containers of video cameras."""
    for name, rate, codec, start in (
        ("clip.mp4", 15, "libx264", b"ftyp"),
        ("clip.mxf", 25, "mpeg2video", b"\x06\x0e\x2b\x34"),
        ("clip.mpg", 25, "mpeg2video", b"\x00\x00\x01\xba"),
    ):
        clip = ds.run(
            stack.compose(
                "exec",
                "-T",
                "worker",
                "sh",
                "-c",
                f"ffmpeg -nostdin -v error -f lavfi -i testsrc2=duration=3:size=320x240:rate={rate}"
                f" -c:v {codec} -pix_fmt yuv420p -y /tmp/e2e-{name} >&2"
                f" && cat /tmp/e2e-{name}; rm -f /tmp/e2e-{name}",
            ),
            timeout=120,
        ).stdout
        ds.check(start in clip[:8], f"ffmpeg did not write {name} ({len(clip)} bytes)")
        (STATE_DIR / name).write_bytes(clip)


def default_features(env_file: Path) -> None:
    """Smart search and people as somebody has them who has set nothing: without the lines that
    switch them off for the other tests."""
    off = ("OPENPHOTOS_SMART_SEARCH=", "OPENPHOTOS_FACES=", "OPENPHOTOS_TEXT=")
    lines = env_file.read_text(encoding="utf-8").splitlines(keepends=True)
    env_file.write_text("".join(x for x in lines if not x.startswith(off)), encoding="utf-8")


def up(args: argparse.Namespace) -> int:
    STATE_DIR.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="openphotos-e2e-"))
    env_file, values = ds.write_env(work)
    with env_file.open("a", encoding="utf-8") as env:
        env.writelines(f"{name}={value}\n" for name, value in MAIL.items())
    if args.search_and_people:
        default_features(env_file)
    # Written first, so `down` can clean up even when a later step fails.
    state = {
        "work": str(work),
        "envFile": str(env_file),
        "baseURL": ds.BASE,
        "mailURL": "http://127.0.0.1:8025/messages",
        "setupToken": values["OPENPHOTOS_SETUP_TOKEN"],
        "bucket": ds.BUCKET,
        "s3Key": values["S3_KEY"],
        "s3Secret": values["S3_SECRET"],
        "clip": str(STATE_DIR / "clip.mp4"),
        "mxf": str(STATE_DIR / "clip.mxf"),
        "mpg": str(STATE_DIR / "clip.mpg"),
    }
    STATE_FILE.write_text(json.dumps(state), encoding="utf-8")
    STATE_FILE.chmod(0o600)
    stack = ds.Stack(env_file, OVERLAYS)
    ds.run(stack.compose("config", "--quiet"))
    if not args.no_build:
        log("building images")
        ds.run(stack.compose("build"), timeout=3600)
    ds.start(stack)
    ds.wait_healthy(stack)
    ds.create_bucket(stack)
    make_clips(stack)
    log(f"stack is up at {ds.BASE}")
    return 0


def logs(_: argparse.Namespace) -> int:
    _, stack = load()
    proc = ds.run(stack.compose("logs", "--no-color", "--timestamps"), check_rc=False)
    (STATE_DIR / "compose.log").write_bytes(proc.stdout + proc.stderr)
    return 0


# Runs in the container. The peaks of its processes are added up, so the sum is at least the real
# peak. The cgroup's own peak counts cached file pages too, which the kernel gives back.
MEMORY_PROBE = """
import json, os, re
from pathlib import Path

rss = peak = 0
for status in Path("/proc").glob("[0-9]*/status"):
    if status.parent.name == str(os.getpid()):
        continue
    try:
        text = status.read_text()
    except OSError:
        continue
    now, most = (re.search(name + r":\\s+(\\d+) kB", text) for name in ("VmRSS", "VmHWM"))
    rss += int(now[1]) * 1024 if now else 0
    peak += int(most[1]) * 1024 if most else 0

def cgroup(name, pattern):
    try:
        found = re.search(pattern, Path("/sys/fs/cgroup", name).read_text(), re.M)
    except OSError:
        return None
    return int(found[1]) if found else None

print(json.dumps({"rss": rss, "peakRss": peak, "cgroupPeak": cgroup("memory.peak", r"^(\\d+)"),
                  "oomKills": cgroup("memory.events", r"^oom_kill (\\d+)")}))
"""


def memory(args: argparse.Namespace) -> int:
    _, stack = load()
    done = ds.run(stack.compose("exec", "-T", args.service, "python", "-c", MEMORY_PROBE))
    print(done.stdout.decode().strip())
    return 0


def usage(cgroup: Path) -> dict[str, int]:
    """What the processes of a container use now, the decoder's children too. Without the file
    cache, which the kernel gives back, but with ``shmem``: the files in its tmpfs."""
    stat = dict(x.split() for x in (cgroup / "memory.stat").read_text().splitlines())
    events = dict(x.split() for x in (cgroup / "memory.events").read_text().splitlines())
    return {
        "bytes": int(stat["anon"]) + int(stat["shmem"]) + int(stat["kernel"]),
        "tmpfs": int(stat["shmem"]),
        "oomKills": int(events["oom_kill"]),
    }


def cgroup_of(stack: ds.Stack, service: str) -> Path:
    pid = stack.inspect(service)["State"]["Pid"]
    line = Path(f"/proc/{pid}/cgroup").read_text().splitlines()[-1]
    return Path("/sys/fs/cgroup") / line.split("::", 1)[1].lstrip("/")


def watch(_: argparse.Namespace) -> int:
    """Four times a second, a line for each service in .stack/memory.jsonl."""
    _, stack = load()
    places: dict[str, Path] = {}
    with (STATE_DIR / "memory.jsonl").open("a", encoding="utf-8") as out:
        while True:
            for service in ("api", "worker"):
                try:
                    if service not in places:
                        places[service] = cgroup_of(stack, service)
                    used = usage(places[service])
                except (OSError, ds.SmokeFailure, LookupError, ValueError):  # being restarted
                    places.pop(service, None)
                    continue
                line = {"at": time.time(), "service": service, **used}
                out.write(json.dumps(line) + "\n")
            out.flush()
            time.sleep(0.25)


def restart(_: argparse.Namespace) -> int:
    _, stack = load()
    ds.run(stack.compose("restart", "api", "worker"))
    ds.wait_healthy(stack, timeout=180)
    return 0


def jobs(_: argparse.Namespace) -> int:
    """From the worker's log: a line for each job that ended, and what it says of the models."""
    _, stack = load()
    lines = ds.run(stack.compose("logs", "--no-color", "--no-log-prefix", "worker")).stdout
    done = []
    for line in lines.decode(errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if "duration_ms" in entry and "stage" in entry:
            keep = ("ts", "stage", "asset_id", "outcome", "duration_ms")
        elif entry.get("logger") == "openphotos.ml":
            keep = ("ts", "msg", "bytes")
        else:
            continue
        done.append({k: entry[k] for k in keep if k in entry})
    print(json.dumps(done))
    return 0


def sql(args: argparse.Namespace) -> int:
    _, stack = load()
    query = f"SELECT coalesce(json_agg(t), '[]') FROM ({args.query}) t"
    psql = ["psql", "-U", "openphotos", "-d", "openphotos", "-v", "ON_ERROR_STOP=1", "-At"]
    done = ds.run(stack.compose("exec", "-T", "db", *psql, "-c", query))
    print(done.stdout.decode().strip())
    return 0


def objects(args: argparse.Namespace) -> int:
    """Asks SeaweedFS's own file server, inside its container: the S3 port wants a signature."""
    _, stack = load()
    script = (
        'for key in "$@"; do curl -sS -m 10 -o /dev/null -I -w "%{http_code} $key\\n" '
        f'"http://127.0.0.1:8888/buckets/{ds.BUCKET}/$key"; done'
    )
    done = ds.run(stack.compose("exec", "-T", "seaweedfs", "sh", "-c", script, "sh", *args.keys))
    answers = [x.split(" ", 1) for x in done.stdout.decode().splitlines()]
    strange = [x for x in answers if x[0] not in ("200", "404")]
    ds.check(len(answers) == len(args.keys) and not strange, f"the bucket answered {answers}")
    print(json.dumps([key for status, key in answers if status == "200"]))
    return 0


def down(_: argparse.Namespace) -> int:
    if not STATE_FILE.exists():
        return 0
    state, stack = load()
    ds.run(stack.compose("down", "--volumes", "--remove-orphans"), check_rc=False)
    ds.run(ds.sudo(["rm", "-rf", state["work"]]), check_rc=False)
    shutil.rmtree(state["work"], ignore_errors=True)
    STATE_FILE.unlink(missing_ok=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    up_parser = sub.add_parser("up")
    up_parser.add_argument("--no-build", action="store_true")
    up_parser.add_argument("--search-and-people", action="store_true")
    up_parser.set_defaults(run=up)
    sub.add_parser("logs").set_defaults(run=logs)
    memory_parser = sub.add_parser("memory")
    memory_parser.add_argument("service", choices=["api", "worker"])
    memory_parser.set_defaults(run=memory)
    sub.add_parser("watch").set_defaults(run=watch)
    sub.add_parser("restart").set_defaults(run=restart)
    sub.add_parser("jobs").set_defaults(run=jobs)
    sql_parser = sub.add_parser("sql")
    sql_parser.add_argument("query")
    sql_parser.set_defaults(run=sql)
    objects_parser = sub.add_parser("objects")
    objects_parser.add_argument("keys", nargs="+")
    objects_parser.set_defaults(run=objects)
    sub.add_parser("down").set_defaults(run=down)
    args = parser.parse_args()
    try:
        return args.run(args)
    except ds.SmokeFailure as exc:
        log(f"FAILED: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())

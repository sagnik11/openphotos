"""Launcher for ffmpeg and ffprobe: ``python -I -m openphotos.media._tool_child``.

Started by ``openphotos.media.ffmpeg``, never imported by the server. It puts the limits on
itself and then replaces itself (``execvp``) with the tool, so the tool inherits them:

* ``RLIMIT_AS`` (memory), ``RLIMIT_CPU``, ``RLIMIT_FSIZE`` (no output file can outgrow the cap),
  no core dumps, a bounded number of open files (Linux, macOS);
* ``no_new_privs`` and a new, empty network namespace when the kernel allows it (Linux; see
  ``openphotos.media._decode_child.drop_network``). In a container whose seccomp profile forbids
  ``unshare`` this step does nothing; the explicit protocol whitelist on the command line is then
  what keeps ffmpeg off the network.

Usage: ``_tool_child <memory bytes> <cpu seconds> <max file bytes> -- <program> <args...>``.
On Windows there is nothing to apply and the server starts the tool directly.
"""

import os
import sys

from openphotos.media._decode_child import drop_network


def apply_limits(memory_bytes: int, cpu_seconds: int, file_bytes: int) -> None:
    try:
        import resource
    except ImportError:
        return
    limits = [
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_CPU, cpu_seconds),
        (resource.RLIMIT_FSIZE, file_bytes),
    ]
    if hasattr(resource, "RLIMIT_AS") and sys.platform != "darwin":
        limits.append((resource.RLIMIT_AS, memory_bytes))
    if hasattr(resource, "RLIMIT_NOFILE"):
        limits.append((resource.RLIMIT_NOFILE, 256))
    for which, value in limits:
        _soft, hard = resource.getrlimit(which)
        value = value if hard == resource.RLIM_INFINITY else min(value, hard)
        resource.setrlimit(which, (value, value))


def main(argv: list[str]) -> int:
    try:
        sep = argv.index("--")
        memory, cpu, fsize = int(argv[1]), int(argv[2]), int(argv[3])
    except (ValueError, IndexError):
        print("usage: _tool_child MEMORY CPU FSIZE -- PROGRAM ARGS...", file=sys.stderr)
        return 2
    program = argv[sep + 1 :]
    if not program:
        return 2
    apply_limits(memory, cpu, fsize)
    drop_network()
    try:
        os.execvp(program[0], program)  # noqa: S606 - the point of this launcher
    except OSError as exc:
        print(f"cannot start {program[0]}: {exc}", file=sys.stderr)
        return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv))

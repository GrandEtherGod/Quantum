"""One throwaway process per offline agent job, shut in before it sees any data.

The worker imports its code first, then locks itself in, then reports how well
that worked, and only then is sent the job. It is given bytes, never paths or
keys. ``namespaces`` (Linux) means:

* files: its whole filesystem is one empty, read-only, 4 KB mount;
* network: a new network namespace with no working interface;
* processes: a new process namespace, so it can see and signal nothing else;
* privileges: every capability dropped, and no way to gain new ones.

``process`` is the fallback where the system does not allow that. It is weaker:
a separate process that cannot open a file or socket, but that could still
rename or delete the user's files by path, or signal the user's processes.
Both levels get no environment settings and have limits on time, memory and output.

Not covered: there is no system-call filter, so a kernel bug could still break
out. Inputs are also parsed by the main process, to validate and check the job.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Mapping

from .errors import LoomVerathError
from .utils import canonical_json

NAMESPACES, PROCESS = "namespaces", "process"
MODES = ("auto", "required")
WALL_SECONDS = 60
CPU_SECONDS = 60
MEMORY_BYTES = 1 << 30
MAX_REPLY_BYTES = 5_000_000


class SandboxUnavailable(LoomVerathError):
    """This system cannot isolate the job as strongly as required."""


class SandboxTimeout(LoomVerathError):
    """The job ran out of time."""


class JobFailed(LoomVerathError):
    """The worker ended without a usable result."""


# -- the main process's side --------------------------------------------
# Only what some systems need to start Python at all.
_LOADER_VARIABLES = ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "SYSTEMROOT")
_BOOT = (
    "import json,sys; sys.path[:] = json.loads(sys.argv[1]); "
    "from loom_verath.agent_sandbox import worker; worker()"
)


def _import_paths() -> list[str]:
    """Exactly where this process finds modules, without the current directory."""
    paths = [path for path in sys.path if path and os.path.isabs(path)]
    package = str(Path(__file__).resolve().parent.parent)
    return paths if package in paths else [*paths, package]


def run_job(key: tuple[str, str], as_of: str, inputs: Mapping[str, Any], files: Mapping[str, bytes],
            records: Mapping[str, list[dict[str, Any]]], *, mode: str = "auto", on_level=lambda level: None,
            wall_seconds: float = WALL_SECONDS) -> dict[str, Any]:
    """Run one offline job in its own process. ``on_level`` hears the isolation before any data is sent."""
    if mode not in MODES:
        raise ValueError(f"sandbox must be one of {MODES}")
    # File contents travel after the JSON header as raw bytes.
    header = json.dumps({
        "key": list(key), "as_of": as_of, "inputs": inputs, "records": records,
        "files": [[name, len(data)] for name, data in files.items()],
    }).encode("ascii")
    process = subprocess.Popen(
        [sys.executable, "-I", "-B", "-c", _BOOT, json.dumps(_import_paths())],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={name: os.environ[name] for name in _LOADER_VARIABLES if name in os.environ}, cwd=os.path.abspath(os.sep), close_fds=True,
    )
    timed_out = threading.Event()

    def stop() -> None:
        timed_out.set()
        process.kill()

    timer = threading.Timer(wall_seconds, stop)
    timer.start()
    sender = None
    try:
        level = process.stdout.readline(64).decode("ascii", "replace").strip()
        if level not in (NAMESPACES, PROCESS) or (mode == "required" and level != NAMESPACES):
            if timed_out.is_set():
                raise SandboxTimeout("The job ran out of time.")
            raise SandboxUnavailable("This system cannot isolate the job as required.")
        on_level(level)

        def send() -> None:
            try:
                with process.stdin as pipe:
                    pipe.write(header + b"\n")
                    for data in files.values():
                        pipe.write(data)
            except OSError:
                pass  # the worker died; the empty reply below says so

        sender = threading.Thread(target=send, daemon=True)
        sender.start()
        reply = process.stdout.read(MAX_REPLY_BYTES + 1)
    finally:
        timer.cancel()
        process.kill()
        process.wait()
        process.stdout.close()
        if sender is None:
            process.stdin.close()
        else:
            sender.join()
    if timed_out.is_set():
        raise SandboxTimeout("The job ran out of time.")
    if len(reply) > MAX_REPLY_BYTES:
        raise JobFailed("The result is too large.")
    try:
        answer = json.loads(reply)
        if "output" in answer:
            return answer["output"]
        raise JobFailed(f"The job stopped with {str(answer['error'])[:80]}.")
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise JobFailed("The worker ended without a result.") from exc


# -- the worker's side --------------------------------------------------
_NEWNS, _NEWUTS, _NEWIPC, _NEWUSER, _NEWPID, _NEWNET = 0x20000, 0x4000000, 0x8000000, 0x10000000, 0x20000000, 0x40000000
_MS_RDONLY, _MS_NOSUID, _MS_NODEV, _MS_NOEXEC, _MS_REC, _MS_PRIVATE = 1, 2, 4, 8, 0x4000, 0x40000
_MNT_DETACH = 2
_PDEATHSIG, _DUMPABLE, _CAPBSET_DROP, _NO_NEW_PRIVS = 1, 4, 24, 38


def _must(result: int) -> None:
    if result != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _enter_namespaces(libc: Any) -> None:
    """Move into an empty world. Raises ``OSError`` where the system does not allow it."""
    uid, gid = os.getuid(), os.getgid()
    _must(libc.unshare(_NEWUSER | _NEWNS | _NEWNET | _NEWPID | _NEWIPC | _NEWUTS))
    for name, text in (("setgroups", "deny"), ("uid_map", f"{uid} {uid} 1"), ("gid_map", f"{gid} {gid} 1")):
        with open(f"/proc/self/{name}", "w", encoding="ascii") as handle:
            handle.write(text)
    with open("/proc/sys/user/max_user_namespaces", "w", encoding="ascii") as handle:
        handle.write("0")  # the worker cannot start a namespace of its own to regain privileges in
    _must(libc.mount(b"none", b"/", None, ctypes.c_ulong(_MS_REC | _MS_PRIVATE), None))
    # /dev is only a place that always exists to hang the new, empty root on.
    flags = _MS_RDONLY | _MS_NOSUID | _MS_NODEV | _MS_NOEXEC
    _must(libc.mount(b"none", b"/dev", b"tmpfs", ctypes.c_ulong(flags), b"size=4k,mode=0555"))
    os.chdir("/dev")
    _must(libc.pivot_root(b".", b"."))
    _must(libc.umount2(b".", _MNT_DETACH))
    os.chdir("/")
    if os.listdir("/"):
        raise OSError("the new root is not empty")


def _drop_privileges(libc: Any) -> None:
    def prctl(option: int, value: int = 0) -> int:
        return libc.prctl(option, ctypes.c_ulong(value), ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0))

    for capability in range(64):
        prctl(_CAPBSET_DROP, capability)  # refused without privileges, where there is nothing to drop
    head = (ctypes.c_uint32 * 2)(0x20080522, 0)  # capability ABI version 3, this process
    _must(libc.capset(head, (ctypes.c_uint32 * 6)()))
    _must(prctl(_NO_NEW_PRIVS, 1))
    _must(prctl(_DUMPABLE, 0))


def _limit() -> None:
    import resource

    for name, value in (("RLIMIT_CPU", CPU_SECONDS), ("RLIMIT_AS", MEMORY_BYTES), ("RLIMIT_FSIZE", 0), ("RLIMIT_CORE", 0),
                        ("RLIMIT_NPROC", 0),
                        ("RLIMIT_NOFILE", 0)):  # no new file, socket or pipe; the two open pipes keep working
        if hasattr(resource, name):
            resource.setrlimit(getattr(resource, name), (value, value))


def _lock_in() -> str:
    """Shut this process in and say how well it worked."""
    libc = level = None
    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        try:
            _enter_namespaces(libc)
            level = NAMESPACES
        except (OSError, AttributeError):
            level = PROCESS
        if level == NAMESPACES:
            parent = os.fork()  # the new process namespace starts with the child
            if parent:
                os.close(0)
                os.close(1)
                os.waitpid(parent, 0)
                os._exit(0)
            _must(libc.prctl(_PDEATHSIG, ctypes.c_ulong(9), ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0)))
            if os.getppid() != 0:  # 0 is what a parent outside the namespace looks like
                raise OSError("not in a new process namespace")
        _drop_privileges(libc)
    _limit()
    return level or PROCESS


def _preload() -> None:
    """Import what the jobs load late, because nothing can be opened after the lock."""
    import _strptime  # noqa: F401  (datetime.strptime)
    import encodings.ascii  # noqa: F401
    import encodings.utf_8_sig  # noqa: F401
    import resource  # noqa: F401

    from . import agent_executors  # noqa: F401


def worker() -> None:
    _preload()
    level = _lock_in()
    out, source = sys.stdout.buffer, sys.stdin.buffer
    out.write(level.encode("ascii") + b"\n")
    out.flush()
    # Everything below this line works on data that is not trusted.
    from .agent_executors import compute

    try:
        request = json.loads(source.readline())
        files = {name: source.read(size) for name, size in request["files"]}
        output = compute(tuple(request["key"]), request["as_of"], request["inputs"], files, request["records"])
        reply = canonical_json({"output": output})
    except BaseException as exc:
        reply = canonical_json({"error": type(exc).__name__})
    out.write(reply.encode("utf-8"))
    out.flush()
    os._exit(0)

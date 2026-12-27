"""The sandbox, tested by running hostile code where the agent's code would run."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from loom_verath import agent_sandbox
from loom_verath.agent_sandbox import NAMESPACES, PROCESS, JobFailed, SandboxTimeout, SandboxUnavailable, run_job
from tests.test_agent_executors import AgentCase

NOW = "2026-01-01T00:00:00.000000Z"
JOB = ("goetia.17.botis", "claim.verify")
NO_NAMESPACES = "def no(libc): raise OSError('not allowed')\nagent_sandbox._enter_namespaces = no\n"


def hostile(body: str, *, before: str = "") -> str:
    """A worker whose job is replaced by ``body``, which fills the dict ``out``."""
    lines = "\n".join("    " + line for line in body.strip().splitlines())
    return (
        "import json,sys; sys.path[:] = json.loads(sys.argv[1])\n"
        "import ctypes, os, signal, socket, subprocess, resource, time\n"
        "from loom_verath import agent_executors, agent_sandbox\n"
        f"def attempt(name, action):\n    try: out[name] = repr(action())\n    except BaseException as exc: out[name] = type(exc).__name__\n"
        f"def compute(key, as_of, inputs, files, records):\n    global out\n    out = {{}}\n{lines}\n    return out\n"
        f"agent_executors.compute = compute\n{before}agent_sandbox.worker()\n"
    )


def attack(body: str, *, before: str = "", **options):
    levels = []
    with mock.patch.object(agent_sandbox, "_BOOT", hostile(body, before=before)):
        return run_job(JOB, NOW, options.pop("inputs", {}), {}, {}, on_level=levels.append, **options), levels[0]


def namespaces_work() -> bool:
    return attack("pass")[1] == NAMESPACES


FULL = namespaces_work()


class HostileCodeTests(unittest.TestCase):
    PROBES = """
attempt('read', lambda: open('/etc/passwd').read())
attempt('secret', lambda: open(inputs['secret']).read())
attempt('write', lambda: open('/tmp/x', 'w'))
attempt('socket', lambda: socket.create_connection(('127.0.0.1', inputs['port']), 1))
attempt('udp', lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
attempt('unix', lambda: socket.socket(socket.AF_UNIX))
attempt('reuse_a_closed_slot', lambda: (os.close(0), os.open('/etc/passwd', os.O_RDONLY)))
attempt('raise_limit', lambda: resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64)))
attempt('program', lambda: subprocess.run(['/bin/true']))
out['environment'] = sorted(os.environ)
"""

    def probe(self, **options):
        import socket

        with tempfile.TemporaryDirectory() as folder, socket.create_server(("127.0.0.1", 0)) as server:
            secret = Path(folder) / "secret"
            secret.write_text("the key", encoding="utf-8")
            with mock.patch.dict(os.environ, {"MY_TOKEN": "x"}):
                return attack(self.PROBES, inputs={"secret": str(secret), "port": server.getsockname()[1]}, **options)

    def check_closed(self, out):
        for name in ("read", "secret", "write", "socket", "udp", "unix", "reuse_a_closed_slot", "raise_limit", "program"):
            self.assertRegex(out[name], r"^\w*(Error|Exception)$", name)
        self.assertLessEqual(set(out["environment"]), {"LC_CTYPE", *agent_sandbox._LOADER_VARIABLES})

    def test_no_files_network_programs_or_environment(self):
        out, _ = self.probe()
        self.check_closed(out)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux only")
    def test_the_fallback_is_closed_too_and_says_what_it_is(self):
        out, level = self.probe(before=NO_NAMESPACES)
        self.assertEqual(PROCESS, level)
        self.check_closed(out)

    @unittest.skipUnless(FULL, "this system does not allow namespaces")
    def test_full_isolation_hides_files_and_processes(self):
        with tempfile.NamedTemporaryFile(delete=False) as victim:
            self.addCleanup(os.unlink, victim.name)
        bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(bystander.wait)
        self.addCleanup(bystander.kill)
        out, _ = attack("""
attempt('exists', lambda: os.stat(inputs['file']))
attempt('delete', lambda: os.unlink(inputs['file']))
attempt('mkdir', lambda: os.mkdir('/x'))
attempt('climb', lambda: (os.chdir('../../..'), os.stat('etc')))
attempt('kill', lambda: os.kill(inputs['pid'], signal.SIGKILL))
out['pid'], out['parent'] = os.getpid(), os.getppid()
libc = ctypes.CDLL(None, use_errno=True)
out['mount'] = libc.mount(b'none', b'/', b'proc', ctypes.c_ulong(0), None)
out['namespace'] = libc.unshare(0x10000000)
out['bounding'] = sum(libc.prctl(23, ctypes.c_ulong(c), 0, 0, 0) == 1 for c in range(41))
out['no_new_privs'] = libc.prctl(39, 0, 0, 0, 0)
""", inputs={"file": victim.name, "pid": bystander.pid})
        self.assertEqual({"exists": "FileNotFoundError", "delete": "FileNotFoundError", "climb": "FileNotFoundError",
                          "kill": "ProcessLookupError"}, {name: out[name] for name in ("exists", "delete", "climb", "kill")})
        self.assertIn(out["mkdir"], {"OSError", "PermissionError"})
        self.assertEqual((1, 0, -1, -1, 0, 1), tuple(out[name] for name in (
            "pid", "parent", "mount", "namespace", "bounding", "no_new_privs")))
        self.assertIsNone(bystander.poll())
        self.assertTrue(os.path.exists(victim.name))

    def test_required_refuses_before_sending_anything(self):
        seen = []
        with mock.patch.object(agent_sandbox, "_BOOT", hostile("pass", before=NO_NAMESPACES)):
            with self.assertRaises(SandboxUnavailable):
                run_job(JOB, NOW, {}, {}, {}, mode="required", on_level=seen.append)
        self.assertEqual([], seen)

    def test_a_job_that_hangs_is_stopped(self):
        started = time.monotonic()
        with self.assertRaises(SandboxTimeout):
            attack("time.sleep(120)", wall_seconds=1.5)
        self.assertLess(time.monotonic() - started, 10)

    def test_floods_crashes_and_nonsense_are_refused(self):
        for body in ("out['x'] = 'a' * 6_000_000", "os._exit(3)", "os.write(1, b'nonsense'); os._exit(0)",
                     "os.write(1, b'[]'); os._exit(0)", "raise SystemExit", "x = bytearray(2 ** 31)"):
            with self.subTest(body=body), self.assertRaises(JobFailed):
                attack(body)

    def test_unknown_mode(self):
        with self.assertRaises(ValueError):
            run_job(JOB, NOW, {}, {}, {}, mode="off")


class SandboxedSessionTests(AgentCase):
    def quote(self):
        return self.run_job(*JOB, {"quotation": "Revenue rose"}, {"r.txt": "Revenue rose to 120."})

    def test_isolation_is_sealed_and_shown(self):
        session = self.quote()
        self.assertEqual("verified", session["verdict"])
        self.assertIn(session["isolation"], {NAMESPACES, PROCESS})
        events = [json.loads(row["payload_json"]) for row in self.runtime.database.connection.execute(
            "SELECT payload_json FROM ledger WHERE event_type='agent_session_isolated' AND session_id=?", (session["session_id"],))]
        self.assertEqual([{"isolation": session["isolation"]}], events)
        self.assertTrue(self.runtime.verify()["valid"])

    def test_a_failed_worker_ends_the_session_and_its_certificate(self):
        self.manager.sandbox = "required"
        with mock.patch.object(agent_sandbox, "_BOOT", hostile("pass", before=NO_NAMESPACES)):
            session = self.quote()
        self.assertEqual(("terminated", "SandboxUnavailable", None), (session["state"], session["reason"], session["isolation"]))
        self.assertEqual("revoked", self.runtime.agent_certs.verify(session["child_cert_id"])["reason"])

    def test_a_lying_worker_is_quarantined(self):
        with mock.patch.object(agent_sandbox, "_BOOT", hostile("out.update(found=False, matches=[], sources_searched=1)")):
            self.assertEqual("quarantined", self.quote()["verdict"])


if __name__ == "__main__":
    unittest.main()

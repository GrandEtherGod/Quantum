import json
import unittest

from loom_verath.agent_registry import RegistryDenied
from tests.test_agent_sessions import CAPS, SAMIGINA, SessionCase


def lie(ctx, inputs):
    return {"size": 10**6, "claim": "purple-elephant"}


class SupervisionTests(SessionCase):
    run_with = staticmethod(lie)

    def test_a_false_result_is_quarantined_and_kept_out_of_memory(self):
        result = self.manager.run(self.order(files=("a.txt",)), self.cred(SAMIGINA))
        self.assertEqual(("licensed", "quarantined", "size_wrong"),
                         (result["state"], result["verdict"], result["reason"]))
        with self.assertRaises(RegistryDenied):
            self.manager.output(result["session_id"])
        for path in self.data.glob("loom_verath.sqlite3*"):
            self.assertNotIn(b"purple-elephant", path.read_bytes())
        self.assertNotIn("purple-elephant", json.dumps(self.runtime.memory.search("purple elephant"), default=str))
        held = self.manager.read_quarantine(result["session_id"], actor="founder")
        self.assertEqual(["size_wrong"], held["reasons"])
        self.assertEqual("agent_quarantine_read", self.runtime.ledger.all_events()[-1]["event_type"])

    def test_three_failures_suspend_the_agent_until_the_ring_reinstates_it(self):
        for expected in ("active", "active", "suspended"):
            self.manager.run(self.order(), self.cred(SAMIGINA))
            self.assertEqual(expected, self.registry.get(SAMIGINA)["status"])
        self.refused("G1", "suspended", self.order())
        self.creds[SAMIGINA] = self.registry.reinstate(SAMIGINA, self.ring)
        self.manager.open(self.order(), self.cred(SAMIGINA))

    def test_without_a_check_the_result_is_escalated_not_verified(self):
        self.manager.supervisor.checks.clear()
        result = self.manager.run(self.order(), self.cred(SAMIGINA))
        self.assertEqual(("escalated", "no_check_bound"), (result["verdict"], result["reason"]))
        self.assertFalse(result["output_approved"])
        result = self.manager.approve_output(result["session_id"], self.ring)
        self.assertEqual(("escalated", True), (result["verdict"], result["output_approved"]))

    def test_a_check_that_crashes_never_passes_the_output(self):
        self.manager.supervisor.bind(SAMIGINA, CAPS[SAMIGINA], lambda view: view.output["absent"])
        result = self.manager.run(self.order(), self.cred(SAMIGINA))
        self.assertEqual(("quarantined", "check_failed:KeyError"), (result["verdict"], result["reason"]))


if __name__ == "__main__":
    unittest.main()

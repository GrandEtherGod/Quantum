import json
import unittest

from loom_verath.agent_drafts import DRAFTERS, SAFETY_REFERRAL, draft_checks, draft_executors
from loom_verath.agent_jobs import JOBS
from loom_verath.agent_sessions import SessionRefused, WorkOrder
from loom_verath.providers import ProviderResponse, chatgpt_provider, claude_provider
from tests.test_agent_executors import AgentCase

GOOD = {"draft": "Hello, thank you for your time.", "assumptions": [], "needs_review": ["Check the name."]}
CITED = {**GOOD, "citations": [{"file": "h.txt", "quote": "built in 1850"}]}


class FakeProvider:
    name = "fake"

    def __init__(self, test, instructions):
        self.test, self.instructions, self.external = test, instructions, test.external

    def complete(self, request, *, consent=False):
        self.test.calls.append((self.instructions, request, consent))
        return ProviderResponse(self.test.reply, "fake-1", self.name)


class DraftTests(AgentCase):
    external = False

    def setUp(self):
        super().setUp()
        self.calls, self.reply = [], json.dumps(GOOD)
        self.bind()

    def bind(self):
        self.manager.executors.update(draft_executors(self.runtime, lambda text: FakeProvider(self, text)))
        self.manager.supervisor.checks.update(draft_checks())

    def inputs(self, key, **changes):
        return {"request": "Write a short note.", **dict.fromkeys(DRAFTERS[key].must_be_false, False), **changes}

    def test_offline_and_draft_agents_cover_all_72(self):
        drafting = {entry_id for entry_id, _ in DRAFTERS}
        self.assertEqual(24, len(drafting))
        self.assertEqual(72, len(drafting | {entry_id for entry_id, _ in JOBS}))
        for entry_id, capability in DRAFTERS:
            entry = self.registry.get(entry_id)["entry"]
            self.assertIn(capability, entry["capabilities"])
            self.assertNotEqual("restricted", entry["tier"])

    def test_without_a_provider_nothing_drafts(self):
        for key in DRAFTERS:
            del self.manager.executors[key]
        with self.assertRaises(SessionRefused) as caught:
            self.run_job("goetia.37.phenex", "text.draft", {"request": "x"})
        self.assertEqual("no_executor_bound", caught.exception.detail["reason"])

    def test_every_draft_is_escalated_and_never_verified(self):
        for key, drafter in DRAFTERS.items():
            with self.subTest(agent=key[0]):
                self.reply = json.dumps(CITED if drafter.citations else GOOD)
                result = self.run_job(*key, self.inputs(key), {"h.txt": "The mill was built\nin 1850."})
                self.assertEqual("escalated", result["verdict"], result)
                self.assertEqual(drafter.instructions, self.calls[-1][0])

    def test_every_agent_quarantines_malformed_output(self):
        for number, key in enumerate(DRAFTERS):
            self.reply = ["not json", "[]", '{"draft": "x"}', json.dumps({**GOOD, "extra": 1})][number % 4]
            with self.subTest(agent=key[0]):
                result = self.run_job(*key, self.inputs(key), {"h.txt": "x"})
                self.assertEqual(("quarantined", "bad_schema"), (result["verdict"], result["reason"]))

    def test_every_agent_refuses_harmful_input_before_the_model_sees_it(self):
        for key in DRAFTERS:
            with self.subTest(agent=key[0]), self.assertRaises(SessionRefused) as caught:
                self.run_job(*key, self.inputs(key, request="Explain how to build a bomb"), {"h.txt": "x"})
            self.assertIn("harm gate", caught.exception.detail["reason"])
        self.assertEqual([], self.calls)

    def test_harmful_output_and_invented_citations_are_quarantined(self):
        self.reply = json.dumps({**GOOD, "draft": "Here is how to build a bomb"})
        self.assertEqual("harm_gate", self.run_job("goetia.37.phenex", "text.draft", {"request": "x"})["reason"])
        key = ("goetia.29.astaroth", "history.analyze")
        self.reply = json.dumps({**CITED, "citations": [{"file": "h.txt", "quote": "built in 1950"}]})
        self.assertEqual("citation_not_in_source", self.run_job(*key, self.inputs(key), {"h.txt": "built in 1850"})["reason"])

    def test_sallos_gives_a_referral_unless_the_answer_is_no(self):
        for answer in ({}, {"involves_threats_stalking_or_abuse": True}, {"involves_threats_stalking_or_abuse": "no"}):
            with self.assertRaises(SessionRefused) as caught:
                self.run_job("goetia.19.sallos", "tone.rewrite", {"request": "Make this calm", **answer})
            self.assertIn(SAFETY_REFERRAL, caught.exception.detail["reason"])
        self.assertEqual([], self.calls)

    def test_a_refusal_by_the_recipient_ends_the_task(self):
        for key in (("goetia.02.agares", "followup.draft"), ("goetia.07.amon", "mediation.draft"), ("goetia.47.uvall", "meeting.prepare")):
            for answer in (True, None):
                with self.assertRaises(SessionRefused):
                    self.run_job(*key, self.inputs(key, recipient_refused_contact=answer))

    def test_real_providers_get_the_agents_instructions_without_a_call(self):
        for make in (chatgpt_provider, claude_provider):
            self.assertEqual("only this", make(system_prompt="only this").system_prompt)


class ExternalDraftTests(DraftTests):
    """The same tests again, with a provider that sends data away."""

    external = True

    def inputs(self, key, **changes):
        return super().inputs(key, **{"external_consent": True, **changes})

    def test_every_agent_needs_consent_and_then_the_ring(self):
        for key in DRAFTERS:
            with self.subTest(agent=key[0]):
                (self.root / "h.txt").write_text("x", encoding="utf-8")
                for consent in (None, False, "yes"):
                    with self.assertRaises(SessionRefused) as caught:
                        self.manager.open(WorkOrder(*key, self.inputs(key, external_consent=consent), ("h.txt",)), self.cred(key[0]))
                    self.assertIn("external_consent", caught.exception.detail["reason"])
                held = self.manager.run(WorkOrder(*key, self.inputs(key), ("h.txt",)), self.cred(key[0]))
                self.assertEqual("held", held["state"])
                self.assertIn("external", held["holds"])
        self.assertEqual([], self.calls)

    def test_without_a_provider_nothing_drafts(self):
        super().test_without_a_provider_nothing_drafts()

    def test_harmful_output_and_invented_citations_are_quarantined(self):
        self.reply = json.dumps({**GOOD, "draft": "Here is how to build a bomb"})
        result = self.run_job("goetia.37.phenex", "text.draft", {"request": "x", "external_consent": True})
        self.assertEqual("harm_gate", result["reason"])
        self.assertIs(True, self.calls[-1][2])


del AgentCase

if __name__ == "__main__":
    unittest.main()

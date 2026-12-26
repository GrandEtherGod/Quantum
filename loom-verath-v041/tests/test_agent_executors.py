import copy
import inspect
import json
import random
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from loom_verath import LoomVerathRuntime, agent_checks, agent_executors
from loom_verath.agent_checks import offline_checks
from loom_verath.agent_executors import offline_executors
from loom_verath.agent_jobs import JOBS, UNITS
from loom_verath.agent_registry import RatifierKey
from loom_verath.agent_sessions import SessionManager, SessionRefused, WorkOrder, WorkRefused
from loom_verath.supervision import CheckView
from tests.agent_cases import CASES


class AgentCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "work"
        self.root.mkdir()
        self.runtime = LoomVerathRuntime(Path(self.temp.name) / "data", agent_registry=True)
        self.registry = self.runtime.agent_registry
        self.registry.load_catalogue()
        self.ring = RatifierKey.generate()
        self.registry.pin_ratifier(self.ring.public_key_b64)
        self.manager = SessionManager(self.runtime, workspace=self.root, executors=offline_executors(), checks=offline_checks())
        self.creds = {}

    def tearDown(self):
        self.runtime.close()
        self.temp.cleanup()

    def cred(self, entry_id):
        if entry_id not in self.creds:
            self.creds[entry_id] = self.registry.ratify(entry_id, self.ring)
        return self.creds[entry_id]

    def run_job(self, entry_id, capability, inputs=None, files=None):
        for name, text in (files or {}).items():
            (self.root / name).write_text(text, encoding="utf-8", newline="")
        order = WorkOrder(entry_id, capability, inputs or {}, tuple(files or {}))
        return self.manager.run(order, self.cred(entry_id), self.ring)


class EveryAgentTests(AgentCase):
    def test_every_job_has_a_case_an_executor_and_its_own_check(self):
        self.assertEqual({(case.entry_id, case.capability) for case in CASES}, set(JOBS))
        self.assertEqual(set(offline_executors()), set(JOBS))
        self.assertEqual(set(offline_checks()), set(JOBS))
        self.assertEqual(49, len({entry_id for entry_id, _ in JOBS}))
        for entry_id, capability in JOBS:
            self.assertIn(capability, self.registry.get(entry_id)["entry"]["capabilities"])

    def test_checks_do_not_use_the_executors(self):
        self.assertNotIn("import agent_executors", inspect.getsource(agent_checks))
        self.assertNotIn("from .agent_executors", inspect.getsource(agent_checks))
        self.assertNotIn("agent_checks import", inspect.getsource(agent_executors))

    def test_known_answers(self):
        for case in CASES:
            with self.subTest(agent=case.entry_id, job=case.capability):
                result = self.run_job(case.entry_id, case.capability, case.inputs, case.files)
                self.assertEqual(("licensed", "verified", None), (result["state"], result["verdict"], result["reason"]))
                output = self.manager.output(result["session_id"])
                for key, value in case.expect.items():
                    self.assertEqual(value, output[key], key)
                if case.found is not None:
                    self.assertEqual(case.found, [(item["rule"], item["record"]) for item in output["findings"]])
                self.assertTrue(output["limits"])
        self.assertTrue(self.runtime.verify()["valid"])

    def test_every_check_catches_a_damaged_output(self):
        for case in CASES:
            with self.subTest(agent=case.entry_id, job=case.capability):
                session = self.run_job(case.entry_id, case.capability, case.inputs, case.files)
                good = self.manager.output(session["session_id"])
                files = {name: text.encode() for name, text in case.files.items()}
                check = self.manager.supervisor.checks[(case.entry_id, case.capability)]

                def view(output):
                    return CheckView(self.runtime, session["session_id"], case.entry_id, case.capability,
                                     session["opened_at"], case.inputs, files, output)

                bad = copy.deepcopy(good)
                case.break_it(bad)
                self.assertNotEqual(good, bad)
                self.assertEqual([], check(view(good)))
                self.assertTrue(check(view(bad)), "damage was not caught")
                self.assertTrue(check(view({**good, "limits": []})), "removed limits were not caught")

    def test_every_agent_refuses_a_path_outside_the_workspace(self):
        (Path(self.temp.name) / "secret.txt").write_text("no", encoding="utf-8")
        for entry_id, capability in JOBS:
            with self.subTest(agent=entry_id, job=capability):
                case = next(case for case in CASES if case.capability == capability)
                with self.assertRaises(SessionRefused) as caught:
                    self.manager.open(WorkOrder(entry_id, capability, case.inputs, ("../secret.txt",)), self.cred(entry_id))
                self.assertEqual("G4", caught.exception.detail["gate"])


class RefusalTests(AgentCase):
    def refuse(self, entry_id, capability, inputs=None, files=None, text=""):
        with self.assertRaises(SessionRefused) as caught:
            self.run_job(entry_id, capability, inputs, files)
        self.assertEqual("G4", caught.exception.detail["gate"])
        self.assertIn(text, caught.exception.detail["reason"])

    def test_records_about_minors_are_refused(self):
        self.refuse("goetia.12.sitri", "consent.check", {"as_of": "2026-01-01"},
                    {"p.csv": "id,minor,contact_refused,consent_recorded,consent_expires\na,true,false,true,\n"}, "minors")

    def test_forbidden_categories_are_refused(self):
        self.refuse("goetia.38.halphas", "stock.readiness", {"target_days": 1},
                    {"s.csv": "id,item,category,stock,daily_use\n1,Rounds,ammunition,1,1\n"}, "category")
        for category in ("food", "drink", "medicine"):
            self.refuse("goetia.61.zagan", "substitution.compare", None,
                        {"o.csv": f"id,option,category,unit_cost,quantity,meets_requirements\n1,X,{category},1,1,true\n"}, "category")

    def test_bad_records_are_refused_not_guessed_at(self):
        head = "id,asset,owner\n"
        for name, text in (
            ("a.csv", head + "1,Boat\n"), ("b.csv", "id,asset,owner,note\n1,a,b,c\n"), ("c.csv", head + "1,Boat,\n"),
            ("d.csv", head + "1,a,b\n1,c,d\n"), ("e.csv", head), ("f.csv", ""), ("g.json", "{}"), ("h.json", "[1]"),
            ("i.json", '[{"id":"1","id":"2","asset":"a","owner":"b"}]'), ("j.json", '[{"id":NaN,"asset":"a","owner":"b"}]'),
            ("k.json", "[" * 50_000), ("l.json", '[{"id":1,"asset":"a","owner":"b"}]'),
        ):
            with self.subTest(name=name):
                self.refuse("goetia.40.raum", "asset.records", None, {name: text})

    def test_dates_and_numbers_are_strict(self):
        for value in ("2026-02-30", "26-01-01", "2026-1-1", "yesterday"):
            self.refuse("goetia.63.andras", "conflict.timeline", None, {"t.csv": f"id,date,text,source\na,{value},x,y\n"})
        for value in ("1e5", "NaN", "inf", "1,5", "0x1", "--1", "9" * 20):
            self.refuse("goetia.18.bathin", "travel.plan", None, {
                "t.csv": f'id,start,end,origin,destination,cost\n1,2026-05-01T08:00,2026-05-01T12:00,A,B,"{value}"\n'})

    def test_circular_plans_crossed_outlines_and_mixed_units_are_refused(self):
        self.refuse("goetia.39.malphas", "plan.schedule", None, {"p.csv": "id,duration,depends_on\na,1,b\nb,1,a\n"}, "circle")
        self.refuse("goetia.46.bifrons", "geometry.compute", {"points": [[0, 0], [2, 2], [2, 0], [0, 2]]}, None, "cross")
        self.refuse("goetia.46.bifrons", "geometry.compute", {"points": [[0, 0], [4, 0], [2, 0]]}, None, "fold")
        self.refuse("goetia.65.andrealphus", "measurement.convert", {"value": 1, "from_unit": "kg", "to_unit": "m"}, None, "kind")
        self.refuse("goetia.65.andrealphus", "measurement.convert", {"value": -300, "from_unit": "C", "to_unit": "K"}, None, "zero")
        self.refuse("goetia.10.buer", "logic.review", {"premises": ["a & "], "conclusion": "a"}, None, "read")

    def test_unlisted_work_of_a_working_agent_stays_refused(self):
        with self.assertRaises(SessionRefused) as caught:
            self.manager.open(WorkOrder("goetia.36.stolas", "botany.identify"), self.cred("goetia.36.stolas"))
        self.assertEqual("no_executor_bound", caught.exception.detail["reason"])

    def test_dormant_agents_cannot_work(self):
        borrowed = self.cred("goetia.58.amy")
        for entry_id, capability in JOBS:
            if entry_id == "goetia.58.amy":
                continue
            with self.subTest(agent=entry_id), self.assertRaises(SessionRefused) as caught:
                self.manager.open(WorkOrder(entry_id, capability), borrowed)
            self.assertEqual("G1", caught.exception.detail["gate"])


class AgreementTests(AgentCase):
    """Agent and check are different code. Random inputs must not split them."""

    def agree(self, entry_id, capability, inputs, files):
        key = entry_id, capability
        context = type("Ctx", (), {
            "file_names": tuple(files), "read": staticmethod(files.__getitem__), "text": staticmethod(lambda name: files[name].decode()),
            "run_sandboxed": staticmethod(lambda key, inputs, files, records: agent_executors.compute(key, "", inputs, files, records))})
        output = self.manager.executors[key].run(context, inputs)
        view = CheckView(self.runtime, "s", entry_id, capability, "2026-01-01T00:00:00.000000Z", inputs, files, output)
        self.assertEqual([], self.manager.supervisor.checks[key](view), (inputs, files, output))
        return output

    def test_random_records(self):
        rng = random.Random(7)
        dates = [f"2026-0{m}-{d:02}" for m in range(1, 4) for d in (1, 2, 14, 28)]
        times = [f"{day}T{h:02}:00" for day in dates[:4] for h in (8, 9, 17)]
        makers = {
            "str": lambda: rng.choice(["a", "b", "A ", "é", "self", "Straße"]), "num": lambda: rng.choice(["0", "1", "1.50", "2.05", "10", "9", "0.333"]),
            "int": lambda: str(rng.randint(1, 5)), "bool": lambda: rng.choice(["true", "false"]),
            "date": lambda: rng.choice(dates), "datetime": lambda: rng.choice(times)}
        ran = 0
        for (entry_id, capability), job in JOBS.items():
            if not job.tables or capability == "math.verify":
                continue
            for _ in range(60):
                files = {}
                for index, schema in enumerate(job.tables):
                    ids = [str(n) for n in rng.sample(range(8), rng.randint(1, 6))]
                    lines = [",".join(schema)]
                    for item in ids:
                        cells = []
                        for name, kind in schema.items():
                            if name == "id":
                                cells.append(item)
                            elif kind.endswith("?") and rng.random() < 0.3:
                                cells.append("")
                            elif name in job.allowed:
                                cells.append(rng.choice(job.allowed[name]))
                            elif name in ("depends_on", "asset_id", "supported_by"):
                                cells.append(str(rng.randint(0, 8)))
                            else:
                                cells.append(makers[kind.rstrip("?")]())
                        lines.append(",".join(cells))
                    files[f"{index}.csv"] = ("\n".join(lines) + "\n").encode()
                inputs = {"as_of": "2026-03-20", "target_days": 3, "query": "A", "max_level_db": 2}
                inputs = {name: value for name, value in inputs.items() if name in job.params}
                try:
                    self.agree(entry_id, capability, inputs, files)
                    ran += 1
                except WorkRefused:
                    continue
        self.assertGreater(ran, 1200)

    def test_random_arithmetic(self):
        rng = random.Random(11)
        rows = ["id,expression,claimed"]
        for index in range(3000):
            text = "".join(rng.choice(["1", "2", "0.5", "10", "+", "-", "*", "/", "^", "(", ")", " ", "3"]) for _ in range(rng.randint(1, 11)))
            rows.append(f"{index},({text}),{rng.choice(['1', '0.5', '2/4'])}")
        output = self.agree("goetia.32.asmoday", "math.verify", {}, {"m.csv": "\n".join(rows).encode()})
        self.assertEqual({"correct", "incorrect", "not_computable"}, {item["status"] for item in output["results"]})
        self.assertGreater(sum(item["status"] != "not_computable" for item in output["results"]), 200)

    def test_random_logic(self):
        rng = random.Random(3)

        def formula(depth):
            if depth == 0 or rng.random() < 0.2:
                return rng.choice("pqrs")
            if rng.random() < 0.25:
                return "~" + formula(depth - 1)
            text = f"{formula(depth - 1)} {rng.choice(['&', '|', '->', '<->'])} {formula(depth - 1)}"
            return f"({text})" if rng.random() < 0.5 else text

        seen = set()
        for _ in range(400):
            inputs = {"premises": [formula(2) for _ in range(rng.randint(1, 3))], "conclusion": formula(2)}
            seen.add(self.agree("goetia.10.buer", "logic.review", inputs, {})["valid"])
        self.assertEqual({True, False}, seen)

    def test_random_outlines(self):
        rng = random.Random(5)
        ran = 0
        for _ in range(3000):
            points = [[rng.randint(0, 6), rng.randint(0, 6)] for _ in range(rng.randint(3, 8))]
            try:
                self.agree("goetia.46.bifrons", "geometry.compute", {"points": points}, {})
                ran += 1
            except WorkRefused:
                continue
        self.assertGreater(ran, 150)

    def test_random_private_text(self):
        rng = random.Random(9)
        parts = ["jo@ex.com", "a@@b.c", "+1 (555) 010-9999", "4111-1111-1111-1111", "10.0.0.1", "::1", "std::dec", "fe80::1", "2026-01-31",
                 "10:20:30", "sk-abcdefghijklmnop12", "AKIAABCDEFGHIJKLMNOP", "token:", "password = ", "(", ")", " ", "\n", ".", ",", "-", "word",
                 "é", "1", "12 345", "a1b2c3d4e5f6a7b8c9d0e1f2", "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----", "\u00a0", "\u2003", "'", "@"]
        for _ in range(4000):
            text = "".join(rng.choice(parts) for _ in range(rng.randint(1, 9)))
            self.agree("goetia.01.bael", "privacy.redact:draft", {}, {"t": text.encode()})
            self.agree("goetia.01.bael", "privacy.scan", {}, {"t": text.encode()})

    def test_random_conversions_units_and_quotes(self):
        rng = random.Random(13)
        cells = ["", "a", "1.0", "x,y", 'q"q', "two\nlines", "=1+1", " pad ", "é", None, True, False, 3, 2.50, -7]
        for _ in range(300):
            fields = rng.sample(["a", "b", "c d", "é"], rng.randint(1, 4))
            rows = [{name: rng.choice(cells) for name in fields} for _ in range(rng.randint(1, 4))]
            made = self.agree("goetia.05.marbas", "convert.format", {}, {"d.json": json.dumps(rows).encode()})
            self.agree("goetia.05.marbas", "convert.format", {}, {"d.csv": made["content"].encode()})
        for start in UNITS:
            for end in UNITS:
                if UNITS[start][0] == UNITS[end][0]:
                    self.agree("goetia.65.andrealphus", "measurement.convert", {"value": Decimal("300.25"), "from_unit": start, "to_unit": end}, {})
        for _ in range(500):
            text = "".join(rng.choice(["a", "b", " ", "\n", "  ", "\t", "."]) for _ in range(12))
            quotation = "".join(rng.choice(["a", "b", " ", "\n"]) for _ in range(3))
            if quotation.strip():
                self.agree("goetia.17.botis", "claim.verify", {"quotation": quotation}, {"t": text.encode()})


if __name__ == "__main__":
    unittest.main()

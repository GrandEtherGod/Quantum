"""The committed diagrams must match the code they describe."""

import importlib.util
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from loom_verath import LoomVerathRuntime

FOLDER = Path(__file__).resolve().parents[1] / "docs" / "diagrams"


@unittest.skipUnless(FOLDER.exists(), "diagrams are not shipped with this copy")
class DiagramTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("diagram_build", FOLDER / "build.py")
        cls.build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.build)

    def test_committed_files_are_current(self):
        for name, text in self.build.build().items():
            with self.subTest(name=name):
                self.assertEqual(text, (FOLDER / name).read_text(encoding="utf-8"), "run: python docs/diagrams/build.py")

    def test_every_diagram_has_a_name_and_description(self):
        files = sorted(FOLDER.glob("*.svg"))
        self.assertEqual(24, len(files))
        for path in files:
            root = ET.fromstring(path.read_text(encoding="utf-8"))
            self.assertTrue(all(root[index].text for index in (0, 1)), path.name)

    def test_the_data_model_shows_the_real_tables(self):
        with tempfile.TemporaryDirectory() as temp:
            runtime = LoomVerathRuntime(temp)
            rows = runtime.database.connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
            self.assertEqual({row[0] for row in rows}, {*self.build.TABLES, *self.build.CORE_TABLES})
            for table, shown in self.build.TABLES.items():
                real = {row[1] for row in runtime.database.connection.execute(f"PRAGMA table_info({table})")}
                self.assertLessEqual({part for line in shown for part in line.split(", ")}, real, table)
            runtime.close()

    def test_the_session_picture_matches_the_transition_table(self):
        from loom_verath.agent_sessions import TRANSITIONS

        # Update docs/diagrams/build.py (session_life) before changing this.
        self.assertEqual({
            "invocation": ("constraint", "held", "terminated"), "held": ("constraint", "refused", "terminated"),
            "constraint": ("task", "terminated"), "task": ("verification", "terminated"), "verification": ("licensed", "terminated"),
            "licensed": (), "refused": (), "terminated": ()}, TRANSITIONS)
        text = (FOLDER / "04-life-of-a-session-light.svg").read_text(encoding="utf-8")
        for state in TRANSITIONS:
            self.assertIn(f">{state.title()}<", text)


if __name__ == "__main__":
    unittest.main()

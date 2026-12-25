"""Collect what the stage needs into one file: data.py OUTPUT"""
import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DIAGRAMS = HERE.parents[1] / "diagrams"
spec = importlib.util.spec_from_file_location("diagram_build", DIAGRAMS / "build.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


def kind(entry_id: str) -> str:
    return "both" if entry_id in build.OFFLINE and entry_id in build.DRAFTING else "offline" if entry_id in build.OFFLINE else "draft"


def load(name: str):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


Path(sys.argv[1]).write_text(json.dumps({
    "script": load("script.json"), "words": load("words.json"), "recording": load("recording.json"),
    "diagrams": {name: make().render("dark") for name, make in build.DIAGRAMS.items()},
    "agents": [{"name": entry["name"], "kind": kind(entry["entry_id"])} for entry in build.AGENTS],
}, ensure_ascii=False), encoding="utf-8")

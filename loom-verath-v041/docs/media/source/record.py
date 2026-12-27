"""Run the commands shown in the videos and save what they really print.

    python docs/media/source/record.py path/to/loom-verath

Writes recording.json next to this file. Each run uses new keys and ids.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROGRAM = str(Path(sys.argv[1]).resolve())
PLAN = {"name": "Due diligence", "steps": [
    {"id": "quotes", "entry_id": "goetia.17.botis", "capability": "claim.verify",
     "inputs": {"quotation": "Revenue rose to 120."}, "files": ["report.txt"]},
    {"id": "sums", "entry_id": "goetia.32.asmoday", "capability": "math.verify", "files": ["sums.csv"], "after": ["quotes"]},
    {"id": "package", "entry_id": "goetia.72.andromalius", "capability": "evidence.package",
     "files": ["report.txt", "sums.csv"], "uses": ["quotes", "sums"]}]}


def main() -> None:
    shots: dict[str, dict] = {}
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp) / "demo"
        folder.mkdir()
        (folder / "report.txt").write_text("Revenue rose to 120.\n", encoding="utf-8")
        (folder / "sums.csv").write_text("id,expression,claimed\nq1,100+20,120\n", encoding="utf-8")
        (folder / "plan.json").write_text(json.dumps(PLAN, indent=2), encoding="utf-8")
        env = {**os.environ, "COLUMNS": "90",
               "LOOM_VERATH_PASSPHRASE": "demo passphrase one", "LOOM_VERATH_RING_PASSPHRASE": "demo passphrase two"}

        def run(name: str, command: str) -> dict:
            result = subprocess.run(["bash", "-c", command.replace("loom-verath", f'"{PROGRAM}"', 1)],
                                    cwd=folder, env=env, capture_output=True, text=True)
            text = (result.stdout + result.stderr).replace(str(folder.resolve()), "~/demo")
            shots[name] = {"command": command, "exit": result.returncode, "output": text.rstrip().split("\n")}
            try:
                return json.loads(result.stdout)
            except json.JSONDecodeError:
                return {}

        keys = "--ring ring.pem --key-dir keys"
        run("help", "loom-verath session --help")
        run("ring", "loom-verath ring-init --key-out ring.pem")
        run("list", "loom-verath registry list")
        run("ratify", f"loom-verath registry ratify goetia.17.botis {keys}")
        run("run", "loom-verath session run goetia.17.botis claim.verify --input '{\"quotation\": \"Revenue rose to 120.\"}' "
            "--file report.txt --key-dir keys")
        run("office", "loom-verath session run goetia.17.botis math.verify --file sums.csv --key-dir keys")
        run("name", "loom-verath registry show goetia.17.botiss")
        run("more", f"loom-verath registry ratify goetia.64.haures goetia.20.purson goetia.32.asmoday goetia.72.andromalius {keys}")
        package = run("package", "loom-verath session run goetia.72.andromalius evidence.package --file report.txt --key-dir keys")
        (folder / "manifest.json").write_text(json.dumps(package["output"]), encoding="utf-8")
        held = run("held", "loom-verath session run goetia.64.haures integrity.check --input '{\"manifest\": \"manifest.json\"}' "
                   "--file report.txt --file manifest.json --key-dir keys")
        run("approve", f"loom-verath session approve {held['session_id']} --ring ring.pem")
        run("resume", f"loom-verath session resume {held['session_id']} --key-dir keys")
        run("plan", "cat plan.json")
        run("team", f"loom-verath team run goetia.20.purson plan.json {keys}")
        run("verify", "loom-verath verify")
        shutil.copytree(folder / ".runtime", folder / "copy")
        database = next(path for path in (folder / "copy").iterdir() if path.suffix in (".db", ".sqlite", ".sqlite3"))
        connection = sqlite3.connect(database)
        connection.execute("UPDATE ledger SET actor='someone else' WHERE seq=10")
        connection.commit()
        connection.close()
        run("tampered", "loom-verath --data-dir copy verify")
    (HERE / "recording.json").write_text(json.dumps(shots, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    for name, shot in shots.items():
        print(name, shot["exit"], len(shot["output"]))


if __name__ == "__main__":
    main()

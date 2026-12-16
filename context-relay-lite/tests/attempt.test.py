#!/usr/bin/env python3
"""The launcher's outcome must survive display filtering and unrelated close logs."""
import json
from pathlib import Path
import runpy
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
supervisor = runpy.run_path(str(root / "relay-supervisor.py"))
relay = str(root / "relay")
with tempfile.TemporaryDirectory(prefix="relay proof ") as sandbox:
    home = Path(sandbox)
    state = home / "state"
    state.mkdir()
    (home / "bin").mkdir()
    (home / "bin/fm-lock.sh").write_text("# wait-release\n")
    log = state / ".relay-close.log"
    log.write_text("relay: closed the outgoing primary pane\n")
    mark = state / "relay-start.first"
    mark.touch()
    command = supervisor["native_command"](home, mark, 123)
    assert "{ " not in command and "wait-release" in command and "abandon" in command, command

    update = supervisor["relay_progress"]
    assert update(mark, "next", begin=True)
    assert "closed the outgoing" not in log.read_text()
    assert update(mark, "next", blocker="consent", launch_exit=1)
    watch = subprocess.run([relay, "--status", home, mark], capture_output=True, text=True)
    assert watch.returncode == 1, watch
    record = json.loads(watch.stdout)
    assert record["attempt"] == mark.name and record["launch_exit"] == 1 and record["blocker"] == "consent"
    assert not record["transferred"] and not record["retired"] and "--watch" in record["watch"]
    # A returning display filter cannot alter the retained launch verdict.
    run = subprocess.run(['bash', '-c', '"$1" --status "$2" "$3" | tail -12 | cut -c1-200',
                          '_', relay, home, mark], capture_output=True)
    assert run.returncode == 0
    assert subprocess.call([relay, "--status", home, mark], stdout=subprocess.DEVNULL) == 1
    assert update(mark, "next", transferred=True, owner=42, blocker="startup")
    state.joinpath(".lock").write_text("42\n")
    assert subprocess.call([relay, "--status", home, mark], stdout=subprocess.DEVNULL) == 75
    assert update(mark, "next", started=True, acknowledged=True, first_stop=True, retired=True, blocker="")
    assert subprocess.call([relay, "--status", home, mark], stdout=subprocess.DEVNULL) == 0
    another = state / "relay-start.next"
    another.touch()
    assert update(another, "other", begin=True)
    assert not update(mark, "next", retired=True)
    assert not update(another, "foreign", transferred=True)
    assert subprocess.call([relay, "--status", home, mark], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL) != 0
    assert update(another, "other", abandoned=True)
    result = subprocess.run([relay, "--status", home, another], capture_output=True, text=True)
    assert result.returncode == 1 and json.loads(result.stdout)["abandoned"]
    print("ok - current relay identity, blocked status, partial transfer and old receipt isolation")

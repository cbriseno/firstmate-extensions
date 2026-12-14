"""Run the primary relay with the real transfer owner and a recording terminal."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


relay = Path(__file__).resolve().parents[1] / "relay"
firstmate = Path(os.environ["FIRSTMATE_ROOT"]).resolve()
with tempfile.TemporaryDirectory(prefix="primary-transfer-") as scratch:
    root = Path(scratch)
    home = root / "relay home"
    state = home / "state"
    state.mkdir(parents=True)
    (home / "bin").symlink_to(firstmate / "bin")
    (root / "claude").symlink_to(shutil.which("bash"))
    terminal = root / "herdr"
    log = root / "calls"
    terminal.write_text(r"""#!/usr/bin/env bash
echo "$1 $2" >> "$CALLS"
case "$1 $2" in
  "pane process-info")
    printf '{"result":{"process_info":{"foreground_processes":[{"pid":%s}]}}}\n' "$(cat "$TARGET/state/.lock")" ;;
  "pane split") echo '{"result":{"pane":{"pane_id":"test-next"}}}' ;;
  "pane run") exit 1 ;; # Stop before any command can run.
  "pane close") exit 0 ;;
  *) exit 2 ;;
esac
""")
    terminal.chmod(0o755)
    env = dict(HOME=str(root), PATH=f"{root}:{os.environ['PATH']}", CALLS=str(log), TARGET=str(home),
               HERDR_PANE_ID="test-outgoing", HERDR_SESSION="test-session", FM_LIVE="0",
               FM_HOME=str(root / "other"), FM_STATE_OVERRIDE=str(root / "other/state"))
    command = ["bash", str(relay), "--launch", str(home), "claude", "-", "-"]
    session = r"""
printf '%s\n' "$$" > "$TARGET/state/.lock"
echo ready
while read -r request; do
  "$@" >/dev/null 2>&1
  echo "exit=$?"
done
"""
    with subprocess.Popen([str(root / "claude"), "-c", session, "_", *command], text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env) as owner:
        try:
            assert owner.stdout.readline().strip() == "ready"
            assert int((state / ".lock").read_text()) == owner.pid
            (state / ".lock-session").write_text("original\n")
            (state / ".wake-queue").write_text("pending\n")
            original = {p: (p.stat().st_ino, p.read_bytes()) for p in state.iterdir()}
            for automatic in ("0", "1"):
                log.write_text("")
                refused = subprocess.run(command, env=dict(env, RELAY_AUTO_LAUNCH=automatic),
                                         capture_output=True, text=True, timeout=15)
                assert "pane split" not in log.read_text(), "detached caller opened a successor"
                assert refused.returncode == 1 and "foreground command" in refused.stderr, refused
                assert set(state.iterdir()) == set(original)
                assert all((p.stat().st_ino, p.read_bytes()) == value for p, value in original.items())
            log.write_text("")
            owner.stdin.write("launch\n")
            owner.stdin.flush()
            assert owner.stdout.readline().strip() == "exit=1"  # The fake terminal refused dispatch.
            assert log.read_text().count("pane split") == 1 and "pane run" in log.read_text(), log.read_text()
            assert not (root / "other").exists()
            # An older transfer implementation rejects the new option with
            # its usage status. Leave both the lock and pending wakes alone.
            (home / "bin").unlink()
            (home / "bin").mkdir()
            for name in ("fm-lock-transfer.sh", "fm-lock-transfer-ack-lib.sh"):
                (home / "bin" / name).touch()
            (home / "bin/fm-lock.sh").write_text("exit 2\n")
            log.write_text("")
            old = subprocess.run(command, env=env, capture_output=True, text=True, timeout=15)
            assert old.returncode == 1 and "update Firstmate" in old.stderr, old
            assert "pane split" not in log.read_text() and not list(state.glob("relay-*"))
            assert all((p.stat().st_ino, p.read_bytes()) == value for p, value in original.items())
        finally:
            owner.terminate()
            owner.wait(timeout=5)
print("ok - detached launches stop before a split and an attached owner can still launch")

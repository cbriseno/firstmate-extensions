"""Run the primary relay with the real transfer owner and a recording terminal."""
import base64
import json
import os
from pathlib import Path
import shutil
import signal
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
    if [ -f "$TARGET/incoming" ]; then
      read -r shell helper pid < "$TARGET/incoming"
      if [ "$4" = test-outgoing ]; then
        shell=$(cat "$TARGET/owner")
        pid=$shell
      fi
      printf '{"result":{"process_info":{"pane_id":"%s","shell_pid":%s,"foreground_processes":[{"pid":%s},{"pid":%s}]}}}\n' "$4" "$shell" "$helper" "$pid"
      exit 0
    fi
    printf '{"result":{"process_info":{"foreground_processes":[{"pid":%s}]}}}\n' "$(cat "$TARGET/helper")" ;;
  "pane list") echo '{"result":{"panes":[{"pane_id":"test-outgoing"},{"pane_id":"test-next"}]}}' ;;
  "pane split") echo '{"result":{"pane":{"pane_id":"test-next"}}}' ;;
  "pane run")
    [ -f "$TARGET/accept" ] || exit 1
    printf '%s' "$4" > "$TARGET/sent"
    [ ! -e "$TARGET/drop" ] || exit 0
    cd "$TARGET" || exit 1
    HERDR_PANE_ID="$3" PATH="$TARGET/fake:$PATH" bash -c "$4" ;;
  "pane read") exit 0 ;;
  "pane close") exit 0 ;;
  *) exit 2 ;;
esac
""")
    terminal.chmod(0o755)
    env = dict(HOME=str(root), PATH=f"{root}:{os.environ['PATH']}", CALLS=str(log), TARGET=str(home),
               HERDR_PANE_ID="test-outgoing", HERDR_SESSION="test-session", FM_LIVE="0",
               FM_HOME=str(root / "other"), FM_STATE_OVERRIDE=str(root / "other/state"),
               FM_BACKEND="herdr", RELAY_WAIT_SECONDS="1", RELAY_DISPATCH_SECONDS="1")
    command = ["bash", str(relay), "--launch", str(home), "claude", "-", "-"]
    session = r"""
printf '%s\n' "$$" > "$TARGET/state/.lock"
sleep 300 &
helper=$!
trap 'kill "$helper" 2>/dev/null || :' EXIT
echo "$helper" > "$TARGET/helper"
echo ready
while read -r request; do
  if [ "$request" = watch ]; then
    RELAY_WAIT_SECONDS=12 bash "$2" --watch "$TARGET" test-next "$TARGET"/state/relay-start.* >"$TARGET/error" 2>&1
  else
    "$@" >/dev/null 2>"$TARGET/error"
  fi
  echo "exit=$?"
  if [ "$request" = retire ]; then
    kill "$helper"
    wait "$helper" || :
    echo gone
  fi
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
            (home / 'accept').touch()
            (home / 'fake').mkdir()
            client = home / 'fake/claude'
            client.write_text('#!/usr/bin/env python3\nimport json, os, sys\n'
                              'with open(os.environ["TARGET"] + "/args", "w") as out: json.dump(sys.argv[1:], out)\n')
            client.chmod(0o755)

            def launch(request="launch"):
                owner.stdin.write(request + "\n")
                owner.stdin.flush()
                assert owner.stdout.readline().strip() == "exit=1", (home / "error").read_text()

            log.write_text("")
            launch("retire")
            assert owner.stdout.readline().strip() == "gone"
            record, = state.glob("relay-launch.*")
            _, _, pid, _ = base64.urlsafe_b64decode(record.suffix[1:] + "===").decode().split("\0")
            assert pid == str(owner.pid), "a temporary foreground child became the outgoing primary"
            sent = (home / "sent").read_text()
            assert len(sent.encode()) < 256 and "Take the firstmate role" not in sent, sent
            received = json.loads((home / "args").read_text())
            assert "--permission-mode" not in received and "--dangerously-skip-permissions" not in received
            assert "fm-lock.sh wait-release" in received[-1] and "close-after-ack" in received[-1]
            launch()
            assert log.read_text().count("pane split") == log.read_text().count("pane run") == 1
            for item in state.glob("relay-*"):
                item.unlink()
            (home / "config").mkdir()
            (home / "config/claude-permission-mode").write_text("auto\n")
            launch()
            received = json.loads((home / "args").read_text())
            assert received[received.index("--permission-mode") + 1] == "auto", received
            for item in state.glob("relay-*"):
                item.unlink()
            (home / "drop").touch()
            log.write_text("")
            launch()
            launch()
            error = (home / "error").read_text()
            assert "did not confirm dispatch" in error and "--watch" in error, error
            assert "pane close" not in log.read_text() and log.read_text().count("pane split") == 1
            for item in state.glob("relay-*"):
                item.unlink()
            assert all((p.stat().st_ino, p.read_bytes()) == value for p, value in original.items())
            print("ok - helper exit, short dispatch, managed permissions and lost dispatch preserve one owner")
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

            # Both panes have helper processes. Only one incoming subtree
            # runs the actual native wait. Exercise the complete lock switch.
            (home / "bin").rename(home / "legacy")
            (home / "bin").symlink_to(firstmate / "bin")
            (home / "drop").unlink()
            (home / "owner").write_text(str(owner.pid))
            launch()
            mark, = state.glob("relay-start.*")
            successor = r"""
sleep 120 &
helper=$!
"$1" -c 'printf started > "$TARGET"/state/relay-start.*; bin/fm-lock.sh wait-release; sleep 30' &
echo "$$ $helper $!"
wait
"""
            incoming_env = dict(env, HERDR_PANE_ID="test-next", FM_HOME=str(home), FM_STATE_OVERRIDE=str(state))
            with subprocess.Popen(["bash", "-c", successor, "_", str(root / "claude")], cwd=home,
                                  env=incoming_env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, start_new_session=True) as incoming:
                try:
                    info = incoming.stdout.readline()
                    (home / "incoming").write_text(info)
                    owner.stdin.write("watch\n")
                    owner.stdin.flush()
                    assert owner.stdout.readline().strip() == "exit=0", (home / "error").read_text()
                    assert (state / ".lock").read_text().strip() == info.split()[-1]
                    assert (state / ".wake-queue").read_text() == "pending\n"
                    assert mark.exists() and "pane close" not in log.read_text()
                finally:
                    os.killpg(incoming.pid, signal.SIGTERM)
                    incoming.wait(timeout=5)
            print("ok - native transfer selects the official wait and retains pending wakes before acknowledgement")
        finally:
            owner.terminate()
            owner.wait(timeout=5)
print("ok - detached launches stop before a split and an attached owner can still launch")

"""Run the primary relay with the real transfer owner and a recording terminal."""
import base64
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import uuid
import runpy
from unittest.mock import patch


relay = Path(__file__).resolve().parents[1] / "relay"
firstmate = Path(os.environ["FIRSTMATE_ROOT"]).resolve()


def wait_for(predicate, log):
    deadline = time.monotonic() + 25
    while not predicate():
        assert time.monotonic() < deadline, log.read_text() if log.exists() else log
        time.sleep(0.05)


# A single foreground wrapper can host two independent clients. Neither
# client can be inferred from the order of Herdr's foreground list.
supervisor = runpy.run_path(str(relay.with_name("relay-supervisor.py")))
select_waiter = supervisor["waiting_foreground"]
tree = {pid: (parent, "") for pid, parent in ((3, 1), (4, 3), (5, 4), (6, 3), (7, 6))}
wait = "bash bin/fm-lock.sh wait-release"
with patch("subprocess.check_output", return_value=f"5 {wait}\n7 {wait}\n"):
    assert select_waiter(firstmate, tree, {3, 4, 6}, time.monotonic() + 5) is None
with patch("subprocess.check_output", return_value=f"5 {wait}\n7 bash other/fm-lock.sh wait-release\n"):
    assert select_waiter(firstmate, tree, {3, 4, 6}, time.monotonic() + 5) == 4

stamp = "Mon Dec 14 12:34:56 2026"
with patch("subprocess.check_output", return_value=f"4 3 S {stamp}    \n3 1 S {stamp}    \n"):
    padded = supervisor["process_table"]()
    assert supervisor["original_process"](padded, 3, 4, stamp + "    "), "macOS padded process time"
    assert not supervisor["original_process"](padded, 3, 4, stamp.replace("56", "57"))
    assert not supervisor["original_process"](padded, 9, 4, stamp)


with tempfile.TemporaryDirectory(prefix="primary-transfer-") as scratch:
    root = Path(scratch)
    home = root / "relay home"
    state = home / "state"
    state.mkdir(parents=True)
    (home / "bin").symlink_to(firstmate / "bin")
    (root / "claude").symlink_to(shutil.which("bash"))
    # Keep actual processes, ancestry and launch records. Reproduce the BSD
    # padding on both the single-PID and the complete table's last field.
    ps = root / "ps"
    ps.write_text("""#!/usr/bin/env python3
import subprocess, sys
args = [""" + repr(shutil.which("ps")) + """, *sys.argv[1:]]
result = subprocess.run(args, stdout=subprocess.PIPE)
data = result.stdout
if any(field.endswith("lstart=") for field in args):
    data = data.replace(b"\\n", b"    \\n")
sys.stdout.buffer.write(data)
sys.exit(result.returncode)
""")
    ps.chmod(0o755)
    terminal = root / "herdr"
    log = root / "calls"
    terminal.write_text(r"""#!/usr/bin/env bash
echo "$1 $2" >> "$CALLS"
case "$1 $2" in
  "pane process-info")
    if [ -f "$TARGET/incoming" ]; then
      read -r shell helper wrapper pid < "$TARGET/incoming"
      if [ "$4" = test-outgoing ]; then
        shell=$(cat "$TARGET/owner")
        pid=$shell
      fi
      printf '{"result":{"process_info":{"pane_id":"%s","shell_pid":%s,"foreground_processes":[{"pid":%s},{"pid":%s},{"pid":%s}]}}}\n' "$4" "$shell" "$helper" "$wrapper" "$pid"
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
  "pane close") echo "$3" >> "$TARGET/closed"; exit 0 ;;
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
            client.write_text('#!/usr/bin/env python3\nimport json, os, sys, subprocess\n'
                              'home = os.environ["TARGET"]\n'
                              'assert os.environ["FM_HOME"] == home\n'
                              'if os.path.exists(home + "/bin/fm-upgrade.sh"):\n'
                              '    result = subprocess.run(["bash", home + "/bin/fm-upgrade.sh", "check"], '
                              'env=dict(os.environ, FM_ROOT_OVERRIDE=home), capture_output=True, text=True)\n'
                              '    with open(home + "/upgrade", "w") as f: print(result.returncode, result.stderr, file=f)\n'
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
            assert (home / "upgrade").read_text().strip() == "0", (home / "upgrade").read_text()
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

            # Herdr can list a helper, Bash and Claude in the same pane.
            # The launcher and Claude are ancestors of one native wait.
            (home / "bin").rename(home / "legacy")
            (home / "bin").mkdir()
            for source in (firstmate / "bin").iterdir():
                if source.name != "fm-session-start.sh":
                    (home / "bin" / source.name).symlink_to(source)
            # Stand in for startup and watcher liveness in this disposable
            # home. The native lock, delivery, ack and detached closer run.
            startup = home / "bin/fm-session-start.sh"
            startup.write_text(r"""#!/usr/bin/env bash
set -e
. bin/fm-wake-lib.sh
test "$(cat state/.lock)" = "$CLIENT_PID"
echo "$CLIENT_PID" > state/.session-start-complete
echo "$CLAUDE_CODE_SESSION_ID" > state/.lock-session
mkdir state/.watch.lock state/.watch-continuity.lock
echo "$WATCH_PID" > state/.watch-continuity.lock/pid
fm_pid_identity "$CLIENT_PID" > state/.watch-continuity.lock/session-identity
echo "$WATCH_PID" > state/.watch.lock/pid
fm_pid_identity "$WATCH_PID" > state/.watch.lock/pid-identity
echo "$FM_HOME" > state/.watch.lock/fm-home
echo "$FM_HOME/bin/fm-watch.sh" > state/.watch.lock/watcher-path
touch state/.last-watcher-beat
""")
            startup.chmod(0o755)
            (home / "drop").unlink()
            (home / "owner").write_text(str(owner.pid))
            (home / "closed").unlink(missing_ok=True)
            subprocess.run(["git", "init", "-q", str(home)], check=True)
            (home / "AGENTS.md").touch()
            queue = state / ".wake-queue"
            now = int(time.time())
            rows = [f"{now}\t{i}\tsignal\tfixture-{i}\tTest notice {i}\n" for i in range(1, 95)]
            queue.write_text("".join(rows[:21]))
            launch()
            mark, = state.glob("relay-start.*")
            record, = state.glob("relay-launch.*")
            command_line = record.read_text().splitlines()[3].removeprefix("command=")
            assert command_line in json.loads((home / "args").read_text())[-1]
            native_session = str(uuid.uuid4())
            transcript = home / f"{native_session}.jsonl"
            transcript.write_text('{"type":"assistant"}\n')
            payload = json.dumps(dict(hook_event_name="Stop", session_id=native_session,
                                      transcript_path=str(transcript)))
            (home / "receiver").write_text("export CLIENT_PID=$$\n" + command_line + r""" || exit 1
SCRIPT_DIR="$FM_HOME/bin"
. bin/fm-wake-lib.sh
. bin/fm-session-lock-lib.sh
. bin/fm-claude-wake-delivery-lib.sh
OWNER_LOCK="$STATE/.claude-autoarm.lock"
NATIVE_SESSION=$CLAUDE_CODE_SESSION_ID
export CLAUDE_PID=$$
sleep 120 &
arm=$!
identity=$(fm_pid_identity "$arm") || exit 97
printf 'epoch=3 owner_pid=%s outcome=arming updated_at=1\n%s\n' "$arm" "$identity" > "$STATE/.claude-autoarm-epoch"
echo announced:downtime:fixture > "$STATE/.watcher-down"
cp "$STATE/.claude-autoarm-epoch" original-claim
stop() { printf '%s\n' "$PAYLOAD" | bin/fm-claude-stop-autoarm.sh 2>"$1"; }
rc=0
stop offered || rc=$?
if [ "$rc" != 2 ]; then echo "first Stop exited $rc without delivering the due batch" >&2; touch failed; exit 2; fi
stop duplicate && [ ! -s duplicate ] && cmp original-claim "$STATE/.claude-autoarm-epoch" || exit 4
touch prepared
while [ ! -f recorded ]; do sleep 0.05; done
stop after-confirm || exit 3
jq -er '.event' "$DELIVERY_RECORD" > event || exit 5
cmp original-claim "$STATE/.claude-autoarm-epoch" || exit 6
touch confirmed
while [ ! -f allow-first-stop ]; do sleep 0.05; done
. bin/fm-primary-wake-lib.sh
. bin/fm-lock-transfer-ack-lib.sh
fm_transfer_record_stop "$STATE" "$CLIENT_PID" "$(fm_pid_identity "$CLIENT_PID")" || exit 8
while :; do sleep 1; done
""")
            successor = r"""
sleep 120 &
helper=$!
export WATCH_PID=$helper
bash -c '"$1" "$TARGET/receiver" 2>"$TARGET/errors" & echo "$!" > "$TARGET/client"; wait' _ "$1" &
wrapper=$!
while [ ! -s "$TARGET/client" ]; do sleep 0.05; done
echo "$$ $helper $wrapper $(cat "$TARGET/client")"
wait
"""
            incoming_env = dict(env, HERDR_PANE_ID="test-next", FM_HOME=str(home), FM_STATE_OVERRIDE=str(state),
                                CLAUDE_CODE_SESSION_ID=native_session, PAYLOAD=payload, FM_DIAGNOSTICS="0",
                                RELAY_CLOSE_WAIT_SECONDS="30", RELAY_WAIT_SECONDS="8")
            with subprocess.Popen(["bash", "-c", successor, "_", str(root / "claude")], cwd=home,
                                  env=incoming_env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, start_new_session=True) as incoming:
                try:
                    info = incoming.stdout.readline()
                    (home / "incoming").write_text(info)
                    wait_for(lambda: mark.read_text() == "started", home / "errors")
                    owner.stdin.write("watch\n")
                    owner.stdin.flush()
                    assert owner.stdout.readline().strip() == "exit=0", (home / "error").read_text()
                    assert (state / ".lock").read_text().strip() == info.split()[-1]
                    progress = json.loads((state / ".relay-status.json").read_text())
                    assert progress["transferred"] and progress["owner"] == int(info.split()[-1])
                    assert not progress["retired"] and progress["attempt"] == mark.name
                    wait_for(lambda: (home / "prepared").exists() or (home / "failed").exists(), home / "errors")
                    assert not (home / "failed").exists(), (home / "errors").read_text()
                    assert queue.read_text() == "".join(rows[:21])
                    assert mark.exists() and "pane close" not in log.read_text()
                    offered = (home / "offered").read_text().removesuffix("\n")
                    assert all(f"Notice {i}\n" in offered for i in range(1, 22))
                    with queue.open("a") as stream:
                        stream.writelines(rows[21:])
                    body = ('<task-notification>\n<summary>Stop hook feedback</summary>\n</task-notification>\n'
                            '<system-reminder>\nStop hook blocking error from command "Stop": '
                            f'watcher ready\n{offered}\n\n</system-reminder>')
                    event = dict(type="user", sessionId=native_session, isSidechain=False, promptSource="system",
                                 turnOrigin="task_notification", origin={"kind":"task-notification","producer":"session-task"},
                                 uuid=str(uuid.uuid4()), parentUuid=str(uuid.uuid4()),
                                 message={"role":"user", "content":body})
                    with transcript.open("a") as stream:
                        stream.write(json.dumps(event) + "\n")
                    (home / "recorded").touch()
                    wait_for((home / "confirmed").exists, home / "errors")
                    assert (home / "event").read_text().strip() == event["uuid"]
                    assert queue.read_text() == "".join(rows[21:])
                    retired = state / f".lock-retired.{owner.pid}"
                    assert retired.read_text().splitlines()[4] == "acknowledged"
                    # Wake acknowledgement alone cannot stand in for the first verified Stop.
                    assert not (home / "closed").exists() and mark.exists()
                    (home / "allow-first-stop").touch()
                    close_log = state / ".relay-close.log"
                    wait_for(lambda: close_log.exists() and "closed the outgoing" in close_log.read_text(), close_log)
                    assert (home / "closed").read_text() == "test-outgoing\n"
                    progress = json.loads((state / ".relay-status.json").read_text())
                    assert all(progress[field] for field in ("transferred","started","acknowledged","first_stop","retired")), progress
                    assert not mark.exists() and not record.exists()
                    assert (state / ".lock").read_text().strip() == info.split()[-1]
                finally:
                    os.killpg(incoming.pid, signal.SIGTERM)
                    incoming.wait(timeout=5)
            print("ok - native transfer selects the official wait, confirms 21 notices, keeps 73 and closes only the outgoing pane")
        finally:
            owner.terminate()
            owner.wait(timeout=5)
print("ok - detached launches stop before a split and an attached owner can still launch")

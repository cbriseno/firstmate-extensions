#!/usr/bin/env python3
"""Exercise supervisor readiness and close with two independent Herdr sessions."""

import base64
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time


RELAY = Path(__file__).resolve().parents[1] / "relay"
WATCH = """import fcntl, os, sys
with open(sys.argv[1], 'w') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    lock.write(f'{os.getpid()}\\nsession-watch\\n')
    lock.flush()
    print('ready', flush=True)
    sys.stdin.read()
"""
HERDR = """import json, os, sys, time
from pathlib import Path

command, target = sys.argv[2:4]
session = (sys.argv[sys.argv.index('--session') + 1] if '--session' in sys.argv
           else os.environ['IMPLICIT_HERDR_SESSION'])
layout = json.loads(os.environ['TEST_PANES'])
if command == 'process-info':
    pane = sys.argv[4]
    if os.environ.get('TEST_QUERY_DELAY'):
        with open(os.environ['TEST_QUERIES'], 'a') as log:
            log.write(pane + '\\n')
        time.sleep(float(os.environ['TEST_QUERY_DELAY']))
    info = dict(pane_id=pane, shell_pid=layout[session][pane])
    print(json.dumps(dict(result=dict(process_info=info))))
elif command == 'close':
    with open(os.environ['TEST_CLOSES'], 'a') as log:
        log.write(f'{session}:{target}\\n')
    sys.exit(int(os.environ.get('TEST_REJECT', '0')))
elif command == 'read' and os.environ.get('TEST_SCREEN'):
    print(Path(os.environ['TEST_SCREEN']).read_text())
"""


def start_watch(stack, path):
    process = stack.enter_context(subprocess.Popen(
        [sys.executable, "-c", WATCH, str(path)], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, text=True,
    ))
    stack.callback(lambda: process.stdin.close() if not process.stdin.closed else None)
    assert process.stdout.readline().strip() == "ready"
    return process


with tempfile.TemporaryDirectory(prefix="supervisor-rearm-") as tmp, ExitStack() as stack:
    scratch = Path(tmp)
    fake = scratch / "herdr"
    fake.write_text(f"#!{sys.executable}\n{HERDR}")
    fake.chmod(0o755)
    closes = scratch / "closes"
    queries = scratch / "queries"
    watchers = {}
    for name in ("pc", "thinkpad"):
        watch_dir = scratch / name / "state/overseer"
        watch_dir.mkdir(parents=True)
        (watch_dir / "session").write_text(f"herdr {name}:w1:p2\n")
        (watch_dir / "handoff.md").write_text("pending event\n")
        watchers[name] = start_watch(stack, watch_dir / "watch.lock")

    layout = {name: {"w1:p1": os.getpid(), "w1:p2": watch.pid}
              for name, watch in watchers.items()}
    for name, other in (("pc", "thinkpad"), ("thinkpad", "pc")):
        house = scratch / name
        supervisor = house / "supervisor"
        state = supervisor / "state"
        state.mkdir(parents=True)
        (supervisor / "firstmate-home").write_text(f"{house}\n")
        handoff = house / "state/overseer/handoff.md"
        history = handoff.with_name("relay-history.md")
        mark = state / "relay-start.rearm"
        identity = base64.urlsafe_b64encode(b"w1:p1\x001\x00-\x00unknown").decode().rstrip("=")
        record = state / f"relay-launch.{identity}"
        env = {**os.environ, "PATH": f"{scratch}:{os.environ['PATH']}",
               "HERDR_PANE_ID": "w1:p1", "HERDR_SESSION": name,
               "FM_HOME": str(house), "FM_STATE_OVERRIDE": str(house / "state"),
               "IMPLICIT_HERDR_SESSION": other, "TEST_PANES": json.dumps(layout),
               "TEST_CLOSES": str(closes), "RELAY_WAIT_SECONDS": "3",
               "LC_ALL": "C", "TZ": "UTC"}
        command = [str(RELAY), "--watch-supervisor", str(supervisor), "w1:p2",
                   str(mark), str(handoff), "-", "gone"]

        def invoke(pid, reject=0, **overrides):
            closes.write_text("")
            mark.touch()
            record.write_text(f"w1:p2\n{mark}\ngone\n")
            readiness = subprocess.run([str(RELAY), "--ready", str(supervisor), str(mark), str(pid)],
                                       env=env, capture_output=True, text=True, timeout=12)
            assert readiness.returncode == 0, readiness
            snapshot = (mark.read_bytes(), record.read_bytes())
            result = subprocess.run(command, env={**env, "TEST_REJECT": str(reject), **overrides},
                                    capture_output=True, text=True, timeout=12)
            if result.returncode:
                assert snapshot == (mark.read_bytes(), record.read_bytes()), result
            return result

        # A matching PID and start time alone cannot authorize a close.
        result = invoke(watchers[other].pid)
        assert result.returncode and not closes.read_text(), (name, "foreign first watch", result)
        assert not history.exists()

        # A live, local first watch must still work with the other session selected implicitly.
        result = invoke(watchers[name].pid)
        assert result.returncode == 0 and closes.read_text() == f"{name}:w1:p1\n", (name, result)
        assert not mark.exists() and not record.exists()
        prior_history = history.read_bytes()

        # The first watcher is gone, but the official lock belongs to the same successor.
        with subprocess.Popen(["sleep", "30"]) as initial:
            mark.touch()
            subprocess.run([str(RELAY), "--ready", str(supervisor), str(mark), str(initial.pid)],
                           env=env, check=True, timeout=12)
            initial.terminate()
        record.write_text(f"w1:p2\n{mark}\ngone\n")
        snapshot = mark.read_bytes(), record.read_bytes()
        closes.write_text("")
        wrong_pane = {**layout, name: {**layout[name], "w1:p2": watchers[other].pid}}
        result = subprocess.run(command, env={**env, "TEST_PANES": json.dumps(wrong_pane)},
                                capture_output=True, text=True, timeout=12)
        assert result.returncode and not closes.read_text(), (name, "foreign rearm", result)
        assert snapshot == (mark.read_bytes(), record.read_bytes())
        result = subprocess.run(command, env={**env, "TEST_REJECT": "19"},
                                capture_output=True, text=True, timeout=12)
        assert result.returncode == 19 and closes.read_text() == f"{name}:w1:p1\n", (name, result)
        assert snapshot == (mark.read_bytes(), record.read_bytes())
        assert history.read_bytes() == prior_history
        assert watchers[name].poll() is None and watchers[other].poll() is None

        pending = handoff.with_name("pending-event")
        pending.write_text("existing notice awaiting acknowledgement\n")
        result = invoke(watchers[name].pid, RELAY_WAIT_SECONDS="1")
        assert result.returncode == 1 and not closes.read_text() and pending.exists(), result
        pending.unlink()  # The native ack owns this transition.
        snapshot = (mark.read_bytes(), record.read_bytes())

        if name == "pc":
            # Each call fits alone, but the pair exceeds the shared four-second window.
            closes.write_text("")
            queries.write_text("")
            start = time.monotonic()
            result = subprocess.run(
                command, capture_output=True, text=True, timeout=9,
                env={**env, "RELAY_WAIT_SECONDS": "4", "TEST_QUERY_DELAY": "2.5",
                     "TEST_QUERIES": str(queries)},
            )
            elapsed = time.monotonic() - start
            print(f"Shared observation window: {elapsed:.3f}s, result {result.returncode}", flush=True)
            assert queries.read_text().splitlines() == ["w1:p2", "w1:p1"]
            assert result.returncode == 1 and elapsed < 5.5 and not closes.read_text(), result
            assert '--watch-supervisor' in result.stderr and str(mark) in result.stderr
            assert snapshot == (mark.read_bytes(), record.read_bytes())
            assert history.read_bytes() == prior_history
            assert watchers[name].poll() is None and watchers[other].poll() is None

        closes.write_text("")
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=12)
        assert result.returncode == 0 and closes.read_text() == f"{name}:w1:p1\n", (name, result)
        assert not mark.exists() and not record.exists()
        assert history.read_text().count(f"PID {watchers[name].pid} confirmed") == 2

        if name == "pc":
            native = Path(os.environ["FIRSTMATE_ROOT"]) / "bin"
            (house / "bin").mkdir()
            for file in ("fm-primary-action.sh", "fm-notify.py", "fm-wake-lib.sh", "fm-path-lib.sh"):
                (house / "bin" / file).symlink_to(native / file)
            (house / "config").mkdir()
            (house / "config/notification-quiet-hours").write_text("23:00-07:00\n")
            delivery = scratch / "delivery"
            (house / "config/notification-command.json").write_text(json.dumps([
                "bash", "-c",
                f'printf "%s\\n" "$2" >> "{delivery}"; echo \'{{"event":"overseer-alert","receipt":"fixture"}}\'',
                "notice",
            ]))
            rendered = (f"FM_HOME={shlex.quote(str(house))} "
                        f"bash {shlex.quote(str(house / 'bin/fm-overseer.sh'))} relay-ready {shlex.quote(str(mark))}")
            record.write_text(f"w1:p2\n{mark}\ngone\n")
            mark.write_text("")
            screen = house / "screen"
            wrapped = "\n    ".join(textwrap.wrap(rendered, width=54))
            screen.write_text(f"Would you like to run the following command?\n\n  $\n    {wrapped}\n\n"
                              "› 1. Yes, proceed (y)\n  3. No, and tell Codex what to do differently (esc)\n")
            blocked = {**env, "FM_NOTIFY_NOW": "02:00", "FM_LANGUAGE": "es-MX", "RELAY_WAIT_SECONDS": "1",
                       "FM_WAKE_QUEUE": str(house / "state/.wake-queue"), "TEST_SCREEN": str(screen)}
            for _ in range(2):
                result = subprocess.run(command, env=blocked, capture_output=True, timeout=10)
                assert result.returncode == 1 and mark.exists(), result
            action = house / "state/primary-actions/relay" / mark.name
            held = (house / "state/notification-held.jsonl").read_text().splitlines()
            assert "Dueño: primario. Plazo vencido" in action.read_text()
            assert len(held) == 1 and not delivery.exists()
            assert f"command={rendered}" in record.read_text().splitlines()
            notice = json.loads(held[0])["text"]
            assert "Autoriza una vez" in notice and "w1:p2" in notice
            for message, limit in ((notice, 240), (action.read_text().strip(), 300)):
                assert len(message.encode()) <= limit and "w1:p2" in message
                if "Fragmento: " in message:
                    head, tail = message.split("Fragmento: ")[1].split("…")
                    assert mark.name in message and rendered.startswith(head) and rendered.endswith(tail)
                else:
                    assert rendered in message
            subprocess.run([sys.executable, str(native / "fm-notify.py"), "--home", str(house), "--flush"],
                           env={**blocked, "FM_NOTIFY_NOW": "07:00"}, check=True, timeout=10)
            assert delivery.read_text().splitlines() == [notice]

            # The backup is an observation about startup, not a consent claim.
            fallback_mark = state / "relay-start.fallback"
            fallback_mark.touch()
            os.utime(fallback_mark, (time.time() - 60, time.time() - 60))
            record.write_text(f"w1:p2\n{fallback_mark}\ngone\n")
            screen.write_text("Starting up. No consent screen.")
            fallback = command[:4] + [str(fallback_mark), *command[5:]]
            result = subprocess.run(fallback, env={**blocked, "FM_NOTIFY_NOW": "12:00"},
                                    capture_output=True, timeout=10)
            assert result.returncode == 1 and fallback_mark.exists(), result
            reminder = delivery.read_text().splitlines()[1]
            assert "Revisa el arranque" in reminder and "Autoriza" not in reminder and fallback_mark.name in reminder

        if name == "thinkpad":
            watchers[name].stdin.close()
            watchers[name].wait(timeout=5)
            native = Path(os.environ["FIRSTMATE_ROOT"]) / "bin"
            # Firstmate retired its overseer role; only an older checkout still arms a native watch.
            if not (native / "fm-overseer-arm.py").is_file():
                print("SKIP: this Firstmate checkout has no native overseer watch to hand off")
                continue
            bin_dir = house / "bin"
            bin_dir.mkdir()
            for file in ("fm-overseer-arm.py", "fm-wake-lib.sh", "fm-path-lib.sh"):
                shutil.copyfile(native / file, bin_dir / file)
            (bin_dir / "fm-overseer-watch.sh").write_text("exec sleep 60\n")
            endpoint = f"herdr {name}:w1:p2"
            for proc_root in ("/proc", str(scratch / "no-proc")):
                with ExitStack() as bound_stack:
                    anchor = bound_stack.enter_context(subprocess.Popen(
                        ["sh", "-c", "read trigger; exec sleep 60"], stdin=subprocess.PIPE,
                    ))
                    bound_stack.callback(anchor.terminate)
                    env["FM_PROC_ROOT_OVERRIDE"] = proc_root
                    fingerprint = ["bash", "-c", '. "$1" && fm_pid_identity "$2"', "bash",
                                   str(bin_dir / "fm-wake-lib.sh"), str(anchor.pid)]
                    bound = subprocess.check_output(fingerprint, env=env, text=True).rstrip("\n")
                    bound_panes = {**layout, name: {**layout[name], "w1:p2": anchor.pid}}
                    mark.touch()
                    watch = bound_stack.enter_context(subprocess.Popen(
                        [sys.executable, str(bin_dir / "fm-overseer-arm.py"), "watch",
                         "--idle-bound", str(anchor.pid), bound, endpoint, endpoint,
                         str(RELAY), "--ready", str(supervisor), str(mark)],
                        env=env, stdout=subprocess.PIPE, text=True, start_new_session=True,
                    ))
                    bound_stack.callback(watch.terminate)
                    assert watch.stdout.readline().strip() == "watch: idle delivery ready"
                    lock = handoff.with_name("watch.lock")
                    snapshot = lock.read_text()
                    assert snapshot.splitlines() == [str(watch.pid), "session-watch", bound]

                    result = invoke(watch.pid, TEST_PANES=json.dumps(bound_panes))
                    assert result.returncode == 0, ("same detached successor", proc_root, result)
                    assert closes.read_text() == f"{name}:w1:p1\n"
                    assert not mark.exists() and not record.exists()
                    assert f"PID {watch.pid} confirmed" in history.read_text()
                    result = invoke(watch.pid, TEST_PANES=json.dumps(wrong_pane), RELAY_WAIT_SECONDS="1")
                    assert result.returncode == 1 and not closes.read_text(), ("foreign binding", result)

                    # Invalidate the fingerprint while keeping the same live PID in the incoming pane.
                    anchor.stdin.close()
                    for _ in range(30):
                        if subprocess.check_output(fingerprint, env=env, text=True).rstrip("\n") != bound:
                            break
                        time.sleep(0.05)
                    else:
                        raise AssertionError("fixture anchor did not exec")
                    result = invoke(watch.pid, TEST_PANES=json.dumps(bound_panes), RELAY_WAIT_SECONDS="1")
                    assert result.returncode == 1 and not closes.read_text(), ("expired binding", result)
                    assert anchor.poll() is None and watch.poll() is None and lock.read_text() == snapshot
print("PASS: legacy and detached supervisor rearm, foreign and expired bindings, shared deadline")

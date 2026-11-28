#!/usr/bin/env python3
"""Verify relay readiness and record the native follow-up for a stalled successor."""

import base64
from contextlib import nullcontext
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time


def remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("supervisor observation window expired")
    return seconds


def process_table(timeout=None):
    output = subprocess.check_output(
        ["ps", "-A", "-o", "pid=,ppid=,stat=,lstart="],
        env={**os.environ, "LC_ALL": "C", "TZ": "UTC"}, text=True, timeout=timeout,
    )
    processes = {}
    for line in output.splitlines():
        pid, parent, status, stamp = line.split(None, 3)
        if not status.startswith("Z"):
            processes[int(pid)] = (int(parent), stamp)
    return processes


def belongs(processes, pid, shell):
    while pid in processes and pid > 1:
        if pid == shell:
            return True
        pid = processes[pid][0]
    return False


def pane_shell(session, pane, deadline):
    result = subprocess.check_output(
        ["herdr", "pane", "process-info", "--pane", pane, "--session", session], text=True,
        timeout=remaining(deadline),
    )
    info = json.loads(result)["result"]["process_info"]
    return int(info["shell_pid"]) if info["pane_id"] == pane else 0


def official_context(mark, handoff):
    pointer = mark.parent.parent / "firstmate-home"
    if not pointer.is_file():
        return None, None, False
    home = Path(pointer.read_text().strip())
    if not home.is_absolute():
        raise ValueError("invalid Firstmate home")
    state = home / "state"
    caller = os.environ.get("FM_HOME")
    owns_overrides = bool(caller and Path(caller).resolve() == home.resolve())
    if owns_overrides:
        state = Path(os.environ.get("FM_STATE_OVERRIDE") or state)
    overseer = state / "overseer"
    if handoff.resolve() == (overseer / "handoff.md").resolve():
        return home, overseer, owns_overrides
    return None, None, False


def watch_owner(state):
    with (state / "watch.lock").open() as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            lines = stream.read().splitlines()
            if len(lines) in (2, 3) and lines[1] == "session-watch" and lines[0].isdecimal():
                return int(lines[0]), lines[2] if len(lines) == 3 else None
    return None


def bound_watch_belongs(home, state, processes, active, identity, incoming_shell, deadline):
    if not identity or active not in processes:
        return False
    command = subprocess.check_output(
        ["ps", "-ww", "-p", str(active), "-o", "command="],
        env={**os.environ, "LC_ALL": "C"}, text=True, timeout=remaining(deadline),
    )
    # The detached watcher retains the anchor and the original Herdr endpoint.
    # Firstmate can move that pane, so validate the anchor against its current shell.
    match = re.fullmatch(r"\S+ (.+?) watch --idle-bound ([0-9]+) "
                         + re.escape(identity) + r" herdr (\S+) herdr \3(?: .*)?", command.strip())
    if not match or Path(match[1]).resolve() != (home / "bin/fm-overseer-arm.py").resolve():
        return False
    anchor = int(match[2])
    if not belongs(processes, anchor, incoming_shell):
        return False
    current = subprocess.check_output(
        ["bash", "-c", '. "$1" && fm_pid_identity "$2"', "bash",
         str(home / "bin/fm-wake-lib.sh"), str(anchor)],
        env={**os.environ, "FM_HOME": str(home), "FM_STATE_OVERRIDE": str(state.parent)},
        text=True, timeout=remaining(deadline),
    )
    return current.rstrip("\n") == identity


def launch_records(mark):
    for record in mark.parent.glob("relay-launch.*"):
        if record.is_file() and record.read_text().splitlines()[1:2] == [str(mark)]:
            yield record


def firstmate(mark, handoff):
    if handoff:
        home, _, owned = official_context(mark, Path(handoff))
    else:
        home = mark.parent.parent
        owned = Path(os.environ.get("FM_HOME") or "/").resolve() == home.resolve()
    if home is None:
        return None, None, None
    state = Path(os.environ.get("FM_STATE_OVERRIDE") or home / "state") if owned else home / "state"
    env = {**os.environ, "FM_HOME": str(home), "FM_STATE_OVERRIDE": str(state)}
    if not owned:
        for key in ("FM_CONFIG_OVERRIDE", "FM_DATA_OVERRIDE", "FM_PROJECTS_OVERRIDE",
                    "FM_LANGUAGE", "FM_WAKE_QUEUE", "FM_WAKE_QUEUE_LOCK"):
            env.pop(key, None)
    return home, state, env


def action(mark, handoff, operation, *description):
    home, state, env = firstmate(mark, handoff)
    if home is None or not (home / "bin/fm-primary-action.sh").is_file():
        return False
    if operation == "resolve" and not (state / "primary-actions/relay" / mark.name).is_file():
        return True
    return subprocess.run(
        ["bash", str(home / "bin/fm-primary-action.sh"), operation, "relay", mark.name, *description],
        env=env, timeout=15,
    ).returncode == 0


def follow_up(marker, pane, handoff):
    mark = Path(marker)
    home, _, env = firstmate(mark, handoff)
    record = next(launch_records(mark), None)
    if home is None or record is None:
        return
    with record.open("r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        if not mark.exists() or not record.exists():
            return
        launch = stream.read().splitlines()
        if launch[:1] != [pane]:
            return
        notice_recorded = "notice-recorded" in launch[3:]
        config = Path(env.get("FM_CONFIG_OVERRIDE") or home / "config")
        language = config / "language"
        spanish = (env.get("FM_LANGUAGE") or (language.read_text() if language.is_file() else "")).lower().startswith("es")
        role = "supervisor" if handoff else ("primario" if spanish else "primary")
        command = f"bin/fm-overseer.sh relay-ready …/{mark.name}" if handoff else f"printf started > state/{mark.name}"
        lock_tool = home / "bin/fm-lock.sh"
        if not handoff and lock_tool.is_file() and "wait-release" in lock_tool.read_text():
            command += " && bin/fm-lock.sh wait-release && FM_SESSION_START_TIMEOUT=600 bin/fm-session-start.sh"
        if spanish:
            proof = "vigía y acuse" if handoff else "candado, vigía y acuse"
            notice = f"Relevo de {role}, panel {pane}. Si se pide, autoriza una vez ({command}). Comprueba {proof}."
            owner = "Dueño: primario. Plazo vencido"
        else:
            notice = (f"{role.capitalize()} relay, pane {pane}. If prompted, allow once ({command}). "
                      f"Verify {'watch and ack' if handoff else 'lock, watch and ack'}.")
            owner = "Owner: primary. Deadline elapsed"
        started = mark.stat().st_size != 0
        detail = notice
        if started:
            detail = (f"Relevo de {role}, panel {pane}. Comprueba {proof} antes de cerrar la saliente." if spanish else
                      f"{role.capitalize()} relay, pane {pane}. Verify readiness before closing the predecessor.")
        if not action(mark, handoff, "open", f"{owner} {datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}. {detail}"):
            return
        if notice_recorded or started or mark.stat().st_size or not (home / "bin/fm-notify.py").is_file():
            return
        now = os.environ.get("FM_NOTIFY_NOW") or datetime.now().strftime("%H:%M")
        quiet = home / "config/notification-quiet-hours"
        if (now >= "23:00" or now < "07:00") and (not quiet.is_file() or quiet.read_text().strip() != "23:00-07:00"):
            print("relay: native action open; configure notification quiet hours (23:00-07:00) to queue the notice", file=sys.stderr)
            return
        result = subprocess.run(
            [sys.executable, str(home / "bin/fm-notify.py"), "--home", str(home),
             "--event", "overseer-alert", "--text", notice],
            env=env, stderr=subprocess.PIPE, text=True, timeout=15,
        )
        print(result.stderr, end="", file=sys.stderr)
        if result.returncode == 0 or "held during quiet hours" in result.stderr:
            stream.write("notice-recorded\n")


def close(session, outgoing, incoming, marker, *supervisor):
    mark = Path(marker)
    record = next(launch_records(mark), None)
    with record.open() if record else nullcontext() as lock:
        if lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 75
        if not mark.exists():
            return 75
        return close_verified(session, outgoing, incoming, mark, *supervisor)


def close_verified(session, outgoing, incoming, mark, *supervisor):
    result = subprocess.run(["herdr", "pane", "close", outgoing, "--session", session])
    if result.returncode:
        return result.returncode
    handoff = ""
    if supervisor:
        handoff, vigilance, outgoing_pid, outgoing_start = supervisor
    if supervisor and outgoing_start != "gone":
        pid = int(outgoing_pid)
        if process_table().get(pid, (None, None))[1] == outgoing_start.strip():
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    if handoff:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with Path(handoff).with_name("relay-history.md").open("a") as history:
            history.write(f"Supervisor relay {now}: {outgoing} -> {incoming}; "
                          f"successor vigilance PID {vigilance} confirmed.\n")
    action(mark, handoff, "resolve")
    for record in launch_records(mark):
        record.unlink()
    mark.unlink()
    return 0


def retire(session, outgoing, incoming, marker, *supervisor):
    return subprocess.call([sys.executable, __file__, "close", session, outgoing, incoming, marker, *supervisor],
                           stdin=subprocess.DEVNULL, start_new_session=True)


def observe_primary(outgoing, incoming, marker, *, deadline):
    mark = Path(marker)
    home, state, env = firstmate(mark, "")
    if mark.read_text().splitlines()[:1] != ["started"]:
        return 75
    owner = (state / ".lock").read_text().strip()
    if (state / ".session-start-complete").read_text().strip() != owner:
        return 75
    if not any(base64.urlsafe_b64decode(record.suffix[1:] + "===").split(b"\0")[:2]
               == [outgoing.encode(), b"0"] and record.read_text().splitlines()[:1] == [incoming]
               for record in launch_records(mark)):
        return 75
    session = os.environ.get("HERDR_SESSION") or "default"
    incoming_shell = pane_shell(session, incoming, deadline)
    outgoing_shell = pane_shell(session, outgoing, deadline)
    processes = process_table(remaining(deadline))
    if (incoming_shell == outgoing_shell or not belongs(processes, int(owner), incoming_shell)
            or not belongs(processes, os.getpid(), outgoing_shell)):
        return 75
    result = subprocess.run(
        ["bash", "-c", """
         . "$1/fm-wake-lib.sh" && . "$1/fm-primary-wake-lib.sh" &&
         identity=$(fm_pid_identity "$2") &&
         fm_primary_continuity_owns "$FM_STATE_OVERRIDE" "$identity" &&
         fm_watcher_healthy "$FM_STATE_OVERRIDE" "$1/fm-watch.sh"
         """, "bash", str(home / "bin"), owner],
        env=env, timeout=remaining(deadline),
    )
    if result.returncode or (state / ".lock").read_text().strip() != owner:
        return 75
    return retire(session, outgoing, incoming, marker)


def observe(outgoing, incoming, marker, handoff, outgoing_pid, outgoing_start, *, deadline):
    mark = Path(marker)
    ready, stamp = mark.read_text().splitlines()
    prefix, pid_text = ready.split()
    if prefix != "watching" or not pid_text.isdecimal() or outgoing == incoming:
        return 75
    datetime.strptime(stamp.strip(), "%a %b %d %H:%M:%S %Y")
    first_pid = int(pid_text)
    home, state, _ = official_context(mark, Path(handoff))
    session = os.environ.get("HERDR_SESSION") or "default"
    if state is not None:
        endpoint = (state / "session").read_text().strip()
        backend, _, target = endpoint.partition(" ")
        full_session, separator, panel = target.partition(":")
        if backend != "herdr" or not separator or not full_session or panel != incoming:
            return 75
        session = full_session
        identity = "\0".join((outgoing, "1", outgoing_pid, "unknown"))
        key = base64.urlsafe_b64encode(identity.encode()).decode().rstrip("=")
        record = mark.parent / f"relay-launch.{key}"
        if record.read_text().splitlines()[:3] != [incoming, marker, outgoing_start]:
            return 75

    incoming_shell = pane_shell(session, incoming, deadline)
    outgoing_shell = pane_shell(session, outgoing, deadline)
    processes = process_table(remaining(deadline))
    if not belongs(processes, os.getpid(), outgoing_shell):
        return 75
    first = processes.get(first_pid)
    owner = watch_owner(state) if state is not None else (first_pid, None)
    if owner is None:
        return 75
    active, bound = owner
    if first is not None and (first[1] != stamp.strip() or first_pid != active):
        return 75
    if bound is not None:
        if not bound_watch_belongs(home, state, processes, active, bound, incoming_shell, deadline):
            return 75
    elif not belongs(processes, active, incoming_shell):
        return 75
    if outgoing_start != "gone":
        old = int(outgoing_pid)
        if (old == active or processes.get(old, (None, None))[1] != outgoing_start.strip()
                or not belongs(processes, old, outgoing_shell)):
            print("relay: outgoing vigilance identity changed; retaining this pane", file=sys.stderr)
            return 2
    if state is not None and (watch_owner(state) != owner
                              or (state / "session").read_text().strip() != endpoint
                              or (state / "pending-event").exists()
                              or any((state / "pending-events").glob("*"))):
        return 75
    remaining(deadline)
    return retire(session, outgoing, incoming, marker, handoff, str(active), outgoing_pid, outgoing_start)


def watch(seconds, *args):
    deadline = time.monotonic() + int(seconds)
    verify = observe_primary if len(args) == 3 else observe
    while time.monotonic() < deadline:
        try:
            result = verify(*args, deadline=deadline)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            result = 75
        if result != 75:
            return result
        time.sleep(max(0, min(1, deadline - time.monotonic())))
    return 75


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[0] == "official-context":
        home, _, owns_overrides = official_context(Path(args[1]), Path(args[2]))
        if home is not None:
            print(home, int(owns_overrides), sep="\n")
        sys.exit(0)
    if args[0] == "close":
        sys.exit(close(*args[1:]))
    if args[0] == "follow-up":
        try:
            follow_up(*args[1:])
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"relay: could not finish native follow-up: {error}", file=sys.stderr)
        sys.exit(0)
    sys.exit(watch(*args))

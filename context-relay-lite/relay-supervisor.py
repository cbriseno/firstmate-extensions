#!/usr/bin/env python3
"""Verify the supervisor's current vigilance and retire only its predecessor."""

import base64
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


def close(session, outgoing, incoming, marker, handoff, vigilance, outgoing_pid, outgoing_start):
    result = subprocess.run(["herdr", "pane", "close", outgoing, "--session", session])
    if result.returncode:
        return result.returncode
    if outgoing_start != "gone":
        pid = int(outgoing_pid)
        if process_table().get(pid, (None, None))[1] == outgoing_start.strip():
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with Path(handoff).with_name("relay-history.md").open("a") as history:
        history.write(f"Supervisor relay {now}: {outgoing} -> {incoming}; "
                      f"successor vigilance PID {vigilance} confirmed.\n")
    mark = Path(marker)
    for record in mark.parent.glob("relay-launch.*"):
        if record.is_file() and record.read_text().splitlines()[1:2] == [marker]:
            record.unlink()
    mark.unlink()
    return 0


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
        if record.read_text().splitlines() != [incoming, marker, outgoing_start]:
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
    if state is not None and (watch_owner(state) != owner or
                              (state / "session").read_text().strip() != endpoint):
        return 75
    remaining(deadline)
    return subprocess.call(
        [sys.executable, __file__, "close", session, outgoing, incoming, marker,
         handoff, str(active), outgoing_pid, outgoing_start],
        stdin=subprocess.DEVNULL, start_new_session=True,
    )


def watch(seconds, *args):
    deadline = time.monotonic() + int(seconds)
    while time.monotonic() < deadline:
        try:
            result = observe(*args, deadline=deadline)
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
    sys.exit(watch(*args))

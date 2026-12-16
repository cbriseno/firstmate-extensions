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
import shlex
import signal
import subprocess
import sys
import tempfile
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
        # BSD ps can pad the final lstart column. Keep the original launch
        # record intact and compare the complete timestamp without padding.
        stamp = stamp.strip()
        if stamp and not status.startswith("Z"):
            processes[int(pid)] = (int(parent), stamp)
    return processes


def belongs(processes, pid, shell):
    while pid in processes and pid > 1:
        if pid == shell:
            return True
        pid = processes[pid][0]
    return False


def pane_processes(session, pane, deadline):
    result = subprocess.check_output(
        ["herdr", "pane", "process-info", "--pane", pane, "--session", session], text=True,
        stderr=subprocess.PIPE, timeout=remaining(deadline),
    )
    info = json.loads(result)["result"]["process_info"]
    if info["pane_id"] != pane:
        raise ValueError("Herdr reading returned a different pane")
    return info


def pane_shell(session, pane, deadline):
    return int(pane_processes(session, pane, deadline)["shell_pid"])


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


def replace_private(path, text):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".relay-event-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def relay_progress(mark, pane, *, begin=False, **updates):
    """Observe one launch. No receipt here ever authorizes pane control."""
    mark = Path(mark)
    state = mark.parent
    if state.name != "state" or not re.fullmatch(r"relay-start\.[A-Za-z0-9_-]+", mark.name):
        return False
    path = state / ".relay-status.json"
    try:
        fd = os.open(state / ".relay-status.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if begin:
                if not mark.is_file() or mark.is_symlink():
                    return False
                data = dict(attempt=mark.name, pane=pane, launch_exit=None, watch_exit=None,
                            transferred=False, started=False, first_stop=False, acknowledged=False,
                            retired=False, abandoned=False, blocker="",
                            watch=shlex.join([str(Path(__file__).with_name("relay")), "--watch",
                                              str(state.parent), pane, str(mark)]))
                # A detached writer on the old inode cannot report a close
                # for the new attempt. Preserve the previous diagnostic.
                old = state / ".relay-close.log"
                if old.is_file() and not old.is_symlink():
                    os.replace(old, state / ".relay-close.previous.log")
                replace_private(old, f"relay: attempt {mark.name} started. No closure confirmed.\n")
            else:
                if path.is_symlink() or not path.is_file():
                    return False
                data = json.loads(path.read_text())
                if data["attempt"] != mark.name or data["pane"] != pane:
                    return False
                if data["retired"] or data["abandoned"]:
                    updates = {k: v for k, v in updates.items() if k in ("launch_exit", "watch_exit")}
                elif data["transferred"] and updates.get("blocker") == "consent":
                    updates.pop("blocker")
            if all(data.get(k) == v for k, v in updates.items()) and not begin:
                return True
            data.update(updates)
            data["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            replace_private(path, json.dumps(data, sort_keys=True) + "\n")
            return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def relay_status(home, marker=None):
    """A masked shell exit and a different attempt's close log prove nothing."""
    state = Path(home) / "state"
    path = state / ".relay-status.json"
    try:
        if not path.is_file() or path.is_symlink():
            raise ValueError()
        data = json.loads(path.read_text())
        if marker is not None and Path(marker) != state / data["attempt"]:
            raise ValueError()
        print(json.dumps(data, sort_keys=True))
        if data["abandoned"] or (not data["transferred"] and
                                 (data["blocker"] or data["launch_exit"] == 1)):
            return 1
        if not data["blocker"] and all(data[k] is True for k in (
                "transferred", "started", "first_stop", "acknowledged", "retired")):
            if (state / ".lock").read_text().strip() == str(data["owner"]):
                return 0
        return 75
    except (OSError, ValueError, KeyError, TypeError):
        print("relay: no matching outcome for that attempt", file=sys.stderr)
        return 1


def native_command(home, marker, predecessor=None):
    # Use the launch's original shell quoting, including for pre-update records.
    def quote(*values):
        return subprocess.check_output(["bash", "-c", 'printf "%q\\n" "$@"', "bash", *map(str, values)],
                                       text=True, timeout=2).splitlines()

    if predecessor is None:
        root, overseer, mark = quote(home, Path(home) / "bin/fm-overseer.sh", marker)
        return f"FM_HOME={root} bash {overseer} relay-ready {mark}"
    root, mark, old, relay = quote(home, marker, predecessor, Path(__file__).parent / "relay")
    lock_tool = Path(home) / "bin/fm-lock.sh"
    # Native wait-release follows the actual lock owner, which can differ
    # from the foreground process. Older homes keep their original wait.
    wait = ("bin/fm-lock.sh wait-release" if lock_tool.is_file() and "wait-release" in lock_tool.read_text() else
            f"while kill -0 {old} 2>/dev/null; do sleep 1; done")
    # After the transfer the outgoing primary may no longer run tools, so the
    # successor closes it. The verified watch needs the successor's native
    # acknowledgement of its pending wakes, which comes after its session start,
    # so a detached closer waits for that proof and closes at once.
    helper, = quote(Path(__file__))
    close = f'python3 {helper} close-after-ack {root} "$HERDR_PANE_ID" {mark} {old}'
    # A lock wait that expires leaves nothing for this pane to do, so it retires
    # the attempt and closes instead of sitting idle.
    if os.environ.get("RELAY_AUTO_LAUNCH") != "1":
        abandon = f'python3 {helper} abandon {root} "$HERDR_PANE_ID" {mark}'
        wait = f"if ! {wait}; then {abandon}; exit 1; fi"
    return (f"(cd {root} && printf started > {mark} && {wait} && "
            f"FM_SESSION_START_TIMEOUT=600 bin/fm-session-start.sh && {close})")


def drained_proof_supported(home):
    try:
        return "--drained" in (Path(home) / "bin/fm-lock.sh").read_text()
    except OSError:
        return False


def predecessor_receipt(mark, predecessor):
    """Find the drain proof and optional native release for this exact attempt."""
    direct = mark.parent / f".lock-retired.{int(predecessor)}"
    matches = []
    for record in [direct, *mark.parent.glob(f"{direct.name}.*")]:
        try:
            if record.is_symlink():
                continue
            fields = record.read_text().splitlines()
        except OSError:
            continue
        if fields[2:3] == [str(mark)]:
            proof = fields[4] if len(fields) > 4 else ""
            receipt = fields[5] if len(fields) > 5 else ""
            matches.append((proof, receipt))
    return matches[0] if len(matches) == 1 else ("", "")


def close_after_ack(home, pane, marker, predecessor):
    """Close the outgoing primary once the successor drained its wakes.

    The proof is line 5 of the predecessor's retirement record, which only the
    successor's wake drain and acknowledgement write. A pending drain is
    still pending. The closer detaches, reads
    that one file each second without starting a process, then runs the same
    verified watch. Its outcome, or the exact command to finish by hand, goes
    to state/.relay-close.log. RELAY_CLOSE_WAIT_SECONDS bounds the wait
    (default 1800).
    """
    mark = Path(marker)
    log = mark.parent / ".relay-close.log"
    watch_args = [str(Path(__file__).parent / "relay"), "--watch", home, pane, marker]
    watch_command = watch_args
    try:
        limit = int(os.environ.get("RELAY_CLOSE_WAIT_SECONDS", "1800"))
    except ValueError:
        limit = 1800
    when = "you acknowledge your pending wakes and complete your first Stop"
    print(f"relay: the outgoing primary pane closes as soon as {when} "
          f"(outcome in {log})", file=sys.stderr)
    sys.stderr.flush()
    # Detaching reparents the closer, so the watch can no longer see that the
    # lock owner started it. Record the owner's identity while that holds.
    vouch = ""
    try:
        owner = int((mark.parent / ".lock").read_text().strip())
        processes = process_table(timeout=5)
        if belongs(processes, os.getpid(), owner):
            vouch = f"{owner} {processes[owner][1]}"
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    # Bind output to the current log inode before detaching. The next launch
    # replaces it, so a late child cannot report success for a new attempt.
    owner_text = (mark.parent / ".lock").read_text().strip() if (mark.parent / ".lock").is_file() else ""
    if vouch and owner_text.isdecimal() and owner_text != str(predecessor) and \
            (mark.parent / ".session-start-complete").is_file() and \
            (mark.parent / ".session-start-complete").read_text().strip() == owner_text:
        relay_progress(mark, pane, transferred=True, owner=int(owner_text), started=True,
                       blocker="acknowledgement")
    out = open(log, "a", encoding="utf-8")
    if os.fork():
        out.close()
        return 0
    os.setsid()
    with out:
        os.dup2(out.fileno(), 1)
        os.dup2(out.fileno(), 2)
    print(f"relay: attempt {mark.name}, successor {pane}, waiting for acknowledgement", flush=True)
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    deadline = time.monotonic() + limit
    while mark.exists() and time.monotonic() < deadline:
        proof, receipt = predecessor_receipt(mark, predecessor)
        watch_command = [*watch_args, "--release-receipt", receipt] if receipt else watch_args
        if proof in ("acknowledged", "empty"):
            relay_progress(mark, pane, acknowledged=True, blocker="first-stop")
            break
        time.sleep(1)
    else:
        if mark.exists():
            print(f"relay: no acknowledgement after {limit}s; the outgoing primary pane is still open; "
                  f"close it with: {shlex.join(watch_command)}", flush=True)
        os._exit(0)
    result = subprocess.run(watch_command, stdin=subprocess.DEVNULL,
                            env={**os.environ, "RELAY_SUCCESSOR_OWNER": vouch})
    if result.returncode:
        print(f"relay: the outgoing primary pane is still open; close it with: {shlex.join(watch_command)}", flush=True)
    else:
        print(f"relay: closed the outgoing primary pane for {mark.name}", flush=True)
    os._exit(0)


def exit_proof(mark):
    return mark.with_name(f"relay-exit.{mark.name[len('relay-start.'):]}")


def dispatch_file(mark):
    return mark.with_name(f"relay-dispatch.{mark.name[len('relay-start.'):]}")


def remove_attempt_files(mark):
    mark.unlink(missing_ok=True)
    exit_proof(mark).unlink(missing_ok=True)
    dispatch_file(mark).unlink(missing_ok=True)
    Path(str(dispatch_file(mark)) + ".ran").unlink(missing_ok=True)


def abandon(home, pane, marker):
    """Retire a failed primary relay and resolve its open action."""
    mark = Path(marker)
    if mark.parent.name != "state" or not mark.name.startswith("relay-start.") or not mark.is_file():
        return 1
    session = os.environ.get("HERDR_SESSION") or "default"
    action(mark, "", "resolve")
    relay_progress(mark, pane, abandoned=True, blocker="startup-timeout")
    for record in list(launch_records(mark)):
        record.unlink(missing_ok=True)
    remove_attempt_files(mark)
    try:
        owner = int((mark.parent / ".lock").read_text().strip())
        holds_lock = belongs(process_table(timeout=5), owner, pane_shell(session, pane, time.monotonic() + 5))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        holds_lock = True
    if holds_lock:
        print("relay: this relay attempt is retired; this pane stays open because its lock "
              "ownership could not be ruled out", file=sys.stderr)
        return 0
    print("relay: the outgoing primary kept the session lock, so this relay attempt is retired and "
          "this pane closes now. Do nothing else: the outgoing primary stays and relays again "
          "when its context needs it.", file=sys.stderr)
    sys.stderr.flush()
    if os.fork():
        return 0
    os.setsid()
    devnull = os.open(os.devnull, os.O_RDWR)
    for stream in (0, 1, 2):
        os.dup2(devnull, stream)
    time.sleep(2)
    subprocess.run(["herdr", "pane", "close", pane, "--session", session], timeout=15)
    os._exit(0)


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


def bounded_notice(summary, command, mark, limit, spanish):
    exact = f"{summary} {command}" if command else ""
    if exact and len(exact.encode()) <= limit:
        return exact
    reference = (f" Marca {mark.name}. Comando en el panel." if spanish else
                 f" Marker {mark.name}. Command in pane.")
    if not command:
        return summary + reference
    prefix = summary + reference + (" Fragmento: " if spanish else " Excerpt: ")
    budget = max(0, limit - len((prefix + "…").encode()))
    command_bytes = command.encode()
    head = command_bytes[:budget // 2].decode(errors="ignore")
    tail = command_bytes[len(command_bytes) - (budget - budget // 2):].decode(errors="ignore")
    return prefix + head + "…" + tail


def pending_command(screen, mark, command):
    # A visible question, its choices, and the proposed command belong to
    # the same dialog. Terminal history and a pane's agent status are not proof.
    _, codex_header, choices = screen.rpartition("Would you like to run the following command?")
    if codex_header and "Yes, proceed" in choices and "No, and tell Codex" in choices:
        proposal = re.search(r"(?ms)^[ \t]*\$[ \t]*(?:\n[ \t]*)?(.+?)(?=\n[ \t]*\n|\n\s*[›>]?[ \t]*1\.|\Z)",
                             choices)
        candidate = proposal.group(1).strip() if proposal else ""
    else:
        _, bash_header, request = screen.rpartition("Bash command")
        proposal, question, choices = request.partition("Do you want to proceed?")
        if not bash_header or not question or "1. Yes" not in choices or "Esc to cancel" not in choices:
            return ""
        sections = re.split(r"(?m)^\s*[─╌]{4,}\s*$", proposal)
        candidate = sections[1].strip() if len(sections) > 2 else ""
    if command:
        folded = r" ?".join(re.escape(line.strip()) for line in candidate.splitlines())
        return command if re.fullmatch(folded, command) else ""
    # A pre-update launch did not save the command. Recover the literal
    # single-line proposal only when it names this attempt's original mark.
    if "\n" not in candidate and mark.name in candidate and ("printf started >" in candidate or " relay-ready " in candidate):
        return candidate
    return ""


def follow_up(mark, pane, handoff, record, reason, command):
    home, _, env = firstmate(mark, handoff)
    with record.open("r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        if not mark.exists() or not record.exists():
            return
        launch = stream.read().splitlines()
        if launch[:1] != [pane]:
            return
        if command and not any(line.startswith("command=") for line in launch[3:]):
            stream.write(f"command={command}\n")
        notice_recorded = "notice-recorded" in launch[3:]
        config = Path(env.get("FM_CONFIG_OVERRIDE") or home / "config")
        language = config / "language"
        spanish = (env.get("FM_LANGUAGE") or (language.read_text() if language.is_file() else "")).lower().startswith("es")
        role = "supervisor" if handoff else ("primario" if spanish else "primary")
        if spanish:
            proof = "vigía y acuse" if handoff else "candado, vigía y acuse"
            step = {"consent": "Autoriza una vez", "fallback": "Revisa el arranque", "readiness": "Verifica el relevo"}[reason]
            message = f"Relevo de {role}, panel {pane}. {step}. Comprueba {proof}."
            owner = "Dueño: primario. Plazo vencido"
        else:
            proof = "watch and ack" if handoff else "lock, watch and ack"
            step = {"consent": "Allow once", "fallback": "Check startup", "readiness": "Verify the handoff"}[reason]
            message = f"{role.capitalize()} relay, pane {pane}. {step}. Verify {proof}."
            owner = "Owner: primary. Deadline elapsed"
        if reason != "readiness" and mark.stat().st_size:
            return
        description = f"{owner} {datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}. {message}"
        if not action(mark, handoff, "open", bounded_notice(description, command, mark, 300, spanish)):
            return
        if notice_recorded or reason == "readiness" or mark.stat().st_size or not (home / "bin/fm-notify.py").is_file():
            return
        now = os.environ.get("FM_NOTIFY_NOW") or datetime.now().strftime("%H:%M")
        quiet = home / "config/notification-quiet-hours"
        if (now >= "23:00" or now < "07:00") and (not quiet.is_file() or quiet.read_text().strip() != "23:00-07:00"):
            print("relay: native action open; configure notification quiet hours (23:00-07:00) to queue the notice", file=sys.stderr)
            return
        result = subprocess.run(
            [sys.executable, str(home / "bin/fm-notify.py"), "--home", str(home),
             "--event", "overseer-alert", "--text", bounded_notice(message, command, mark, 240, spanish)],
            env=env, stderr=subprocess.PIPE, text=True, timeout=15,
        )
        print(result.stderr, end="", file=sys.stderr)
        if result.returncode == 0 or "held during quiet hours" in result.stderr:
            stream.write("notice-recorded\n")


def close(session, outgoing, incoming, marker, role, *proof):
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
        if role == "primary":
            expected = (outgoing, int(proof[0]), proof[1])
            try:
                old_shell = pane_shell(session, outgoing, time.monotonic() + 2)
                if (primary_launch(mark, incoming, outgoing, session=session) != expected
                        or not original_process(process_table(timeout=2), old_shell, *expected[1:])):
                    return 75
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                return 75
            return close_verified(session, outgoing, incoming, mark)
        if role == "supervisor":
            return close_verified(session, outgoing, incoming, mark, *proof)
        return 75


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
    resolved = action(mark, handoff, "resolve")
    if not supervisor:
        relay_progress(mark, incoming, retired=True, blocker="" if resolved else "orphaned-action")
    for record in launch_records(mark):
        record.unlink()
    remove_attempt_files(mark)
    return 0


def retire(session, outgoing, incoming, marker, *proof):
    return subprocess.call([sys.executable, __file__, "close", session, outgoing, incoming, marker, *proof],
                           stdin=subprocess.DEVNULL, start_new_session=True)


def primary_launch(mark, incoming, outgoing=None, *, session=None):
    session = session or os.environ.get("HERDR_SESSION") or "default"
    records = list(launch_records(mark))
    if len(records) != 1:
        return None
    record = records[0]
    try:
        pane, role, pid, stamp = base64.urlsafe_b64decode(record.suffix[1:] + "===").decode().split("\0")
    except ValueError:
        return None
    lines = record.read_text().splitlines()
    # Older attempts lack a session field and still use native pane/process proof.
    sessions = [line for line in lines[3:] if line.startswith("session=")]
    if (pane != incoming and (outgoing is None or pane == outgoing) and role == "0"
            and sessions in ([], [f"session={session}"])
            and pid.isdecimal() and lines[:3] == [incoming, str(mark), stamp]):
        return pane, int(pid), stamp
    return None


def recover_auto(record_path, outgoing):
    """Inspect this outgoing primary's recorded attempt under the launch lock."""
    record = Path(record_path)
    # Serialize action resolution against a concurrent watch opening an action.
    with record.open() as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not record.exists():
            return 0
        return recover_record(record, stream.read().splitlines(), outgoing)


def pane_identity(session, pane):
    shell = pane_shell(session, pane, time.monotonic() + 3)
    return f"{shell} {process_table(timeout=2)[shell][1]}"


def process_identity(value):
    pid, stamp = value.split(maxsplit=1)
    stamp = stamp.strip()
    if int(pid) <= 1 or not stamp:
        raise ValueError("invalid relay process identity")
    return int(pid), stamp


def recorded_processes(lines, prefix):
    return dict(process_identity(line[len(prefix):]) for line in lines if line.startswith(prefix))


def reap_processes(targets):
    """Reap the recorded pane descendants even if closing the pane reparented them."""
    if not targets:
        return True
    for sig, grace in ((signal.SIGTERM, 1), (signal.SIGKILL, 1)):
        processes = process_table(timeout=2)
        for pid, stamp in reversed(list(targets.items())):
            if processes.get(pid, (None, None))[1] == stamp:
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    pass
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            processes = process_table(timeout=2)
            if all(processes.get(pid, (None, None))[1] != stamp for pid, stamp in targets.items()):
                return True
            time.sleep(0.1)
    return False


def recover_record(record, lines, outgoing):
    if len(lines) < 3 or "manual-launch" in lines[3:]:
        return 75
    incoming, marker = lines[:2]
    mark = Path(marker)
    if mark.parent != record.parent or not mark.name.startswith("relay-start."):
        return 75
    launch = primary_launch(mark, incoming, outgoing)
    if mark.is_symlink() or not mark.is_file() or launch is None:
        return 75
    session = os.environ.get("HERDR_SESSION") or "default"
    _, state, _ = firstmate(mark, "")
    owner = int((state / ".lock").read_text().strip())
    automatic = recorded_processes(lines[3:], "auto-shell=")
    # Before the pane birth was recorded, the Stop log proves this was an auto
    # attempt from this lock owner. Legacy manual attempts remain resumable.
    if not automatic and not (mark.parent / f"relay-auto.{owner}.log").is_file():
        return 75
    started = mark.read_text() == "started"
    age = time.time() - mark.stat().st_mtime
    expired = (started and age >= int(os.environ.get("RELAY_WAIT_SECONDS", "30"))
               or bool(automatic) and not started and age >= int(os.environ.get("RELAY_START_SECONDS", "600")))
    if not started and mark.stat().st_size:
        return 75
    outgoing_shell = pane_shell(session, outgoing, time.monotonic() + 3)
    try:
        info = pane_processes(session, incoming, time.monotonic() + 3)
    except subprocess.CalledProcessError as error:
        info = None
        for stream in (error.stdout, error.stderr):
            try:
                if json.loads(stream)["error"]["code"] == "pane_not_found":
                    break
            except (TypeError, ValueError, KeyError):
                continue
        else:
            return 75
    processes = process_table(timeout=2)
    if (not original_process(processes, outgoing_shell, *launch[1:])
            or not belongs(processes, owner, outgoing_shell)
            or not belongs(processes, os.getpid(), owner)):
        return 75
    targets = recorded_processes(lines[3:], "retire-process=")
    shell = int(info["shell_pid"]) if info is not None else next(iter(automatic), 0)
    if info is not None:
        if (shell <= 1 or shell not in processes or belongs(processes, owner, shell)
                or belongs(processes, shell, outgoing_shell)
                or automatic and automatic != {shell: processes[shell][1]}):
            return 75
        if not expired and not targets:
            if started or ("exit-proof" in lines[3:] and not exit_proof(mark).is_file()):
                return 75
            # Older records use a returned shell as evidence of command exit.
            if {int(process["pid"]) for process in info["foreground_processes"]} != {shell}:
                return 75
    if shell in processes and (info is not None or automatic.get(shell) == processes[shell][1]):
        for pid, (_, stamp) in processes.items():
            if belongs(processes, pid, shell):
                targets[pid] = stamp
        # Store the snapshot before closing; a retry can reap a reparented
        # app-server by its original PID and birth time.
        with record.open("a") as output:
            output.writelines(f"retire-process={pid} {stamp}\n" for pid, stamp in targets.items()
                              if f"retire-process={pid} {stamp}" not in lines)
    if any(processes.get(pid, (None, None))[1] == stamp and belongs(processes, pid, outgoing_shell)
           for pid, stamp in targets.items()):
        return 75
    if info is not None and subprocess.run(
            ["herdr", "pane", "close", incoming, "--session", session], timeout=5).returncode:
        return 75
    if not reap_processes(targets):
        return 75
    action(mark, "", "resolve")
    record.unlink(missing_ok=True)
    remove_attempt_files(mark)
    print(f"relay: retired the failed successor in pane {incoming}", file=sys.stderr)
    if started or expired:
        print("retry-next-stop")
    return 0


def original_process(processes, shell, pid, stamp):
    return processes.get(pid, (None, None))[1] == stamp.strip() and belongs(processes, pid, shell)


def waiting_foreground(home, processes, candidates, deadline):
    """Find the nearest foreground ancestor of each official lock wait."""
    waiting = set()
    rows = subprocess.check_output(["ps", "-A", "-ww", "-o", "pid=,command="], text=True, timeout=remaining(deadline))
    for row in rows.splitlines():
        fields = row.split(None, 1)
        if len(fields) != 2 or not fields[1].endswith("fm-lock.sh wait-release"):
            continue
        try:
            argv = shlex.split(fields[1])
        except ValueError:
            continue
        if (len(argv) == 2 or (len(argv) == 3 and Path(argv[0]).name == "bash")) and argv[-2:] in (
                ["bin/fm-lock.sh", "wait-release"], [str(home / "bin/fm-lock.sh"), "wait-release"]):
            # Herdr may list both the launch shell and the harness above the
            # same wait. Resolve each chain independently. Two waiting clients
            # remain ambiguous, and Firstmate still validates the selected PID.
            pid = int(fields[0])
            while pid in processes and pid > 1:
                pid = processes[pid][0]
                if pid in candidates:
                    waiting.add(pid)
                    break
    return waiting.pop() if len(waiting) == 1 else None


TRANSFERRED = object()
TRANSFER_REFUSED = object()


def observe_primary(outgoing, incoming, marker, release_receipt="", *, deadline, allow_transfer=True):
    mark = Path(marker)
    home, state, env = firstmate(mark, "")
    if mark.read_text() != "started":
        return 75
    owner = int((state / ".lock").read_text().strip())
    launch = primary_launch(mark, incoming, outgoing)
    if launch is None:
        return 75
    session = os.environ.get("HERDR_SESSION") or "default"
    incoming_info = pane_processes(session, incoming, deadline)
    incoming_shell = int(incoming_info["shell_pid"])
    outgoing_shell = pane_shell(session, outgoing, deadline)
    processes = process_table(remaining(deadline))
    _, old_pid, old_stamp = launch
    if incoming_shell == outgoing_shell or not original_process(processes, outgoing_shell, old_pid, old_stamp):
        return 75
    transfer_installed = (home / "bin/fm-lock-transfer.sh").is_file()
    ack_installed = (home / "bin/fm-lock-transfer-ack-lib.sh").is_file()
    native_transfer = not release_receipt and transfer_installed and ack_installed
    outgoing_caller = belongs(processes, os.getpid(), outgoing_shell)
    # The detached closer (close-after-ack) carries the lock owner it
    # descended from before it detached.
    vouched = os.environ.get("RELAY_SUCCESSOR_OWNER") == f"{owner} {processes.get(owner, (None, None))[1]}"
    successor_caller = ((native_transfer or release_receipt)
                        and (belongs(processes, os.getpid(), owner) or vouched))
    if not (outgoing_caller or successor_caller):
        return 75
    if allow_transfer and native_transfer and outgoing_caller and belongs(processes, owner, outgoing_shell):
        foreground = {int(row["pid"]) for row in incoming_info.get("foreground_processes", [])}
        candidates = {pid for pid in foreground if pid != incoming_shell and belongs(processes, pid, incoming_shell)}
        if candidates and belongs(processes, os.getpid(), owner):
            candidate = waiting_foreground(home, processes, candidates, deadline)
            if candidate is None:
                return 75
            result = subprocess.run(["bash", str(home / "bin/fm-lock.sh"), "transfer",
                                     str(mark), str(candidate)],
                                    env=env, timeout=30)
            if result.returncode != 0:
                return TRANSFER_REFUSED
            # The command's exit alone is not enough. The registered owner
            # must still be the exact process on the incoming wait chain.
            observed = process_table(timeout=3)
            if ((state / ".lock").read_text().strip() != str(candidate)
                    or not original_process(observed, incoming_shell, candidate, processes[candidate][1])):
                return TRANSFER_REFUSED
            relay_progress(mark, incoming, transferred=True, owner=candidate, blocker="startup")
            return TRANSFERRED
    if (not belongs(processes, owner, incoming_shell)
            or (state / ".session-start-complete").read_text().strip() != str(owner)):
        return 75
    relay_progress(mark, incoming, transferred=True, owner=owner, started=True)
    if native_transfer or release_receipt:
        operation = ["transfer-ack", str(mark), str(owner)]
        if release_receipt:
            operation.extend(("--release-receipt", release_receipt))
        # A receipt for the current attempt must be complete. Older releases
        # that do not recognize the flag return usage (exit 2).
        result = subprocess.run(
            ["bash", str(home / "bin/fm-lock.sh"), *operation, "--drained"],
            env=env, capture_output=True, text=True, timeout=remaining(deadline),
        )
        if result.returncode == 2:
            result = subprocess.run(
                ["bash", str(home / "bin/fm-lock.sh"), *operation],
                env=env, capture_output=True, text=True, timeout=remaining(deadline),
            )
        if result.returncode or result.stdout not in ("acknowledged\n", "empty\n"):
            relay_progress(mark, incoming, blocker="acknowledgement")
            return 75
        relay_progress(mark, incoming, acknowledged=True, blocker="first-stop")
    elif transfer_installed or ack_installed or (state / f".lock-retired.{old_pid}").is_file():
        return 75
    result = subprocess.run(
        ["bash", "-c", """
         . "$1/fm-wake-lib.sh" && . "$1/fm-primary-wake-lib.sh" &&
         identity=$(fm_pid_identity "$2") || exit 1
         if [ -s "$1/fm-lock-transfer-ack-lib.sh" ]; then
           . "$1/fm-lock-transfer-ack-lib.sh" || exit 1
         fi
         if declare -F fm_transfer_stop_matches >/dev/null; then
           fm_transfer_stop_matches "$FM_STATE_OVERRIDE" "$2" "$identity" "$3" || exit 1
           printf 'verified-stop\n'
         fi
         fm_primary_continuity_owns "$FM_STATE_OVERRIDE" "$identity" &&
         fm_watcher_healthy "$FM_STATE_OVERRIDE" "$1/fm-watch.sh"
         """, "bash", str(home / "bin"), str(owner), str(mark)],
        env=env, timeout=remaining(deadline), capture_output=True, text=True,
    )
    if result.returncode or (state / ".lock").read_text().strip() != str(owner):
        return 75
    relay_progress(mark, incoming, first_stop="verified-stop" in result.stdout.splitlines(),
                   blocker="retirement")
    return retire(session, outgoing, incoming, marker, "primary", str(old_pid), old_stamp)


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
    return retire(session, outgoing, incoming, marker, "supervisor",
                  handoff, str(active), outgoing_pid, outgoing_start)


def startup_fallback(now, fallback, start_limit, screen):
    """Defer a due start fallback while the successor's first turn visibly runs.

    Both harnesses show "esc to interrupt" during a turn. A slow model can take
    more than a minute to reach its first command, and treating that as a
    blocked start ended the observation before the successor waited for the
    lock. The deferral never passes RELAY_START_SECONDS.
    """
    if fallback <= now < start_limit and "esc to interrupt" in screen:
        return min(start_limit, now + 15)
    return fallback


def report_lock_wait(mark, state, outgoing, session):
    if mark.read_text().strip() != "started" or not (state / ".lock").is_file():
        return
    owner = int((state / ".lock").read_text().strip())
    shell = pane_shell(session, outgoing, time.monotonic() + 2)
    if belongs(process_table(timeout=2), owner, shell):
        print(f"relay: outgoing pane {outgoing} still holds the session lock (pid {owner}). "
              "Check with bin/fm-lock.sh status. A verified native transfer has not completed. "
              "Keep both panes and the handoff, then retry the same attempt.", file=sys.stderr)


def watch(seconds, *args):
    period = int(seconds)
    deadline = time.monotonic() + period
    verify = observe if len(args) == 6 else observe_primary
    automatic = verify is observe_primary and os.environ.get("RELAY_AUTO_LAUNCH") == "1"
    options_for_verify = {}
    outgoing, pane, marker, *options = args
    mark = Path(marker)
    if verify is observe_primary and primary_launch(mark, pane, outgoing) is None:
        print("relay: marker, destination and outgoing pane do not identify a unique attempt in this session",
              file=sys.stderr)
        return 2
    if verify is observe_primary and not mark.stat().st_size:
        launch = next(launch_records(mark), None)
        if launch and "dispatch-proof" in launch.read_text().splitlines()[3:]:
            receipt = Path(str(dispatch_file(mark)) + ".ran")
            limit = time.monotonic() + max(0, int(os.environ.get("RELAY_DISPATCH_SECONDS", "5")))
            while mark.is_file() and not mark.stat().st_size and not receipt.is_file():
                if time.monotonic() >= limit:
                    print(f"relay: pane {pane} did not confirm dispatch of the private launcher. "
                          "Keep the current primary. If this successor is still at its shell, run "
                          f"bash {shlex.quote(str(dispatch_file(mark)))} there once. Resume observation with:",
                          file=sys.stderr)
                    return 76
                time.sleep(0.1)
            deadline = time.monotonic() + period
    handoff = options[0] if verify is observe else ""
    home, state, _ = firstmate(mark, handoff)
    record = next(launch_records(mark), None) if home and (home / "bin/fm-primary-action.sh").is_file() else None
    command = next((line[8:] for line in record.read_text().splitlines()[3:]
                    if line.startswith("command=")), "") if record else ""
    settling = bool(record and not mark.stat().st_size)
    expected = command
    if settling and not command:
        if handoff:
            expected = native_command(home, mark)
        else:
            identity = base64.urlsafe_b64decode(record.suffix[1:] + "===")
            predecessor = identity.decode().split("\0")[2:3]
            if predecessor:
                expected = native_command(home, mark, predecessor[0])
    fallback = time.monotonic() + max(0, 60 - (time.time() - mark.stat().st_mtime)) if settling else deadline
    start_limit = time.monotonic() + max(0, int(os.environ.get("RELAY_START_SECONDS", "600"))
                                         - (time.time() - mark.stat().st_mtime))
    session = os.environ.get("HERDR_SESSION") or "default"
    while mark.exists():
        if verify is observe_primary and exit_proof(mark).is_file() and not mark.stat().st_size:
            print(f"relay: the launcher in pane {pane} exited before the official lock wait. "
                  "The outgoing primary stays. Inspect that pane and resume with:", file=sys.stderr)
            return 76
        if settling and mark.stat().st_size:
            settling = False
            deadline = max(deadline, time.monotonic() + period)
        try:
            result = verify(*args, deadline=max(deadline, fallback) if settling else deadline, **options_for_verify)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            result = 75
        if result is TRANSFERRED:
            # The successor owns the lock now and closes this pane itself once it
            # has drained its wakes (close-after-ack): nothing is left here.
            print(f"relay: the session lock passed to the successor in pane {pane}. You are no longer "
                  "the primary: stop now. The successor closes this pane once it has drained "
                  "its pending wakes.", file=sys.stderr)
            return 0
        if result is TRANSFER_REFUSED:
            if automatic:
                options_for_verify["allow_transfer"] = False
            else:
                deadline = time.monotonic()
            result = 75
        if result != 75:
            return result
        if settling:
            try:
                screen = subprocess.check_output(
                    ["herdr", "pane", "read", pane, "--source", "visible", "--session", session],
                    text=True, timeout=2,
                )
            except (OSError, subprocess.SubprocessError):
                screen = ""
            observed = pending_command(screen, mark, expected)
            if not observed and not command:
                observed = pending_command(screen, mark, "")
            if not observed:
                fallback = startup_fallback(time.monotonic(), fallback, start_limit, screen)
            if observed or time.monotonic() >= fallback:
                if verify is observe_primary:
                    relay_progress(mark, pane, blocker="consent" if observed else "startup")
                follow_up(mark, pane, handoff, record, "consent" if observed else "fallback", observed or command)
                if mark.exists() and mark.stat().st_size:
                    continue
                break
        elif time.monotonic() >= deadline:
            if record and not automatic:
                follow_up(mark, pane, handoff, record, "readiness", command)
            if verify is observe_primary and not automatic:
                report_lock_wait(mark, state, outgoing, session)
            break
        time.sleep(max(0, min(1, (fallback if settling else deadline) - time.monotonic())))
    return 75


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[0] == "status" and len(args) in (2, 3):
        sys.exit(relay_status(*args[1:]))
    if args[0] == "begin" and len(args) == 3:
        sys.exit(0 if relay_progress(args[1], args[2], begin=True) else 1)
    if args[0] == "outcome" and len(args) == 5:
        mark, pane, operation, code = args[1:]
        key = "launch_exit" if operation == "--launch" else "watch_exit"
        sys.exit(0 if relay_progress(mark, pane, **{key: int(code)}) else 1)
    if args[0] == "native-command":
        print(native_command(*args[1:]))
        sys.exit(0)
    if args[0] == "official-context":
        home, _, owns_overrides = official_context(Path(args[1]), Path(args[2]))
        if home is not None:
            print(home, int(owns_overrides), sep="\n")
        sys.exit(0)
    if args[0] == "primary-outgoing":
        launch = primary_launch(Path(args[1]), args[2])
        if launch is None:
            print("relay: no unique primary launch for this successor", file=sys.stderr)
            sys.exit(2)
        print(launch[0])
        sys.exit(0)
    if args[0] == "close":
        sys.exit(close(*args[1:]))
    if args[0] == "close-after-ack":
        sys.exit(close_after_ack(*args[1:]))
    if args[0] == "abandon":
        sys.exit(abandon(*args[1:]))
    try:
        if args[0] == "pane-identity":
            print(pane_identity(*args[1:]))
            sys.exit(0)
        if args[0] == "recover-auto":
            sys.exit(recover_auto(*args[1:]))
        sys.exit(watch(*args))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"relay: could not finish observation: {error}", file=sys.stderr)
        sys.exit(75)

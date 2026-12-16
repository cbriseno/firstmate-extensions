#!/usr/bin/env python3
"""relay-check threshold for Claude and Codex transcripts; relay pane steps with a fake herdr."""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

here = Path(__file__).resolve().parents[1]
claude_row = {'type': 'assistant', 'message': {'usage': {
    'input_tokens': 10, 'cache_creation_input_tokens': 100, 'cache_read_input_tokens': 290000}}}
codex_row = {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
    'last_token_usage': {'input_tokens': 290110}}}}
with tempfile.TemporaryDirectory(prefix='relay-test-') as temporary:
    home = Path(temporary)
    (home / 'config').mkdir()
    env = {key: value for key, value in os.environ.items() if key != 'FM_TASK_ID'}

    def check(row, threshold, **extra):
        (home / 'config/relay-lite.json').write_text(json.dumps({'threshold_tokens': threshold}))
        transcript = home / 'session.jsonl'
        transcript.write_text('{"type":"user"}\n' + json.dumps(row) + '\n')
        payload = {'transcript_path': str(transcript), 'cwd': str(home), 'stop_hook_active': False, **extra}
        return subprocess.run([sys.executable, str(here / 'relay-check'), str(home)], input=json.dumps(payload),
                              env=env, capture_output=True, text=True, timeout=10)

    for row in (claude_row, codex_row):
        result = check(row, 290000)
        assert result.returncode == 2 and 'relay now' in result.stderr, result
        assert check(row, 300000).returncode == 0, 'below threshold'
        assert check(row, 0).returncode == 0, 'threshold 0 is off'
        assert check(row, 290000, stop_hook_active=True).returncode == 0, 'never block twice in a row'
        assert check(row, 290000, cwd='/').returncode == 0, 'only the primary in its home'

    # On 10 Dec a Claude primary whose shell had moved into <home>/state passed
    # 970K tokens while this hook saw another directory at every Stop.
    (home / 'state').mkdir(exist_ok=True)
    (home / 'state/.lock').write_text(f'{os.getpid()}\n')
    result = check(claude_row, 290000, cwd=str(home / 'state'))
    assert result.returncode == 2 and 'relay now' in result.stderr, 'the lock owner relays from any directory'
    (home / 'state/.lock').write_text('1\n')
    assert check(claude_row, 290000, cwd=str(home / 'state')).returncode == 0, 'another session stays silent'
    (home / 'state/.lock').unlink()
    (home / 'state/.relay-due').unlink()

    # --auto: the Stop hook relays the primary itself, only from inside the lock owner's
    # process tree, and reports an unfinished attempt instead of repeating it.
    auto_dir = home / 'auto-bin'
    auto_dir.mkdir()
    shutil.copy(here / 'relay-check', auto_dir / 'relay-check')
    calls = home / 'relay-calls'
    (auto_dir / 'relay').write_text('#!/bin/sh\nif [ "$1" = --recover-auto ]; then\n'
                                    '  [ ! -e "$RELAY_CALLS.failed" ] && exit 0; exit 75\nfi\n'
                                    'printf "%s|%s\\n" "$*" "$RELAY_START_SECONDS" >> "$RELAY_CALLS"\n'
                                    'printf "%s\\n" "${CODEX_THREAD_ID:-absent}" > "$RELAY_CALLS.thread"\n'
                                    '[ "$RELAY_EXIT" = 0 ] || touch "$RELAY_CALLS.failed"\n'
                                    'echo "relay output $RELAY_EXIT"\nexit "$RELAY_EXIT"\n')
    (auto_dir / 'relay').chmod(0o755)
    (home / 'state').mkdir(exist_ok=True)
    (home / 'config/relay-lite.json').write_text(json.dumps({'threshold_tokens': 290000}))
    transcript = home / 'session.jsonl'
    transcript.write_text(json.dumps({'type': 'turn_context', 'payload': {'model': 'gpt-test'}}) + '\n'
                          + json.dumps(codex_row) + '\n')
    def auto(owner, exit_code, *, pane='w1:p2', native=None, inherited=None):
        (home / 'state/.lock').write_text(f'{owner}\n')
        auto_env = {**env, 'RELAY_CALLS': str(calls), 'RELAY_EXIT': str(exit_code)}
        auto_env.pop('HERDR_PANE_ID', None)
        if pane:
            auto_env['HERDR_PANE_ID'] = pane
        payload = {'transcript_path': str(transcript), 'cwd': str(home), 'stop_hook_active': False}
        for name in ('CODEX_THREAD_ID', 'FM_CODEX_NATIVE_ENDPOINT'):
            auto_env.pop(name, None)
        if native is not None:
            auto_env['FM_CODEX_NATIVE_ENDPOINT'] = 'unix:///test.sock'
            payload.update(hook_event_name='Stop', session_id=native)
        if inherited is not None:
            auto_env['CODEX_THREAD_ID'] = inherited
        return subprocess.run([sys.executable, str(auto_dir / 'relay-check'), '--auto', '300', str(home)],
                              input=json.dumps(payload), env=auto_env, capture_output=True, text=True, timeout=30)
    native_id = '44444444-eeee-4000-8000-202612150001'
    thread_file = Path(str(calls) + '.thread')
    assert auto(os.getpid(), 0, native=native_id).returncode == 0
    assert thread_file.read_text().strip() == native_id, 'Stop lost its native thread before relay'
    calls.unlink()
    thread_file.unlink()
    assert auto(os.getpid(), 0, native=native_id, inherited='another').returncode == 2
    assert not calls.exists() and not thread_file.exists(), 'a conflicting thread reached launch'
    assert auto(os.getpid(), 0, native='malformed\nvalue').returncode == 2
    assert not calls.exists() and not thread_file.exists(), 'an invalid thread reached launch'
    result = auto(os.getpid(), 0)
    assert thread_file.read_text().strip() == 'absent'
    assert result.returncode == 0, result
    assert calls.read_text() == f'--launch {home} codex gpt-test -|180\n', calls.read_text()
    # The real launcher must accept the form relay-check sends: on 9 Dec a
    # launcher that required --launch rejected every automatic relay.
    contract_env = {k: v for k, v in env.items() if k != 'HERDR_PANE_ID'}
    contract = subprocess.run(['bash', str(here / 'relay'), *calls.read_text().split('|')[0].split()],
                              env=contract_env, capture_output=True, text=True, timeout=10)
    assert 'relay must run inside a Herdr pane' in contract.stderr, contract
    result = auto(os.getpid(), 1)
    assert result.returncode == 2 and 'exited 1' in result.stderr and 'relay output 1' in result.stderr, result
    assert (home / f'state/relay-auto.{os.getpid()}.log').is_file(), 'an unfinished attempt left no record'
    result = auto(os.getpid(), 0)
    assert result.returncode == 2 and 'did not finish' in result.stderr, result
    assert len(calls.read_text().splitlines()) == 2, 'an unfinished relay was attempted again'
    calls.with_suffix('.failed').unlink()
    (home / f'state/relay-auto.{os.getpid()}.log').unlink()
    stranger = subprocess.Popen(['sleep', '30'])
    try:
        result = auto(stranger.pid, 0)
    finally:
        stranger.kill()
        stranger.wait()
    assert result.returncode == 0 and result.stderr == '', 'a session that does not own the lock relayed or spoke'
    result = auto(os.getpid(), 0, pane='')
    assert result.returncode == 2 and 'relay now' in result.stderr, 'outside Herdr the model is asked instead'
    assert len(calls.read_text().splitlines()) == 2, result
    # Without --auto the model is asked, and the due relay is marked for the lock
    # owner only, so Firstmate's tool-call reminder can put it first.
    (home / 'state/.relay-due').unlink(missing_ok=True)
    (home / 'state/.lock').write_text(f'{os.getpid()}\n')
    payload = {'transcript_path': str(transcript), 'cwd': str(home), 'stop_hook_active': False}
    asked = subprocess.run([sys.executable, str(auto_dir / 'relay-check'), str(home)], input=json.dumps(payload),
                           env=env, capture_output=True, text=True, timeout=30)
    assert asked.returncode == 2 and 'before any pending notice' in asked.stderr, asked
    assert (home / 'state/.relay-due').read_text().split('\n')[0] == str(os.getpid()), 'the due relay was not marked'
    (home / 'state/.relay-due').unlink()
    stranger = subprocess.Popen(['sleep', '30'])
    try:
        (home / 'state/.lock').write_text(f'{stranger.pid}\n')
        subprocess.run([sys.executable, str(auto_dir / 'relay-check'), str(home)], input=json.dumps(payload),
                       env=env, capture_output=True, text=True, timeout=30)
    finally:
        stranger.kill()
        stranger.wait()
    assert not (home / 'state/.relay-due').exists(), 'a session that does not own the lock marked a relay'
    calls.unlink()
    (home / 'state/.lock').unlink()

    # Exercise each independent axis through the hook, with no inferred window.
    transcript = home / 'session.jsonl'
    config = home / 'config/relay-lite.json'
    def matrix_check(role, row, settings, prefix=(), flags=(), **extra):
        config.write_text(json.dumps({'thresholds': settings}))
        transcript.write_text(''.join(json.dumps(item) + '\n' for item in (*prefix, row)))
        payload = {'transcript_path': str(transcript), 'cwd': str(home), **extra}
        test_env = env.copy()
        if role == 'worker':
            test_env['FM_TASK_ID'] = 'example'
        return subprocess.run([sys.executable, str(here / 'relay-check'), *flags, str(home)],
                              input=json.dumps(payload), env=test_env, capture_output=True, text=True, timeout=10)

    def reached(role, *args, **kwargs):
        """True when the limit is reached: hook exit 2 for primary; --json state for a worker."""
        if role == 'worker':
            hook = matrix_check(role, *args, **kwargs)
            assert hook.returncode == 0 and hook.stdout == '' and hook.stderr == '', hook
            result = matrix_check(role, *args, flags=('--json',), **kwargs)
            assert result.returncode == 0, result
            return json.loads(result.stdout)['state'] == 'reached'
        return matrix_check(role, *args, **kwargs).returncode == 2

    rows = {'codex': {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
        'last_token_usage': {'input_tokens': 75}, 'model_context_window': 100}}},
        'claude': {'type': 'assistant', 'message': {'model': 'claude-test', 'usage': {'input_tokens': 75}}}}
    for role in ('primary', 'worker'):
        for harness in ('codex', 'claude'):
            for axis in ('tokens', 'percent'):
                settings = {r: {h: {'tokens': 0, 'percent': 0} for h in rows} for r in ('primary', 'worker')}
                settings[role][harness][axis] = 70
                result = matrix_check(role, rows[harness], settings)
                extra = {}
                if harness == 'claude' and axis == 'percent':
                    assert not reached(role, rows[harness], settings)  # no window in transcript
                    assert not reached(role, rows[harness], settings,
                                       context_window={'model': 'other', 'tokens': 100})
                    extra = {'context_window': {'model': 'claude-test', 'tokens': 100}}
                assert reached(role, rows[harness], settings, **extra), (role, harness, axis)
                other = 'worker' if role == 'primary' else 'primary'
                assert not reached(other, rows[harness], settings)
    settings = {'primary': {'codex': {'percent': 70, 'tokens': 0}}}
    # Native statusline evidence binds a measured window to this transcript/model.
    native = {'session_id': 'real-session', 'transcript_path': str(transcript),
              'model': {'id': 'claude-test'},
              'context_window': {'context_window_size': 100, 'used_percentage': 75}}
    limits = {'worker': {'claude': {'tokens': 0, 'percent': 0,
              'models': {'claude-test': {'tokens': 70}, 'different': {'tokens': 90}}}}}
    assert reached('worker', rows['claude'], limits, statusline=native)
    limits['worker']['claude']['models']['claude-test'] = {'percent': 70}
    assert reached('worker', rows['claude'], limits, statusline=native)
    for altered in ({'model': {'id': 'other'}}, {'transcript_path': '/other'}, {'session_id': None}):
        assert not reached('worker', rows['claude'], limits, statusline={**native, **altered})
    unknown = {'type': 'assistant', 'message': {'model': 'uncalibrated', 'usage': {'input_tokens': 75}}}
    assert not reached('worker', unknown, limits, statusline=native)
    assert matrix_check('primary', rows['claude'], limits, statusline=native).returncode == 0
    absent = {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
        'last_token_usage': {'input_tokens': 75}}}}
    assert matrix_check('primary', absent, settings).returncode == 0
    changed = {'type': 'turn_context', 'payload': {'model': 'new'}}
    # A model change after a measurement invalidates both the usage and window.
    transcript.write_text('\n'.join(map(json.dumps, [
        {'type': 'turn_context', 'payload': {'model': 'old'}}, rows['codex'], changed])) + '\n')
    config.write_text(json.dumps({'thresholds': settings}))
    result = subprocess.run([sys.executable, str(here / 'relay-check'), str(home)],
                            input=json.dumps({'transcript_path': str(transcript), 'cwd': str(home)}),
                            env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    # A tail may omit the old model record; do not reuse that unbound window.
    transcript.write_text('\n'.join(map(json.dumps, [rows['codex'], changed])) + '\n')
    result = subprocess.run([sys.executable, str(here / 'relay-check'), str(home)],
                            input=json.dumps({'transcript_path': str(transcript), 'cwd': str(home)}),
                            env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr

    # A harness that compacts below the configured limit never reaches it: a
    # compacted chat relays at its next turn end, and the observed compaction
    # point lowers the limit for later chats of that model. Off stays off.
    state = home / 'state'
    state.mkdir(exist_ok=True)
    learned = state / 'relay-lite-compaction.json'
    learned.unlink(missing_ok=True)
    context = {'type': 'turn_context', 'payload': {'model': 'small'}}
    def usage(tokens):
        return {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
            'last_token_usage': {'input_tokens': tokens}, 'model_context_window': 1000}}}
    compacted = {'type': 'compacted', 'payload': {}}
    limits = {'worker': {'codex': {'tokens': 400, 'percent': 0}}}
    assert reached('worker', usage(60), limits, prefix=(context, usage(250), compacted, context))
    assert json.loads(learned.read_text()) == {'codex:small@1000': 250}
    assert reached('worker', usage(230), limits, prefix=(context,))  # 90% of 250
    assert not reached('worker', usage(220), limits, prefix=(context,))
    # A chat with a larger window compacts later: neither that point nor one
    # recorded without a window lowers its limit.
    def wide(tokens):
        return {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
            'last_token_usage': {'input_tokens': tokens}, 'model_context_window': 4000}}}
    assert not reached('worker', wide(300), limits, prefix=(context,))
    learned.write_text(json.dumps({'codex:small@1000': 250, 'codex:small': 250}))
    assert not reached('worker', wide(300), limits, prefix=(context,))
    assert reached('worker', wide(400), limits, prefix=(context,))
    other = {'type': 'turn_context', 'payload': {'model': 'large'}}
    assert not reached('worker', usage(300), limits, prefix=(other,))
    off = {'worker': {'codex': {'tokens': 0, 'percent': 0}}}
    assert not reached('worker', usage(60), off, prefix=(context, usage(250), compacted, context))
    claude_compacted = {'type': 'system', 'subtype': 'compact_boundary', 'compactMetadata': {'preTokens': 500}}
    claude_limits = {'worker': {'claude': {'tokens': 900, 'percent': 0}}}
    assert reached('worker', rows['claude'], claude_limits, prefix=(claude_compacted,))

    # Migration preserves current activation, archives legacy data and is repeatable.
    legacy_json = {'relay_policy': {'claude': {'compactions': 2, 'min_context_percent': 80}}}
    legacy_text = 'codex: compactaciones:4\nclaude: umbral:400000\n'
    config.write_text(json.dumps({'threshold_tokens': 250000, 'enabled': True}))
    (home / 'config/context-relay.json').write_text(json.dumps(legacy_json))
    (home / 'config/umbrales-relevo').write_text(legacy_text)
    migrate = [sys.executable, str(here / 'relay-migrate'), str(home)]
    subprocess.run(migrate, check=True, capture_output=True, text=True, timeout=10)
    migrated = json.loads(config.read_text())
    assert 'tokens' not in migrated['thresholds']['primary']['codex']
    assert 'tokens' not in migrated['thresholds']['primary']['claude']
    assert migrated['threshold_tokens'] == 250000
    assert migrated['thresholds']['worker']['codex']['tokens'] == 0
    assert migrated['thresholds']['worker']['claude']['percent'] == 0
    assert migrated['legacy'] == {'context-relay.json': legacy_json, 'umbrales-relevo': legacy_text}
    assert json.loads((home / 'config/relay-lite.json.before-migration').read_text())['threshold_tokens'] == 250000
    subprocess.run(migrate, check=True, capture_output=True, text=True, timeout=10)
    assert json.loads(config.read_text()) == migrated
    assert (home / 'config/umbrales-relevo').read_text() == legacy_text
    # Existing scalar editor remains effective after migration until explicitly overridden.
    migrated['threshold_tokens'] = 70
    config.write_text(json.dumps(migrated))
    transcript.write_text(json.dumps(rows['codex']) + '\n')
    live = subprocess.run([sys.executable, str(here / 'relay-check'), str(home)],
                          input=json.dumps({'transcript_path': str(transcript), 'cwd': str(home)}),
                          env=env, capture_output=True, text=True, timeout=10)
    assert live.returncode == 2, live.stderr
    migrated['threshold_tokens'] = 250000
    config.write_text(json.dumps(migrated))
    result = subprocess.run([sys.executable, str(here / 'relay-check'), '--json', str(home)],
                            input=json.dumps({'transcript_path': str(transcript), 'cwd': str(home)}),
                            env=env, capture_output=True, text=True, timeout=10)
    diagnostic = json.loads(result.stdout)
    assert diagnostic['schema'] == 'relay-lite.check.v1' and diagnostic['state'] in ('below', 'unknown')

    # Rendered text captured from Claude 2.1.325 and Codex 0.169.0 on
    # 2026-11-14 in an isolated Herdr session; workspace paths normalized.
    log = home / 'herdr.log'
    fake = home / 'bin'
    fake.mkdir()
    # Model macOS: no flock and no readable Linux procfs; ps supplies lstart.
    (fake / 'flock').write_text('#!/bin/sh\nexit 127\n')
    (fake / 'flock').chmod(0o755)
    (fake / 'ps').write_text(f'#!/bin/sh\n[ "$1" != -A ] || exec {shutil.which("ps")} "$@"\nprintf "%s\\n" "$FAKE_START"\n')
    (fake / 'ps').chmod(0o755)
    (fake / 'sitecustomize.py').write_text("""import pathlib
original = pathlib.Path.read_text
def read_text(path, *args, **kwargs):
    if str(path).startswith('/proc/'):
        raise OSError('procfs unavailable')
    return original(path, *args, **kwargs)
pathlib.Path.read_text = read_text
""")
    (fake / 'herdr').write_text('''#!/usr/bin/env python3
import json, os, shlex, sys
from pathlib import Path
if sys.argv[2] == 'run' and sys.argv[4].startswith('bash '):
    # This terminal records a delivered command without opening a real client.
    dispatch = Path(shlex.split(sys.argv[4])[1])
    assert dispatch.name.startswith('relay-dispatch.') and dispatch.stat().st_mode & 0o777 == 0o600
    sys.argv[4] = dispatch.read_text().splitlines()[-1]
    if not os.environ.get('FAKE_REJECT_RUN'):
        Path(str(dispatch) + '.ran').touch()
        dispatch.unlink()
with open(os.environ['HERDR_LOG'], 'a') as stream:
    stream.write(' '.join(sys.argv[1:]) + "\\n")
command = sys.argv[2]
if command == 'split':
    print(json.dumps({'result': {'pane': {'pane_id': 'new-pane'}}}))
elif command == 'process-info':
    shell = os.environ.get('FAKE_INCOMING_SHELL_PID') if sys.argv[4] == 'new-pane' else None
    if shell and os.environ.get('FAKE_RETRY_SHELL_PID') and 'pane split old-pane' in Path(os.environ['HERDR_LOG']).read_text():
        shell = os.environ['FAKE_RETRY_SHELL_PID']
    idle = shell and os.environ.get('FAKE_INCOMING_IDLE')
    if sys.argv[4] == 'old-pane' and os.environ.get('FAKE_REUSED_SHELL_PID'):
        reads = Path(os.environ['HERDR_LOG']).read_text().count('pane process-info --pane old-pane')
        if reads > 1:
            shell = os.environ['FAKE_REUSED_SHELL_PID']
    print(json.dumps({'result': {'process_info': {
        'pane_id': sys.argv[4], 'shell_pid': int(shell or os.environ['FAKE_SHELL_PID']),
        'foreground_processes': [{'pid': int(shell if idle else os.environ.get('FAKE_PID', '4242'))}],
    }}}))
elif command == 'close' and os.environ.get('FAKE_REJECT_CLOSE'):
    sys.exit(int(os.environ['FAKE_REJECT_CLOSE']))
elif command == 'get':
    print(json.dumps({'result': {'pane': {'agent': os.environ['FAKE_AGENT'], 'agent_status': os.environ['FAKE_STATUS']}}}))
elif command == 'read':
    print(Path(os.environ['FAKE_SCREEN']).read_text())
elif command == 'run' and os.environ.get('FAKE_REJECT_RUN'):
    sys.exit(1)
elif command == 'run' and os.environ.get('HERDR_RUN_FILE'):
    Path(os.environ['HERDR_RUN_FILE']).write_text(sys.argv[4])
    if os.environ['FAKE_STARTED'] == 'yes':
        next(Path(os.environ['RELAY_HOME']).glob('state/relay-start.*')).write_text('started')
elif command == 'run' and os.environ['FAKE_STARTED'] == 'yes':
    next(Path(os.environ['RELAY_HOME']).glob('state/relay-start.*')).write_text('started')
    if os.environ.get('FAKE_TRANSFER_OWNER'):
        state = Path(os.environ['RELAY_HOME']) / 'state'
        owner = os.environ['FAKE_TRANSFER_OWNER'] + "\\n"
        for name in ('.lock', '.session-start-complete', 'continuity-owner'):
            (state / name).write_text(owner)
        (state / 'watcher-ready').touch()
''')
    (fake / 'herdr').chmod(0o755)
    env.update(PATH=f'{fake}:{env["PATH"]}', HERDR_PANE_ID='old-pane', HERDR_LOG=str(log),
               FAKE_STATUS='working', RELAY_WAIT_SECONDS='1', RELAY_HOME=str(home), FAKE_STARTED='yes',
               FAKE_START='Mon Nov 16 11:00:00 2026', PYTHONPATH=str(fake),
               FAKE_SHELL_PID=str(os.getpid()), HERDR_SESSION='test-relay')
    relay = ['bash', str(here / 'relay')]
    command = relay + ['--launch', str(home)]
    # A caller authorized to continue must present the old marker and pane.
    # The former positional command otherwise launches whenever that attempt is absent.
    resume_env = {**env, 'FAKE_AGENT': 'codex', 'FAKE_SCREEN': str(here / 'tests/startup-dialogs/codex.txt')}
    denied = subprocess.run(relay + [str(home), 'codex', '-', '-'],
                            env=resume_env, capture_output=True, text=True, timeout=10)
    assert denied.returncode == 2 and 'separate authority' in denied.stderr, denied
    # An earlier case in this file already created state/; a denied launch adds no attempt.
    assert not log.exists() and not list((home / 'state').glob('relay-start.*'))

    args = command + ['codex', '-', '-']
    failed = subprocess.run(args, env={**resume_env, 'FAKE_REJECT_RUN': '1'},
                            capture_output=True, text=True, timeout=10)
    assert failed.returncode == 1, failed
    assert 'pane close new-pane --session test-relay' in log.read_text()
    assert not [p for p in (home / 'state').glob('relay-*') if p.name.startswith(('relay-start.', 'relay-launch'))]
    failed = subprocess.run(args, env={**resume_env, 'FAKE_REJECT_RUN': '1', 'FAKE_REJECT_CLOSE': '1'},
                            capture_output=True, text=True, timeout=10)
    assert failed.returncode == 1 and 'retaining this attempt' in failed.stderr, failed
    retained = next((home / 'state').glob('relay-launch.*'))
    mark = Path(retained.read_text().splitlines()[1])
    assert mark.is_file() and '--watch' in failed.stderr and str(mark) in failed.stderr, failed
    assert not (home / 'state/relay-launch.lock').exists()
    retained.unlink()
    mark.unlink()

    # Replay a pre-update automatic failure, with a live successor at first
    # and then the same pane back at its interactive shell.
    state = home / 'state'
    outgoing = subprocess.Popen(
        [sys.executable, '-u', '-c', '''import json, subprocess, sys
for line in sys.stdin:
    args, payload, env = json.loads(line)
    result = subprocess.run(args, input=payload, env=env, capture_output=True, text=True, timeout=45)
    print(json.dumps([result.returncode, result.stdout, result.stderr]))
'''], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    owner = outgoing.pid
    (state / '.lock').write_text(f'{owner}\n')
    (home / 'config/relay-lite.json').write_text('{"threshold_tokens": 290000}')
    (home / 'config/primary-model').write_text('gpt-configured\n')
    (home / 'config/primary-effort').write_text('high\n')
    transcript.write_text(json.dumps({'type': 'turn_context', 'payload': {'model': 'gpt-predecessor'}})
                          + '\n' + json.dumps(codex_row) + '\n')
    payload = json.dumps({'transcript_path': str(transcript), 'cwd': str(state)})
    owner_stamp = subprocess.check_output([shutil.which('ps'), '-o', 'lstart=', '-p', str(owner)],
                                          env={**env, 'LC_ALL': 'C', 'TZ': 'UTC'}, text=True).rstrip('\n')
    key = base64.urlsafe_b64encode(f'old-pane\x000\x00{owner}\x00{owner_stamp}'.encode()).decode().rstrip('=')
    retained = state / f'relay-launch.{key}'
    mark = state / 'relay-start.legacy'
    mark.touch()
    retained.write_text(f'new-pane\n{mark}\n{owner_stamp}\n')
    failure_log = state / f'relay-auto.{owner}.log'
    failure_log.write_text('exit 1\nold relay output\n')
    open_action = state / 'primary-actions/relay' / mark.name
    open_action.parent.mkdir(parents=True)
    open_action.touch()
    action_tool = fake / 'fm-primary-action.sh'
    action_tool.write_text('#!/bin/bash\n[ "$1 $2" = "resolve relay" ] || exit 1\n'
                           'rm -- "$FM_STATE_OVERRIDE/primary-actions/relay/$3"\n')
    log.write_text('')
    # A qualified Codex launcher has an app-server child in its own session.
    incoming = subprocess.Popen(
        [sys.executable, '-c', 'import subprocess, sys; '
         'child = subprocess.Popen(["sleep", "120"], start_new_session=True); '
         'print(child.pid, flush=True); sys.stdin.read()'],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    app_server = int(incoming.stdout.readline())
    next_incoming = subprocess.Popen(['cat'], stdin=subprocess.PIPE)
    fresh_incoming = None
    verified_incoming = None
    try:
        auto_env = {**resume_env, 'FAKE_PID': str(owner), 'FAKE_INCOMING_SHELL_PID': str(incoming.pid),
                    'FAKE_SHELL_PID': str(owner), 'FAKE_START': owner_stamp, 'RELAY_WAIT_SECONDS': '10'}

        def automatic(extra=None):
            args = [str(here / 'relay-check'), '--auto', '300', str(home)]
            outgoing.stdin.write(json.dumps([args, payload, {**auto_env, **(extra or {})}]) + '\n')
            outgoing.stdin.flush()
            return subprocess.CompletedProcess(args, *json.loads(outgoing.stdout.readline()))

        live = automatic()
        assert live.returncode == 2 and 'old relay output' in live.stderr and mark.is_file(), live
        mark.write_text('started')
        fresh = automatic()
        assert fresh.returncode == 2 and mark.exists() and incoming.poll() is None, fresh
        os.utime(mark, (1, 1))
        legacy = retained.read_text()
        retained.write_text(legacy + 'manual-launch\n')
        manual = automatic()
        assert manual.returncode == 2 and mark.exists() and incoming.poll() is None
        retained.write_text(legacy)
        # A legacy started attempt is retired and retried on the very next Stop.
        log.write_text('')
        retried = automatic({'RELAY_WAIT_SECONDS': '1', 'FAKE_INCOMING_SHELL_PID': str(owner)})
        assert 'pane close new-pane' not in log.read_text(), 'an alias of the outgoing pane must stay open'
        assert retried.returncode == 2 and mark.exists(), retried
        log.write_text('')
        retried = automatic({'RELAY_WAIT_SECONDS': '1', 'FAKE_RETRY_SHELL_PID': str(next_incoming.pid)})
        calls = log.read_text()
        assert 'pane close new-pane' in calls and 'pane split old-pane' in calls, retried
        assert calls.index('pane close new-pane') < calls.index('pane split old-pane')
        incoming.wait(timeout=5)
        server_status = subprocess.run(['ps', '-p', str(app_server), '-o', 'stat='],
                                       capture_output=True, text=True).stdout.strip()
        assert not server_status or server_status.startswith('Z'), server_status
        assert not mark.exists() and not open_action.exists()
        # Keep the existing command-exit and retry-backoff scenario separate.
        for path in state.glob('relay-*'):
            path.unlink()
        incoming = subprocess.Popen(['cat'], stdin=subprocess.PIPE)
        auto_env['FAKE_INCOMING_SHELL_PID'] = str(incoming.pid)
        mark.touch()
        retained.write_text(f'new-pane\n{mark}\n{owner_stamp}\n')
        failure_log.write_text('exit 1\nold relay output\n')
        open_action.touch()
        log.write_text('')
        idle = {'FAKE_INCOMING_IDLE': '1'}
        retired = automatic(idle)
        assert retired.returncode == 0 and not mark.exists() and not retained.exists(), retired
        assert not open_action.exists() and 'pane close new-pane' in log.read_text(), log.read_text()
        assert 'pane split' not in log.read_text(), 'a dead successor bypassed the retry interval'
        assert automatic(idle).returncode == 0
        assert 'pane split' not in log.read_text(), 'the next Stop opened a pane during the retry interval'
        action_tool.unlink()
        os.utime(failure_log, (1, 1))
        log.write_text('')
        fresh_incoming = subprocess.Popen(['cat'], stdin=subprocess.PIPE)
        auto_env['FAKE_INCOMING_SHELL_PID'] = str(fresh_incoming.pid)
        retried = automatic({'RELAY_WAIT_SECONDS': '1'})
        assert retried.returncode == 0 and 'pane split' in log.read_text(), retried
        assert '-m gpt-configured -c model_reasoning_effort=high' in log.read_text(), log.read_text()
        fresh_incoming.wait(timeout=5)
        assert 'next threshold Stop' in retried.stderr and not list(state.glob('relay-start.*')), retried
        # A transferred retry closes its outgoing pane after native proof.
        # Herdr's foreground PID can differ from the actual lock owner.
        verified_incoming = subprocess.Popen(['cat'], stdin=subprocess.PIPE)
        for name in ('fm-lock-transfer.sh', 'fm-lock-transfer-ack-lib.sh'):
            (fake / name).touch()
        (fake / 'fm-lock.sh').write_text(
            '#!/bin/bash\n[ "$*" != "transfer --check-owner" ] || exit 0\n'
            '[ "$1" = transfer-ack ] && [ "$3" = "$FAKE_TRANSFER_OWNER" ] && '
            '[ "$4" = --drained ] && [ "$(cat "$2")" = started ] && echo acknowledged\n')
        (fake / 'fm-wake-lib.sh').write_text(
            'fm_pid_identity() { echo "$1"; }\nfm_watcher_healthy() { test -e "$1/watcher-ready"; }\n')
        (fake / 'fm-primary-wake-lib.sh').write_text(
            'fm_primary_continuity_owns() { test "$2" = "$(cat "$1/continuity-owner")"; }\n')
        log.write_text('')
        success = automatic({'FAKE_PID': '99999999', 'FAKE_TRANSFER_OWNER': str(verified_incoming.pid),
                             'FAKE_INCOMING_SHELL_PID': str(verified_incoming.pid)})
        calls = log.read_text()
        assert success.returncode == 0 and 'pane close old-pane --session test-relay' in calls, success.stderr
        assert 'pane split old-pane' in calls and 'pane close new-pane' not in calls, calls
        assert verified_incoming.poll() is None and not failure_log.exists()
        assert not list(state.glob('relay-start.*')) and not list(state.glob('relay-launch.*'))
        for name in ('fm-lock.sh', 'fm-lock-transfer.sh', 'fm-lock-transfer-ack-lib.sh', 'fm-wake-lib.sh',
                     'fm-primary-wake-lib.sh'):
            (fake / name).unlink()
        for name in ('.session-start-complete', 'continuity-owner', 'watcher-ready'):
            (state / name).unlink()
    finally:
        outgoing.terminate()
        outgoing.wait(timeout=5)
        incoming.terminate()
        incoming.wait(timeout=5)
        next_incoming.terminate()
        next_incoming.wait(timeout=5)
        if fresh_incoming is not None:
            fresh_incoming.terminate()
            fresh_incoming.wait(timeout=5)
        if verified_incoming is not None:
            verified_incoming.terminate()
            verified_incoming.wait(timeout=5)
        try:
            os.kill(app_server, 15)
        except ProcessLookupError:
            pass
    failure_log.unlink(missing_ok=True)
    (state / '.lock').unlink()
    (home / 'config/primary-model').unlink()
    (home / 'config/primary-effort').unlink()
    for path in state.glob('relay-*'):
        path.unlink()
    print('PASS: expired automatic successor, detached process cleanup, retry and verified outgoing close',
          flush=True)
    if '--auto-focal' in sys.argv[1:]:
        sys.exit(0)
    for index, (harness, flag) in enumerate((('claude', '--effort high'), ('codex', '--no-daemon -m m1 -c model_reasoning_effort=high'))):
        env['FAKE_PID'] = str(4242 + index)
        log.write_text('')
        env.update(FAKE_AGENT=harness, FAKE_SCREEN=str(here / 'tests/startup-dialogs' / (harness + '.txt')))
        result = subprocess.run(command + [harness, 'm1', 'high'], env=env, capture_output=True, text=True, timeout=10)
        assert result.returncode == 1, result.stderr
        info, split, run, read = log.read_text().splitlines()
        assert split.startswith('pane split old-pane') and read.startswith('pane read new-pane'), log.read_text()
        assert run.startswith('pane run new-pane') and harness in run and flag in run, run
        # Without Firstmate's wait-release the previous wait on the outgoing pid remains.
        assert run.index('printf') < run.index('kill') < run.index('fm-session-start.sh'), run
        assert env['FAKE_PID'] in run and 'relay-start.' in run, run
        for retained in (home / 'state').glob('relay-*'):
            retained.unlink()

    # A Firstmate home's own launcher starts the successor with its settings.
    launcher = home / 'bin/fm-primary-launch.sh'
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text('#!/usr/bin/env bash\n')
    launcher.chmod(0o755)
    release = home / 'session release'
    release.mkdir()
    selected = release / 'codex'
    selected.write_text('#!/bin/sh\nexit 1\n')
    selected.chmod(0o700)
    for matched in (True, False):
        log.write_text('')
        candidate = selected if matched else home / 'unrelated' / 'codex'
        tested = dict(env, FAKE_PID='4249', FAKE_AGENT='codex',
                      PATH=str(release) + os.pathsep + env['PATH'],
                      FM_CODEX_NATIVE_ENDPOINT='unix:///fixture.sock', FM_CODEX_NATIVE_EXE=str(candidate))
        result = subprocess.run(command + ['codex', 'm1', 'high'], env=tested,
                                capture_output=True, text=True, timeout=20)
        assert result.returncode == 1, result.stderr
        invocation = log.read_text().splitlines()[2]
        assert ('export PATH=' in invocation) == matched, invocation
        if matched:
            assert 'session\\ release:"$PATH"' in invocation, invocation
        for retained in (home / 'state').glob('relay-*'):
            retained.unlink()
    (home / 'config/primary-model').write_text('sonnet[1m]\n')
    (home / 'config/primary-effort').write_text('high\n')
    env['FAKE_PID'] = '4250'
    log.write_text('')
    env.update(FAKE_AGENT='claude', FAKE_SCREEN=str(here / 'tests/startup-dialogs/claude.txt'))
    result = subprocess.run(command + ['claude', 'configured', 'configured'],
                            env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 1, result.stderr
    run = log.read_text().splitlines()[2]
    import shlex
    args = shlex.split(run)
    launcher_at = args.index(str(launcher))
    assert args[launcher_at + 1:launcher_at + 6] == ['claude', '--model', 'sonnet[1m]', '--effort', 'high'], run
    (home / 'config/primary-model').unlink()
    (home / 'config/primary-effort').unlink()
    launcher.unlink()
    for retained in (home / 'state').glob('relay-*'):
        retained.unlink()

    # U-D / issue 13: the successor waits for the live owner the session lock records,
    # not for the pane's foreground pid (here a pid that is already gone).
    import re, time
    (home / 'bin/fm-lock.sh').write_text("""#!/usr/bin/env bash
# fake with wait-release: owner is live while state/owner-live exists
[ "$*" != "transfer --check-owner" ] || exit 0
[ "$1" = wait-release ] || exit 2
echo "$$" >> "$RELAY_HOME/state/wait-calls"
while [ -e "$RELAY_HOME/state/owner-live" ]; do
  if [ -e "$RELAY_HOME/state/wait-timeout" ]; then
    echo 'lock owner: pid 123 (claude), still a live harness' >&2; echo 'safe recovery: never delete state/.lock while live' >&2; exit 1
  fi
  sleep 0.1
done
""")
    (home / 'bin/fm-session-start.sh').write_text('#!/usr/bin/env bash\necho started-session >> "$RELAY_HOME/state/session-starts"\n')
    for name in ('fm-lock-transfer.sh', 'fm-lock-transfer-ack-lib.sh'): (home / 'bin' / name).touch()
    for name in ('fm-lock.sh', 'fm-session-start.sh'): (home / 'bin' / name).chmod(0o755)
    run_file = home / 'run-command'
    env.update(FAKE_PID='99999999', HERDR_RUN_FILE=str(run_file), FAKE_AGENT='claude', RELAY_CLOSE_WAIT_SECONDS='1',
               FAKE_SCREEN=str(here / 'tests/startup-dialogs/claude.txt'))
    (state / '.lock').write_text('55555\n')
    log.write_text('')
    result = subprocess.run(command + ['claude', 'm1', 'high'], env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 1, result.stderr
    pane_command = shlex.split(run_file.read_text())
    prompt = next(arg for arg in pane_command if arg.startswith('Take the firstmate role.'))
    start_command = re.search(r'`([^`]+)`', prompt).group(1)
    assert 'fm-lock.sh wait-release' in start_command and 'kill -0' not in start_command, start_command
    assert '{ ' not in start_command and 'abandon' in start_command, start_command
    assert f'command={start_command}' in next((home / 'state').glob('relay-launch.*')).read_text().splitlines()
    assert 'state/.lock' in prompt and 'closes your pane' in prompt, 'the successor is told what to do with a live owner'
    # The detached closer verifies the relay; a successor asked to repeat its
    # watch found the start file consumed and proved the transfer by hand.
    assert '.relay-close.log' in prompt and 'only if that log' in prompt and 'Then verify this same relay' not in prompt, prompt
    state = home / 'state'
    wait_calls, starts, owner = state / 'wait-calls', state / 'session-starts', state / 'owner-live'
    shared_release = state / '.lock-retired.55555.1234'
    shared_receipt = home / 'release proof' / 'outgoing-retired.json'
    for scenario in ('owner exits', 'owner stays live'):
        wait_calls.unlink(missing_ok=True); starts.unlink(missing_ok=True)
        owner.write_text('live')
        (state / 'wait-timeout').unlink(missing_ok=True)
        if scenario == 'owner stays live':
            (state / 'wait-timeout').write_text('1')
        successor_env = env
        if scenario == 'owner stays live':
            # The successor's own pane, which holds no lock here.
            successor_env = {**env, 'HERDR_PANE_ID': 'new-pane'}
            (state / '.lock').write_text('999999999\n')
            log.write_text('')
        successor = subprocess.Popen(['bash', '-c', start_command], env=successor_env, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True)
        for _ in range(30):
            if wait_calls.exists(): break
            time.sleep(0.1)
        if scenario == 'owner exits':
            time.sleep(0.5)
            assert successor.poll() is None and not starts.exists(), 'must keep waiting while the real owner is live'
            relay_mark = next(state.glob('relay-start.*'))
            shared_release.write_text(f'old-identity\n77\n{relay_mark}\nnext-identity\n\n{shared_receipt}\nthread\n')
            owner.unlink()
            _, error = successor.communicate(timeout=10)
            assert successor.returncode == 0 and starts.read_text() == 'started-session\n', error
            # The successor then closes the outgoing pane itself once it has
            # acknowledged its wakes. Here no acknowledgement arrives, so the
            # detached closer's log gives the exact command to finish.
            assert 'closes as soon as you acknowledge' in error, error
            close_log = state / '.relay-close.log'
            for _ in range(50):
                if close_log.exists() and 'still open' in close_log.read_text(): break
                time.sleep(0.1)
            close_report = close_log.read_text()
            assert 'still open' in close_report and '--watch' in close_report, close_report
            assert f'--release-receipt {shlex.quote(str(shared_receipt))}' in close_report, close_report
            close_log.unlink()
            shared_release.unlink()
        else:
            _, error = successor.communicate(timeout=10)
            assert successor.returncode == 1 and not starts.exists(), 'a live owner at timeout never starts the session'
            assert 'safe recovery' in error and 'pid 123' in error, error
            # The expired wait retires the attempt and closes the idle successor pane.
            assert 'attempt is retired' in error and 'closes now' in error, error
            assert not any(state.glob('relay-start.*')) and not any(state.glob('relay-launch.*')), \
                'the retired attempt left its start mark or launch record'
            for _ in range(80):
                if 'pane close new-pane' in log.read_text(): break
                time.sleep(0.1)
            assert 'pane close new-pane --session test-relay' in log.read_text(), log.read_text()
            (state / '.lock').unlink()
        owner.unlink(missing_ok=True)
        (state / 'wait-timeout').unlink(missing_ok=True)
    # A Firstmate without wait-release keeps the previous wait on the outgoing pid.
    for name in ('fm-lock-transfer.sh', 'fm-lock-transfer-ack-lib.sh'): (home / 'bin' / name).unlink()
    (home / 'bin/fm-lock.sh').write_text('#!/usr/bin/env bash\necho acquire\n')
    for mark in state.glob('relay-start.*'): mark.unlink()
    for record in state.glob('relay-launch.*'): record.unlink()
    result = subprocess.run(command + ['claude', 'm1', 'high'], env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 1, result.stderr
    prompt = next(arg for arg in shlex.split(run_file.read_text()) if arg.startswith('Take the firstmate role.'))
    legacy = re.search(r'`(.*)`', prompt, re.S).group(1)
    assert 'wait-release' not in legacy and 'kill -0 99999999' in legacy, legacy
    for name in ('fm-lock.sh', 'fm-session-start.sh'): (home / 'bin' / name).unlink()
    del env['HERDR_RUN_FILE']
    env['FAKE_PID'] = '4300'
    state.joinpath('wait-calls').unlink(missing_ok=True); starts.unlink(missing_ok=True)
    # An orphaned or live lock has a finite wait and prints the manual escape.
    lock = home / 'state/relay-launch.lock'
    lock.mkdir()
    (lock / 'owner').write_text('999999999\nMon Nov 16 10:00:00 2026\n')
    log.write_text('')
    result = subprocess.run(command + ['codex', '-', '-'], env={**env, 'RELAY_LOCK_WAIT_SECONDS': '0'},
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 1 and 'launch lock busy after 0s' in result.stderr
    assert '999999999' in result.stderr and 'rm -rf --' in result.stderr
    assert 'pane split' not in log.read_text()
    (lock / 'owner').unlink()
    lock.rmdir()
    env['FAKE_PID'] = '4244'
    log.write_text('')
    result = subprocess.run(command + ['codex', '-', '-'], env=env, capture_output=True, text=True, timeout=10)
    run = log.read_text().splitlines()[2]
    assert result.returncode == 1 and ' -m ' not in run and 'model_reasoning_effort' not in run, run

    env['FAKE_PID'] = '4245'
    (home / 'config/primary-effort').write_text('low\n')
    log.write_text('')
    result = subprocess.run(command + ['claude', 'm1', 'configured'], env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 1 and '--effort low' in log.read_text(), result.stderr
    (home / 'config/primary-effort').write_text('invalid\n')
    log.write_text('')
    result = subprocess.run(command + ['claude', 'm1', 'configured'], env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 2 and not log.read_text(), result.stderr

    # Repeated and concurrent invocations belong to the same outgoing process.
    env.update(FAKE_STARTED='no', FAKE_PID='5000', FAKE_SCREEN=str(here / 'tests/startup-dialogs/codex.txt'),
               CODEX_THREAD_ID='outgoing-fixture')
    log.write_text('')
    args = command + ['codex', '-', '-']
    with subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as first, \
         subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as second:
        _, err1 = first.communicate(timeout=10)
        _, err2 = second.communicate(timeout=10)
        assert first.returncode == second.returncode == 1
    again = subprocess.run(args, env=env, capture_output=True, text=True, timeout=10)
    assert again.returncode == 1
    watch1 = next(line for line in err1.splitlines() if ' --watch ' in line)
    assert watch1 in err2 and watch1 in again.stderr, (err1, err2, again.stderr)
    launch = next(lines for record in state.glob('relay-launch.*')
                  if (lines := record.read_text().splitlines())[1] == shlex.split(watch1)[-1])
    assert [line for line in launch[3:] if line.startswith('thread=')] == ['thread=outgoing-fixture']
    assert 'session=test-relay' in launch
    assert sum(line.startswith('pane split ') for line in log.read_text().splitlines()) == 1, log.read_text()
    assert sum(line.startswith('pane run ') for line in log.read_text().splitlines()) == 1, log.read_text()
    watch = ['bash', *shlex.split(watch1)]
    mark = Path(watch[-1])
    wrong_mark = mark.with_name('relay-start.unrelated')
    wrong_mark.touch()
    log.write_text('')
    for invalid, scope in (
        (watch[:-2] + ['different-pane', str(mark)], {}),
        (watch[:-1] + [str(wrong_mark)], {}),
        (watch, {'HERDR_PANE_ID': 'different-pane'}),
        (watch, {'HERDR_SESSION': 'different-session'}),
    ):
        denied = subprocess.run(invalid, env={**env, **scope}, capture_output=True, text=True, timeout=10)
        assert denied.returncode == 2 and 'unique attempt' in denied.stderr, denied
        assert not log.read_text() and mark.exists() and wrong_mark.exists()
    wrong_mark.unlink()
    ambiguous = state / 'relay-launch.duplicate'
    ambiguous.write_text('\n'.join(['different-pane', *launch[1:]]) + '\n')
    denied = subprocess.run(watch, env=env, capture_output=True, text=True, timeout=10)
    assert denied.returncode == 2 and 'unique attempt' in denied.stderr and not log.read_text(), denied
    ambiguous.unlink()
    resumed = subprocess.run(watch, env=env, capture_output=True, text=True, timeout=10)
    assert resumed.returncode == 1 and watch1 in resumed.stderr and mark.exists(), resumed
    assert 'pane split' not in log.read_text() and 'pane run' not in log.read_text()

    # PID reuse with a different process start is a later relay.
    env['FAKE_START'] = 'Mon Nov 16 12:00:00 2026'
    log.write_text('')
    later = subprocess.run(args, env=env, capture_output=True, text=True, timeout=10)
    assert later.returncode == 1 and watch1 not in later.stderr
    assert sum(line.startswith('pane split ') for line in log.read_text().splitlines()) == 1
    for mark in (home / 'state').glob('relay-start.*'): mark.unlink()
    env['FAKE_PID'] = '6000'
    env['FAKE_START'] = 'Mon Nov 16 11:00:00 2026'

    env['FAKE_STARTED'] = 'no'
    for harness in ('claude', 'codex'):
        env.update(FAKE_AGENT=harness, FAKE_SCREEN=str(here / 'tests/startup-dialogs' / (harness + '.txt')))
        for status in ('working', 'done', 'idle', 'blocked'):
            env['FAKE_PID'] = str(int(env['FAKE_PID']) + 1)
            log.write_text('')
            env['FAKE_STATUS'] = status  # label alone must NEVER close the primary
            result = subprocess.run(command + [harness, '-', '-'], env=env, capture_output=True, text=True, timeout=10)
            assert result.returncode == 1 and 'this primary stays' in result.stderr, result
            assert 'pane close old-pane' not in log.read_text(), (harness, status)
            assert Path(env['FAKE_SCREEN']).read_text().strip() in result.stderr, result.stderr
            mark = next((home / 'state').glob('relay-start.*'))
            mark.write_text('started')  # successor executes its first command AFTER approval
            log.write_text('')
            result = subprocess.run(['bash', str(here / 'relay'), '--watch', str(home), 'new-pane', str(mark)],
                                    env=env, capture_output=True, text=True, timeout=10)
            assert result.returncode == 1 and 'pane close' not in log.read_text(), result
            assert mark.read_text() == 'started', 'preserve the same approved attempt before lock transfer'
            mark.unlink()
    (fake / 'fm-wake-lib.sh').write_text(
        'fm_pid_identity() { echo "$1"; }\nfm_watcher_healthy() { test -e "$1/watcher-ready"; }\n')
    (fake / 'fm-primary-wake-lib.sh').write_text(
        'fm_primary_continuity_owns() { test "$2" = "$(cat "$1/continuity-owner")"; }\n')
    with subprocess.Popen(['cat'], stdin=subprocess.PIPE) as successor:
        try:
            mark = state / 'relay-start.primary-ready'
            old_pid = os.getpid()
            stamp = subprocess.check_output(['ps', '-o', 'lstart=', '-p', str(old_pid)],
                                            env={**os.environ, 'LC_ALL': 'C', 'TZ': 'UTC'}, text=True).rstrip('\n')
            launch_key = f'old-pane\x000\x00{old_pid}\x00{stamp}'.encode()
            identity = base64.urlsafe_b64encode(launch_key).decode().rstrip('=')
            record = state / f'relay-launch.{identity}'
            record.write_text(f'new-pane\n{mark}\n{stamp}\n')
            mark.write_text('started')
            watch = ['bash', str(here / 'relay'), '--watch', str(home), 'new-pane', str(mark)]
            proof = {**env, 'FAKE_INCOMING_SHELL_PID': str(successor.pid)}
            for name in ('.lock', '.session-start-complete', 'continuity-owner'):
                (state / name).write_text(f'{successor.pid}\n')
            log.write_text('')
            assert subprocess.run(watch, env=proof, capture_output=True, timeout=10).returncode == 1
            assert 'pane close' not in log.read_text() and mark.exists() and record.exists()
            (state / 'watcher-ready').touch()
            (fake / 'fm-lock-transfer.sh').touch()
            (fake / 'fm-lock-transfer-ack-lib.sh').touch()
            (fake / 'fm-lock.sh').write_text(
                '#!/usr/bin/env bash\n[ "$1" = transfer-ack ] && [ "$2" = "$EXPECTED_MARK" ] && '
                '[ "$3" = "$EXPECTED_OWNER" ] || exit 2\n'
                'drained=0\nif [ "${!#}" = --drained ]; then\n'
                '  [ -n "${DRAINED_SUPPORTED:-}" ] || exit 2\n'
                '  drained=1; set -- "${@:1:$(($# - 1))}"\nfi\n'
                'if [ -n "${BOUND_RECEIPT:-}" ]; then\n'
                '  [ "$#" = 5 ] && [ "$4" = --release-receipt ] && [ "$5" = "$BOUND_RECEIPT" ] || exit 2\n'
                'else\n  [ "$#" = 3 ] || exit 2\nfi\n'
                'if [ "$drained" = 1 ] && [ "$NATIVE_ACK" = "pending 5" ]; then echo drained; exit 0; fi\n'
                'printf "%s\\n" "$NATIVE_ACK"\n')
            proof.update(EXPECTED_MARK=str(mark), EXPECTED_OWNER=str(successor.pid))
            for unproved in ('', 'pending 5', 'acknowledged extra'):
                retained = subprocess.run(watch, env={**proof, 'NATIVE_ACK': unproved},
                                          capture_output=True, timeout=10)
                assert retained.returncode == 1, (unproved, retained.returncode, retained.stderr)
                assert 'pane close' not in log.read_text() and mark.exists() and record.exists()
            (state / '.wake-queue').write_text('pending wake retained\n')
            kept = record.read_bytes(), mark.read_bytes(), (state / '.wake-queue').read_bytes()
            log.write_text('')
            reused = subprocess.run(watch, env={**proof, 'NATIVE_ACK': 'acknowledged',
                                               'FAKE_REUSED_SHELL_PID': str(successor.pid)},
                                    capture_output=True, timeout=10)
            assert reused.returncode == 1 and 'pane close' not in log.read_text(), 'retain a reused outgoing pane'
            assert kept == (record.read_bytes(), mark.read_bytes(), (state / '.wake-queue').read_bytes())
            receipt = home / 'release evidence' / 'outgoing-retired.json'
            shared_watch = watch + ['--release-receipt', str(receipt)]
            direct = {**proof, 'NATIVE_ACK': 'acknowledged'}
            shared = {**direct, 'BOUND_RECEIPT': str(receipt)}
            for rejected, rejected_proof in (
                (watch, shared), (shared_watch, direct),
                (shared_watch[:-1] + [str(home / 'unrelated.json')], shared),
                (shared_watch, {**shared, 'NATIVE_ACK': 'pending 5'}),
            ):
                retained = subprocess.run(rejected, env=rejected_proof, capture_output=True, text=True, timeout=10)
                assert retained.returncode == 1 and 'pane close' not in log.read_text(), retained
                if rejected is shared_watch:
                    assert '--release-receipt ' in retained.stderr and 'release\\ evidence/' in retained.stderr
                assert kept == (record.read_bytes(), mark.read_bytes(), (state / '.wake-queue').read_bytes())
            # Viewing the batch is not evidence that the successor acknowledged it.
            drained = {**direct, 'NATIVE_ACK': 'pending 5', 'DRAINED_SUPPORTED': '1'}
            pending = subprocess.run(watch, env=drained, capture_output=True, text=True, timeout=10)
            assert pending.returncode == 1 and 'pane close' not in log.read_text(), pending
            assert kept == (record.read_bytes(), mark.read_bytes(), (state / '.wake-queue').read_bytes())
            for continuation, native_proof in ((watch, direct), (shared_watch, shared)):
                record.write_bytes(kept[0])
                mark.write_bytes(kept[1])
                log.write_text('')
                result = subprocess.run(continuation, env={**native_proof, 'RELAY_WAIT_SECONDS': '12'},
                                        capture_output=True, timeout=8)
                assert result.returncode == 0 and 'pane close old-pane --session test-relay' in log.read_text(), result
                assert not mark.exists() and not record.exists() and successor.poll() is None
            # The successor's detached closer descends from neither pane. Only
            # the lock owner's exact identity, verified before it detached,
            # lets it finish the relay from the successor's pane.
            utc = {**os.environ, 'LC_ALL': 'C', 'TZ': 'UTC'}
            owner_stamp = subprocess.check_output(['ps', '-o', 'lstart=', '-p', str(successor.pid)],
                                                  env=utc, text=True).strip()
            with subprocess.Popen(['cat'], stdin=subprocess.PIPE) as outgoing:
                try:
                    out_stamp = subprocess.check_output(['ps', '-o', 'lstart=', '-p', str(outgoing.pid)],
                                                        env=utc, text=True).rstrip('\n')
                    key = f'old-pane\x000\x00{outgoing.pid}\x00{out_stamp}'.encode()
                    detached_record = state / f'relay-launch.{base64.urlsafe_b64encode(key).decode().rstrip("=")}'
                    detached = {**direct, 'FAKE_SHELL_PID': str(outgoing.pid), 'HERDR_PANE_ID': 'new-pane'}
                    for vouch in ('', f'{successor.pid} different start', f'{successor.pid} {owner_stamp}'):
                        detached_record.write_text(f'new-pane\n{mark}\n{out_stamp}\n')
                        mark.write_bytes(kept[1])
                        log.write_text('')
                        accepted = vouch.endswith(owner_stamp)
                        run_env = {**detached, 'RELAY_SUCCESSOR_OWNER': vouch}
                        if accepted:
                            run_env['RELAY_WAIT_SECONDS'] = '12'
                        result = subprocess.run(watch, env=run_env, capture_output=True, text=True, timeout=30)
                        closed = 'pane close old-pane --session test-relay' in log.read_text()
                        assert (result.returncode == 0 and closed) if accepted else (result.returncode == 1 and not closed), \
                            (vouch, result)
                    assert not mark.exists() and not detached_record.exists()
                finally:
                    outgoing.terminate()
        finally:
            for name in ('fm-lock.sh', 'fm-lock-transfer.sh', 'fm-lock-transfer-ack-lib.sh'):
                (fake / name).unlink(missing_ok=True)
            successor.terminate()
    # A real startup denial left the old supervisor alive (live-4.log).
    # Pin that same retention path, including a dead or reused vigilance PID.
    (home / 'config/relay-lite.json').write_text(json.dumps({
        'threshold_tokens': 1, 'thresholds': {'supervisor': {'codex': {'tokens': 10}}}}))
    transcript = home / 'supervisor.jsonl'
    transcript.write_text(json.dumps(codex_row) + '\n')
    payload = json.dumps({'cwd': str(home), 'transcript_path': str(transcript)})
    probe = [sys.executable, str(here / 'relay-check'), '--json', '--supervisor', str(home)]
    result = subprocess.run(probe, input=payload, text=True, capture_output=True, env=env)
    assert json.loads(result.stdout)['role'] == 'supervisor' and json.loads(result.stdout)['state'] == 'reached'
    payload_outside = json.dumps({'cwd': str(home / 'elsewhere'), 'transcript_path': str(transcript)})
    result = subprocess.run(probe, input=payload_outside, text=True, capture_output=True, env=env)
    assert json.loads(result.stdout)['state'] == 'skipped'
    (home / 'config/relay-lite.json').write_text('{"threshold_tokens": 1}')
    result = subprocess.run(probe, input=payload, text=True, capture_output=True, env=env)
    assert json.loads(result.stdout)['state'] == 'below', 'primary scalar must not activate supervisor'
    (fake / 'ps').unlink()  # Supervisor retirement uses real process identities and real signals.
    env['RELAY_WAIT_SECONDS'] = '3'
    handoff = home / 'handoff.md'
    handoff.write_text('Pending supervision item\n')
    mark = home / 'state/relay-start.supervisor'
    with subprocess.Popen(['cat'], stdin=subprocess.PIPE) as old_vigilance, \
         subprocess.Popen(['cat'], stdin=subprocess.PIPE) as new_vigilance:
        old_start = subprocess.check_output(['ps', '-o', 'lstart=', '-p', str(old_vigilance.pid)],
                                            env={**env, 'LC_ALL': 'C', 'TZ': 'UTC'}, text=True).rstrip('\n')
        watch = ['bash', str(here / 'relay'), '--watch-supervisor', str(home), 'new-pane',
                 str(mark), str(handoff), str(old_vigilance.pid), old_start]
        try:
            for content in ('', 'started', 'watching 999999999', f'watching {old_vigilance.pid}'):
                mark.write_text(content)
                log.write_text('')
                result = subprocess.run(watch, capture_output=True, text=True, env=env, timeout=10)
                assert result.returncode != 0 and 'pane close' not in log.read_text()
                assert old_vigilance.poll() is None, 'old vigilance must remain until successor is watching'
            result = subprocess.run(['bash', str(here / 'relay'), '--ready', str(home), str(mark),
                                     str(new_vigilance.pid)], capture_output=True, text=True, env=env)
            assert result.returncode == 0, result.stderr
            # A reused outgoing PID must never be signaled, even with a ready successor.
            log.write_text('')
            result = subprocess.run(watch[:-1] + ['different process start'],
                                    capture_output=True, text=True, env=env, timeout=10)
            assert result.returncode == 2 and 'identity changed' in result.stderr
            assert old_vigilance.poll() is None and 'pane close' not in log.read_text()
            # A reused successor PID also cannot authorize retirement.
            ready_content = mark.read_text()
            mark.write_text(f'watching {new_vigilance.pid}\ndifferent process start\n')
            result = subprocess.run(watch, capture_output=True, text=True, env=env, timeout=10)
            assert result.returncode == 1 and old_vigilance.poll() is None
            mark.write_text(ready_content)
            record = mark.with_name('relay-launch.direct')
            record.write_text(f'new-pane\n{mark}\n{old_start}\n')
            snapshot = mark.read_bytes(), record.read_bytes()
            log.write_text('')
            result = subprocess.run(watch, capture_output=True, text=True,
                                    env={**env, 'FAKE_REJECT_CLOSE': '19'}, timeout=10)
            assert result.returncode == 19 and old_vigilance.poll() is None and new_vigilance.poll() is None
            assert [line for line in log.read_text().splitlines() if line.startswith('pane close ')] == [
                'pane close old-pane --session test-relay']
            assert snapshot == (mark.read_bytes(), record.read_bytes())
            assert not (home / 'relay-history.md').exists()
            log.write_text('')
            result = subprocess.run(watch, capture_output=True, text=True, env=env, timeout=10)
            assert result.returncode == 0, result.stderr
            assert [line for line in log.read_text().splitlines() if line.startswith('pane close ')] == [
                'pane close old-pane --session test-relay']
            assert not record.exists()
            old_vigilance.wait(timeout=5)
            assert new_vigilance.poll() is None and not mark.exists()
            assert handoff.read_text() == 'Pending supervision item\n' and 'successor vigilance PID' in (home / 'relay-history.md').read_text()
        finally:
            if old_vigilance.poll() is None: old_vigilance.terminate()
            new_vigilance.terminate()
    # U4: threshold from config/overseer of the home named by firstmate-home.
    fm_home = home / 'fm'
    (fm_home / 'config').mkdir(parents=True)
    sup = home / 'sup'
    sup.mkdir()
    (sup / 'firstmate-home').write_text(str(fm_home) + '\n')
    sup_payload = json.dumps({'cwd': str(sup), 'transcript_path': str(transcript)})
    sup_probe = [sys.executable, str(here / 'relay-check'), '--json', '--supervisor', str(sup)]
    def sup_state(overseer):
        (fm_home / 'config/overseer').write_text(overseer)
        out = subprocess.run(sup_probe, input=sup_payload, text=True, capture_output=True, env=env)
        return json.loads(out.stdout)
    assert sup_state('enabled=on\n')['state'] == 'below'
    assert sup_state('enabled=on\nrelay_tokens=10\n')['state'] == 'reached'
    sup_hook = [arg for arg in sup_probe if arg != '--json']
    direct = subprocess.run(sup_hook, input=sup_payload, text=True, capture_output=True, env=env)
    assert direct.returncode == 2 and 'run relay --supervisor' in direct.stderr
    (fm_home / 'bin').mkdir(exist_ok=True)
    (fm_home / 'bin/fm-overseer.sh').touch()
    official = subprocess.run(sup_hook, input=sup_payload, text=True, capture_output=True, env=env)
    assert official.returncode == 2 and 'bin/fm-overseer.sh relay' in official.stderr
    assert sup_state('relay_tokens=99999999\n')['state'] == 'below'
    assert sup_state('relay_tokens=bad\n')['state'] == 'unknown'
    # U4: language, contract pointer, finished outgoing vigilance, short handoff, separate history.
    sup_env = {**env, 'FAKE_STARTED': 'no', 'FAKE_PID': '7000', 'HERDR_RUN_FILE': str(run_file)}
    sup_env.pop('FM_LANGUAGE', None)
    sup_env.pop('FM_CONFIG_OVERRIDE', None)
    sup_env.pop('FM_HOME', None)
    sup_handoff = sup / 'handoff.md'
    sup_handoff.write_text('current state only\n')
    official_handoff = fm_home / 'state/overseer/handoff.md'
    official_handoff.parent.mkdir(parents=True)
    official_handoff.write_text('current Firstmate state\n')
    overrides = {
        'FM_STATE_OVERRIDE': str(home / 'separate state'),
        'FM_CONFIG_OVERRIDE': str(home / 'separate config'),
        'FM_DATA_OVERRIDE': str(home / 'separate data'),
        'FM_PROJECTS_OVERRIDE': str(home / 'separate projects'),
        'FM_OVERSEER_POLL': '2', 'FM_OVERSEER_WAIT': '15', 'FM_OVERSEER_ROUND': '30',
        'FM_BACKEND': 'herdr',
    }
    for key in overrides:
        sup_env.pop(key, None)
    (fake / 'claude').write_text('#!/usr/bin/env python3\nimport json, os, sys\n'
                                'print(json.dumps([sys.argv[-1], {k: v for k, v in os.environ.items() if k.startswith("FM_")}]))\n')
    (fake / 'claude').chmod(0o755)
    assert shutil.which('claude', path=env['PATH']) == str(fake / 'claude')
    other_fm_home = home / 'other Firstmate'
    other_fm_home.mkdir()
    for mode, language, expected in (
            ('default', 'es-MX', 'Toma el relevo como supervisor'),
            ('owned', 'en', 'Take over as the captain'),
            ('foreign', 'en', 'Take over as the captain'),
            ('direct', 'es-MX', 'Toma el relevo como supervisor'),
            ('direct', 'en', 'Take over as the captain')):
        official = mode != 'direct'
        launch_env = sup_env.copy()
        handoff = official_handoff if official else sup_handoff
        if mode == 'owned':
            launch_env.update(overrides, FM_HOME=str(fm_home), FM_RELAY_LITE=str(here / 'relay'))
            handoff = Path(overrides['FM_STATE_OVERRIDE']) / 'overseer/handoff.md'
            handoff.parent.mkdir(parents=True)
            handoff.write_text(official_handoff.read_text())
            Path(overrides['FM_CONFIG_OVERRIDE']).mkdir()
        if official:
            settings = Path(launch_env.get('FM_CONFIG_OVERRIDE', fm_home / 'config'))
            (settings / 'language').write_text(language + '\n')
        else:
            launch_env['FM_LANGUAGE'] = language
        if mode == 'owned':
            launch_env['FM_CONFIG_OVERRIDE'] = 'separate config'
        if mode == 'foreign':
            launch_env.update(overrides, FM_HOME=str(other_fm_home), FM_LANGUAGE='es')
        log.write_text('')
        for stale in (sup / 'state').glob('relay-*'):
            stale.unlink()
        result = subprocess.run(['bash', str(here / 'relay'), '--supervisor', str(sup), 'claude', 'm1', 'high',
                                 str(handoff), '999999999'],
                                cwd=home, env=launch_env, capture_output=True, text=True, timeout=10)
        assert result.returncode == 1 and 'this primary stays' in result.stderr, result.stderr
        # Bash 3.2 can quote non-ASCII prompts with ANSI-C escapes. Read
        # the argument received by the fake harness after Bash expands it.
        pane_env = {'PATH': env['PATH'], 'FM_STATE_OVERRIDE': '/different-server-state'}
        launch = subprocess.run(['bash', '-c', run_file.read_text()], env=pane_env,
                                check=True, capture_output=True, text=True, timeout=10)
        prompt, received = json.loads(launch.stdout)
        assert 'CLAUDE.md' in prompt, prompt
        started = next((sup / 'state').glob('relay-start.*'))
        if official:
            assert f'bash {fm_home}/bin/fm-overseer.sh relay-ready {started}' in prompt, prompt
            assert prompt.count('relay-ready') == 1 and '--ready' not in prompt and '<your-vigilance-pid>' not in prompt, prompt
            native_command = re.search(r'`([^`]+)`', prompt).group(1)
            assert f'command={native_command}' in next((sup / 'state').glob('relay-launch.*')).read_text().splitlines()
            assert received.get('FM_HOME') == str(fm_home), received
            assert received.get('FM_RELAY_LITE') == str(here / 'relay'), received
            expected_overrides = overrides if mode == 'owned' else dict.fromkeys(overrides, '')
            assert {key: received.get(key) for key in overrides} == expected_overrides, received
            assert received.get('FM_LANGUAGE') == '', received
        else:
            assert f'--ready {sup} {started} <your-vigilance-pid>' in prompt and 'relay-ready' not in prompt, prompt
        assert prompt.startswith(expected), prompt
    watch = next(line for line in result.stderr.splitlines() if '--watch-supervisor' in line)
    assert watch.endswith(' gone'), watch
    started = next((sup / 'state').glob('relay-start.*'))
    with subprocess.Popen(['sleep', '60']) as successor:
        result = subprocess.run(['bash', str(here / 'relay'), '--ready', str(sup), str(started), str(successor.pid)],
                                capture_output=True, text=True, env=env)
        assert result.returncode == 0, result.stderr
        log.write_text('')
        result = subprocess.run(['bash', '-c', watch], capture_output=True, text=True, env=sup_env, timeout=10)
        assert result.returncode == 0, result.stderr
        assert [line for line in log.read_text().splitlines() if line.startswith('pane close ')] == [
            'pane close old-pane --session test-relay']
        successor.terminate()
    assert sup_handoff.read_text() == 'current state only\n', 'handoff stays current state only'
    assert 'successor vigilance PID' in (sup / 'relay-history.md').read_text()
    sup_handoff.write_text('x' * 4097)
    log.write_text('')
    result = subprocess.run(['bash', str(here / 'relay'), '--supervisor', str(sup), 'claude', 'm1', 'high',
                             str(sup_handoff), '-'], env=sup_env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 2 and '4096' in result.stderr and 'pane split' not in log.read_text()
import importlib.util
spec = importlib.util.spec_from_file_location('relay_supervisor', here / 'relay-supervisor.py')
supervisor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(supervisor)
working = 'Working (75s - esc to interrupt)'
# A first turn that is still running defers the start fallback, never past the start limit.
assert supervisor.startup_fallback(100, 60, 600, working) == 115
assert supervisor.startup_fallback(595, 60, 600, working) == 600
assert supervisor.startup_fallback(600, 60, 600, working) == 60
# A screen with no running turn, or a fallback not yet due, keeps the fallback.
assert supervisor.startup_fallback(100, 60, 600, 'Sign in to continue') == 60
assert supervisor.startup_fallback(50, 60, 600, working) == 60
print('PASS: a successor whose first turn still runs is not reported as a blocked start')
print('PASS: supervisor role, disabled defaults, startup denial retains old vigilance, confirmed successor closes old pane')
print('PASS: threshold for both harnesses; startup mark before lock wait; dialogs retain primary; watch resumes the same pane')

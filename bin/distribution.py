"""Guided local installation and diagnostics. Never starts a provider or terminal."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'planning/lib'))
from common import PlanningError
VERSION = '0.1.0'
PARTS = ('bin', 'clean-room', 'planning', 'context-relay-lite', 'vendor', 'compatibility.json', 'LICENSE', 'NOTICE')
DISTRIBUTION_EXCLUDES = ('__pycache__', 'tests')


def runtime():
    base = Path(os.environ.get('XDG_DATA_HOME', str(Path.home() / '.local/share')))
    return base / 'firstmate-extensions/runtime'


def digest(root):
    if any(p.is_symlink() for p in root.rglob('*')):
        raise RuntimeError('Runtime contains a symlink; refusing redirected files')
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file() and p.name != 'installation.json'}


def distribution_digest(root):
    files = {}

    def visit(path):
        if path.is_symlink():
            raise RuntimeError(f'Distribution contains a symlink: {path.relative_to(root)}')
        if path.is_dir():
            for child in path.iterdir():
                if child.name not in DISTRIBUTION_EXCLUDES:
                    visit(child)
        elif path.is_file() and path.name != 'installation.json':
            files[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()

    for part in PARTS:
        visit(root / part)
    return files


def compare_runtime(dest, record, installed_files):
    unavailable = {'status': 'source_unavailable'}
    # A legacy record has a comparison source only when called from a checkout.
    source_root = record.get('source_root', str(ROOT))
    if not isinstance(source_root, str):
        return unavailable
    source = Path(source_root)
    try:
        if (not source.is_absolute() or source.resolve() != source
                or source.is_relative_to(dest.resolve()) or (source / 'installation.json').exists()
                or not (source / 'bin/fm-extension').is_file()):
            return unavailable
        source_files = distribution_digest(source)
    except (OSError, RuntimeError, ValueError):
        return unavailable

    changes = {name: {'installed': installed_files.get(name), 'source': source_files.get(name)}
               for name in sorted(installed_files.keys() | source_files.keys())
               if installed_files.get(name) != source_files.get(name)}
    if not changes:
        return {'status': 'current', 'source': str(source)}
    return {'status': 'drifted', 'code': 'installed_runtime_drift', 'source': str(source),
            'changes': changes,
            'fingerprint': hashlib.sha256(json.dumps(changes, sort_keys=True).encode()).hexdigest()}


def run(*args, accepted=(0,)):
    result = subprocess.run([str(a) for a in args], timeout=60)
    if result.returncode not in accepted:
        raise RuntimeError(f'Command failed with exit {result.returncode}: {args[0]}')
    return result.returncode


def home_problems(home):
    if home is None:
        return ['Firstmate unavailable: pass --home to a compatible Firstmate checkout']
    problems = []
    for name in ('fm-primary-scope-lib.sh', 'fm-session-lock-lib.sh'):
        if not (home / 'bin' / name).is_file():
            problems.append(f'Firstmate incompatible: missing bin/{name}')
    return problems


def tool_version(name):
    executable = shutil.which(name)
    if not executable:
        return 'missing'
    if name == 'ps':
        return 'unknown (no portable version flag)'
    try:
        result = subprocess.run([executable, '--version'], capture_output=True, text=True, timeout=3)
        lines = (result.stdout or result.stderr).splitlines()
        return lines[0][:160] if result.returncode == 0 and lines else 'unknown'
    except (OSError, subprocess.SubprocessError):
        return 'unknown'


def doctor(args):
    sys.path.insert(0, str(ROOT / 'planning/lib'))
    from core import bundle
    bundle()
    problems = home_problems(args.home)
    if shutil.which('herdr') is None:
        problems.append('Herdr unavailable: relay requires Herdr 0.9.3/protocol 22; no relay can start')
    if sys.platform == 'linux':
        platform = 'accepted baseline'
        warnings = []
    elif sys.platform == 'darwin':
        platform = 'supported by design; macOS acceptance unverified'
        warnings = ['macOS acceptance has not been recorded', 'The relay needs Herdr and has not been live-tested on macOS']
    else:
        platform = 'unverified'
        warnings = ['Platform acceptance has not been recorded', 'Process and terminal safety evidence is unavailable; affected relay operations refuse']
    if shutil.which('git') is None:
        problems.append('Git unavailable: project identity and relay require an approved Git')
    if sys.platform != 'linux' and shutil.which('ps') is None:
        problems.append('ps unavailable: portable process inspection cannot run')
    tools = {
        'python': {'status': 'available', 'required_for': 'all commands', 'minimum': '3.9'},
        'bash': {'status': 'available' if shutil.which('bash') else 'missing', 'required_for': 'relay and planning project verification'},
        'git': {'status': 'available' if shutil.which('git') else 'missing', 'required_for': 'project identity and relay; installation-wide planning remains available'},
        'ps': {'status': 'available' if shutil.which('ps') else 'missing', 'required_for': 'portable process inspection outside Linux'},
        'firstmate': {'status': 'available' if args.home and not home_problems(args.home) else 'missing or incompatible', 'required_for': 'home/project operations and relay'},
        'herdr': {'status': 'available' if shutil.which('herdr') else 'missing', 'required_for': 'relay launch; planning and offline measurement remain available'},
        'provider': {'status': 'not checked', 'required_for': 'native provider hooks and live relay; local planning remains available'},
    }
    if not shutil.which('bash'):
        problems.append('Bash unavailable: relay and planning project verification require Bash')
    dest = runtime()
    state = dest / 'installation.json'
    installed = state.is_file()
    comparison = {'status': 'not_installed'}
    if installed:
        record = json.loads(state.read_text())
        installed_files = digest(dest)
        if record['files'] != installed_files:
            raise RuntimeError('Installed runtime changed; inspect the installation before reinstalling or removing it')
        comparison = compare_runtime(dest, record, installed_files)
        if comparison['status'] == 'drifted':
            warnings.append('Installed runtime differs from the source checkout')
    for name in ('bash', 'git', 'ps', 'herdr'):
        tools[name]['version'] = tool_version(name)
        tools[name]['category'] = 'required' if name == 'bash' else 'optional by feature'
    tools['python'].update(version=sys.version.split()[0], category='required')
    tools['firstmate'].update(version='unknown (not inspected)', category='optional by feature')
    tools.pop('provider')
    for name in ('codex', 'claude'):
        tools[name] = {'status': 'available' if shutil.which(name) else 'missing',
                       'version': tool_version(name), 'category': 'optional by feature',
                       'required_for': 'native provider hooks and live relay'}
    relay_available = not problems and sys.platform in ('linux', 'darwin')
    relay_diagnostic = None if relay_available or sys.platform in ('linux', 'darwin') else {
        'code': 'unsupported_platform', 'message': 'Relay supports Linux and macOS'}
    print(json.dumps({'ok': not args.require_relay or relay_available, 'version': VERSION,
                      'vendor_verified': True, 'installed': installed,
                      'runtime_comparison': comparison,
                      'planning': 'available', 'relay': 'prerequisites present' if relay_available else 'unavailable',
                      'relay_diagnostic': relay_diagnostic,
                      'diagnostics': problems, 'platform': platform, 'warnings': warnings, 'tools': tools, 'automatic_default': 'disabled',
                      'activation': 'unverified; native hook trust and skill discovery require separate checks',
                      'language': args.language}, indent=2))
    return 2 if args.require_relay and not relay_available else 0


def stage_runtime(dest, args):
    """Copy this checkout's distribution beside dest and swap it in."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.install-', dir=dest.parent) as temporary:
        staged = Path(temporary) / 'runtime'
        staged.mkdir()
        for part in PARTS:
            source = ROOT / part
            if source.is_dir():
                shutil.copytree(source, staged / part, ignore=shutil.ignore_patterns(*DISTRIBUTION_EXCLUDES))
            else:
                shutil.copyfile(source, staged / part)
        record = {'version': VERSION, 'home': str(args.home) if args.home else None,
                  'harness': args.harness, 'source_root': str(ROOT), 'files': digest(staged)}
        (staged / 'installation.json').write_text(json.dumps(record, indent=2)+'\n')
        if not dest.exists():
            staged.rename(dest)
            return
        # Running relays keep the files they opened; new calls read the
        # upgraded runtime. The previous copy goes with the temporary directory.
        previous = Path(temporary) / 'previous'
        dest.rename(previous)
        try:
            staged.rename(dest)
        except OSError:
            previous.rename(dest)
            raise


def installation(args):
    dest = runtime()
    if args.home:
        problems = home_problems(args.home)
        if problems:
            raise RuntimeError('; '.join(problems))
    sys.path.insert(0, str(ROOT / 'planning/lib'))
    from core import bundle
    bundle()
    if dest.is_symlink() or dest.resolve() != dest:
        raise RuntimeError('Runtime destination contains a symlink; choose a plain XDG_DATA_HOME')
    if dest.exists():
        state = dest / 'installation.json'
        if not state.is_file():
            raise RuntimeError('Existing runtime is unmanaged or changed; inspect it before installing')
        record = json.loads(state.read_text())
        installed_files = digest(dest)
        source_files = distribution_digest(ROOT)
        # Upgrade in place only when every installed file is either the
        # recorded release or this checkout's version: nothing else is lost.
        if any(installed not in (record['files'].get(name), source_files.get(name))
               for name, installed in installed_files.items()):
            raise RuntimeError('Existing runtime is unmanaged or changed; inspect it before installing')
        if record.get('harness') != args.harness:
            raise RuntimeError('A different harness is installed; uninstall before switching')
        if record.get('home') != (str(args.home) if args.home else None):
            raise RuntimeError('Existing installation belongs to a different home; uninstall it before switching')
        if (installed_files != source_files or record['files'] != installed_files
                or record.get('source_root') != str(ROOT)):
            stage_runtime(dest, args)
            print('Upgraded the installed runtime from this checkout.')
    else:
        stage_runtime(dest, args)
    # Always invoke the installed copy; hooks and skills survive a renamed or removed source clone.
    run(sys.executable, dest / 'planning/bin/install-skills', 'install')
    from common import installation as planning_state
    from config import load, save
    preferences = load(planning_state())
    if getattr(args, 'language_given', True) or 'language' not in preferences:
        preferences['language'] = args.language
    save(planning_state(), preferences)
    print('Installed planning and relay-lite. Register relay-check as a Stop hook to enable automatic relays.')
    return doctor(args)


def uninstallation(args):
    dest = runtime()
    state = dest / 'installation.json'
    if not state.is_file():
        raise RuntimeError('No managed installation found in XDG_DATA_HOME')
    record = json.loads(state.read_text())
    if record['files'] != digest(dest):
        raise RuntimeError('Installed runtime changed; refusing to remove modified files')
    if args.home and str(args.home) != record.get('home'):
        raise RuntimeError('--home does not match the installation record')
    run(sys.executable, dest / 'planning/bin/install-skills', 'uninstall', '--dry-run')
    run(sys.executable, dest / 'planning/bin/install-skills', 'uninstall')
    shutil.rmtree(dest)
    print('Uninstalled managed hooks, skills and runtime. Private configuration, history and project artifacts are retained.')
    return 0


def entry():
    if sys.argv[1:] == ['--version']:
        print('Firstmate Extensions ' + VERSION)
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('install', 'uninstall', 'doctor'))
    parser.add_argument('--home', type=lambda p: Path(p).expanduser().resolve(), default=os.environ.get('FM_HOME'))
    parser.add_argument('--harness', choices=('codex', 'claude'), default='codex')
    parser.add_argument('--require-relay', action='store_true')
    parser.add_argument('--language', choices=('en', 'es'))
    args = parser.parse_args()
    # An upgrade keeps the configured planning language unless one is given.
    args.language_given = args.language is not None or 'FM_EXTENSION_LANGUAGE' in os.environ
    args.language = args.language or os.environ.get('FM_EXTENSION_LANGUAGE', 'en')
    try:
        return {'install': installation, 'uninstall': uninstallation, 'doctor': doctor}[args.action](args)
    except (OSError, ValueError, RuntimeError, PlanningError, subprocess.TimeoutExpired) as exc:
        print(f'Firstmate Extensions: {exc}', file=sys.stderr)
        return 2

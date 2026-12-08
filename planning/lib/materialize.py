"""Guarded offline projection with preview binding, write-ahead journal and rollback."""
import base64
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from common import PlanningError, atomic, locked, read_json, sha
from core import bundle
import policy as project_policy
from preparation_records import directory, receipt
from project_registry import fingerprint


# Paths come from the pinned bundle, or from rollback entries checked against it.
@contextmanager
def managed_parent(root, name, create=False):
    rel = Path(name)
    if rel.is_absolute() or '..' in rel.parts or not rel.parts or rel.parts[0] not in ('.specify', '.agents', '.claude'):
        raise PlanningError('Unsafe managed path in receipt; restore private state before continuing')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in rel.parts[:-1]:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd, rel.name
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise PlanningError(f'Symlink or non-directory in managed path: {name}') from exc
        raise
    finally:
        os.close(fd)


def read_file(root, name):
    try:
        with managed_parent(root, name) as (parent, leaf):
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(leaf, flags, dir_fd=parent)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    raise PlanningError(f'Expected a regular file: {name}')
                with os.fdopen(fd, 'rb', closefd=False) as stream:
                    return stream.read(), info
            finally:
                os.close(fd)
    except FileNotFoundError:
        return None, None


def skill_aliases(root):
    # The harnesses may share one real skill directory. Only a direct relative
    # link between these two roots may redirect managed files.
    directories = ('.agents/skills', '.claude/skills')
    real = set()
    aliases = {}
    for name, peer in (directories, directories[::-1]):
        try:
            with managed_parent(root, name) as (parent, leaf):
                mode = os.stat(leaf, dir_fd=parent, follow_symlinks=False).st_mode
                if stat.S_ISDIR(mode):
                    real.add(name)
                elif stat.S_ISLNK(mode) and Path(os.readlink(leaf, dir_fd=parent)) == Path('..') / peer:
                    aliases[name] = peer
                else:
                    raise PlanningError(f'Symlink or non-directory in skill directory: {name}; use a real directory or a direct link to {peer}')
        except FileNotFoundError:
            continue
    if not set(aliases.values()) <= real:
        raise PlanningError('Symlink in skill directory must point to an existing real peer directory')
    return aliases


def project_assets(root):
    pin, assets = bundle()
    aliases = skill_aliases(root)
    files = {}
    for name, asset in assets.items():
        directory, _, suffix = name.partition('/skills/')
        source = directory + '/skills'
        dest = f'{aliases[source]}/{suffix}' if source in aliases else name
        if dest in files and files[dest] != asset:
            raise PlanningError(f'Conflicting managed files share a destination: {dest}')
        files[dest] = asset
    return pin, files, aliases


def inspect_core_tree(root):
    # This tree also contains integration machinery and policy read by the core.
    path = root / '.specify'
    if path.is_symlink():
        raise PlanningError(f'Symlink in integration tree: {path}; review it before preparing')
    for item in path.rglob('*'):
        if item.is_symlink():
            raise PlanningError(f'Symlink in integration tree: {item}; review it before preparing')


def check_layout(record, aliases):
    if record.get('skill_aliases', {}) != aliases:
        raise PlanningError('Managed skill directory layout changed; restore the reviewed layout before continuing')


def preview(root, key):
    pin, assets, aliases = project_assets(root)
    inspect_core_tree(root)
    pol = project_policy.inspect(root)
    project_policy.enforce(pol, 'speckit')
    old = receipt(key)
    managed = set(assets)
    # Existing authored constitution is retained; unknown integration machinery is a conflict.
    integration = root / '.specify'
    if integration.exists():
        for item in integration.rglob('*'):
            if item.is_file() and not str(item.relative_to(root)).startswith('.specify/memory/') and str(item.relative_to(root)) not in managed:
                raise PlanningError(f'Unknown existing integration file: {item.relative_to(root)}; preserve and reconcile it before preparing')
    if key and read_json(directory(key) / 'journal.json'):
        raise PlanningError('Unfinished preparation journal; run speckit rollback for this project, then retry preview')
    if old and old['digest'] != pin['digest']:
        raise PlanningError('Project uses a different core pin; retain its environment and perform a reviewed three-way upgrade')
    if old:
        check_layout(old, aliases)
    changes = []
    for name, (data, mode) in assets.items():
        record = old['files'].get(name) if old else None
        content, info = read_file(root, name)
        current = sha(content) if info else None
        if info and (not record or current != record['sha256'] or (info.st_mode & 0o777) != record['mode']):
            raise PlanningError(f'Unmanaged or modified core file: {name}; preserve it and reconcile the conflict before preparation')
        if record and current is None:
            raise PlanningError(f'Managed core file missing: {name}; restore it or use explicit rollback before preparing')
        changes.append({'path': name, 'action': 'keep' if info else 'create',
                        'before': current, 'after': sha(data), 'mode': mode})
    if shutil.disk_usage(root).free < sum(len(data) for data, mode in assets.values()) * 4 + 1024 * 1024:
        raise PlanningError('Insufficient free space for staging and backup; free space and retry')
    if not os.access(root, os.W_OK):
        raise PlanningError('Project is not writable; use dry-run only until project modification is authorized')
    result = {'schema': 1, 'project': str(root), 'project_id': key, 'project_identity': fingerprint(root), 'core': pin,
              'network_required': False, 'policy': pol, 'changes': changes,
              'harnesses': ['codex', 'claude'], 'trust': 'not-granted',
              'delivery_required': True, 'retained': ['authored specs, plans, decisions, constitution and instructions']}
    if aliases:
        result['skill_aliases'] = aliases
    result['preview_digest'] = sha(json.dumps(result, sort_keys=True).encode())
    return result, assets


def smoke(assets):
    """Exercise the checked core in a disposable project using the pinned bytes."""
    Path.home().mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.core-probe-', dir=Path.home()) as tmp:
        probe = Path(tmp)
        for name, (data, mode) in assets.items():
            if name.startswith(('.specify/scripts/', '.specify/templates/')):
                path = probe / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                path.chmod(mode)
        env = {**os.environ, 'SPECIFY_FEATURE_DIRECTORY': str(probe / 'specs/probe'),
               'SPECIFY_FEATURE_NO_PERSIST': '1', 'PYTHONDONTWRITEBYTECODE': '1'}
        for stage in ('specify', 'clarify', 'plan', 'tasks', 'analyze', 'prerequisites'):
            proc = subprocess.run([sys.executable, str(probe / '.specify/scripts/python/core.py'), stage, '--json'],
                                  env=env, capture_output=True, text=True, timeout=10)
            if proc.returncode:
                raise PlanningError(f'Core probe failed at {stage}: {proc.stderr.strip()}; inspect adapter before retrying')
            json.loads(proc.stdout)
        proc = subprocess.run(['bash', str(probe / '.specify/scripts/bash/check-prerequisites.sh'), '--json'],
                              env=env, capture_output=True, text=True, timeout=10)
        if proc.returncode:
            raise PlanningError(f'Prerequisite wrapper probe failed: {proc.stderr.strip()}')
        json.loads(proc.stdout)
        if (probe / '.specify/feature.json').exists():
            raise PlanningError('Core probe unexpectedly persisted shared feature selection')


def verify_files(root, assets, record):
    if set(record['files']) != set(assets):
        raise PlanningError('Core receipt differs from the managed files; inspect private state')
    for name, (data, mode) in assets.items():
        current, info = read_file(root, name)
        expected = sha(data)
        if (info is None or sha(current) != expected or info.st_mode & 0o777 != mode
                or record['files'][name] != {'sha256': expected, 'mode': mode}):
            raise PlanningError(f'Core verification failed: {name}; restore the managed file or explicitly rollback')


def verified(pin):
    return {'state': 'verified', 'version': pin['version'], 'digest': pin['digest'],
            'prepared': True, 'trusted': 'unknown', 'native_discovery': 'unverified',
            'skills_present': ['codex', 'claude'], 'network_required': False}


def verify(root, key, probe=True):
    pin, assets, aliases = project_assets(root)
    inspect_core_tree(root)
    old = receipt(key)
    if not old or old['digest'] != pin['digest']:
        raise PlanningError('Core unavailable for this project; run speckit prepare --dry-run, review, then apply its preview')
    if read_json(directory(key) / 'journal.json'):
        raise PlanningError('Preparation journal is pending; rollback it before verifying')
    check_layout(old, aliases)
    verify_files(root, assets, old)
    project_policy.enforce(project_policy.inspect(root), 'speckit')
    if probe:
        smoke(assets)
    check_layout(old, skill_aliases(root))
    return verified(pin)


def create_file(root, name, data, mode, created=None):
    with managed_parent(root, name, create=True) as (parent, leaf):
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with os.fdopen(os.open(leaf, flags, 0o600, dir_fd=parent), 'wb') as stream:
            if created is not None:
                created[name] = os.fstat(stream.fileno())
            stream.write(data)
            os.fchmod(stream.fileno(), mode)


def restore(root, journal, assets, created=None):
    # Validate the complete rollback before removing any file. Refuse user edits.
    if (not isinstance(journal, dict) or journal.get('schema') != 1
            or set(journal.get('files', {})) != set(assets)):
        raise PlanningError('Invalid rollback journal; restore its private backup before retrying')
    allowed_dirs = {str(parent) for name in assets for parent in Path(name).parents if str(parent) != '.'}
    if any(name not in allowed_dirs for name in journal.get('created_dirs', [])):
        raise PlanningError('Invalid rollback directory; restore the private journal')
    for name, entry in journal['files'].items():
        if entry.get('after') != sha(assets[name][0]):
            raise PlanningError('Rollback digest differs from pinned ownership; inspect private state')
    pending = []
    for name, entry in journal['files'].items():
        if created is not None and name not in created:
            continue
        content, info = read_file(root, name)
        before = base64.b64decode(entry['before']) if entry['before'] is not None else None
        if info is None or (content == before and info.st_mode & 0o777 == entry['mode']):
            if info is None and before is not None:
                pending.append((name, info, before, entry['mode']))
            continue
        if (sha(content) != entry['after'] or info.st_mode & 0o777 != assets[name][1]
                or (created is not None and not os.path.samestat(created[name], info))):
            raise PlanningError(f'Rollback preserves modified file: {name}; reconcile it and retry rollback')
        pending.append((name, info, before, entry['mode']))
    for name, info, before, mode in pending:
        if info is not None:
            with managed_parent(root, name) as (parent, leaf):
                current = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
                if not os.path.samestat(info, current) or info.st_ctime_ns != current.st_ctime_ns:
                    raise PlanningError(f'Managed file changed during rollback: {name}')
                os.unlink(leaf, dir_fd=parent)
        if before is not None:
            create_file(root, name, before, mode)
    for name in sorted(journal.get('created_dirs', []), key=lambda n: len(Path(n).parts), reverse=True):
        try:
            with managed_parent(root, name) as (parent, leaf):
                os.rmdir(leaf, dir_fd=parent)
        except OSError:
            pass  # Authored additions keep their parent directories.


def prepare(root, key, expected, delivery, review):
    state = directory(key)
    with locked(state):
        plan, assets = preview(root, key)
        # A first preview has no assigned ID; bind to root identity instead.
        comparison = dict(plan, project_id=None)
        comparison.pop('preview_digest')
        unregistered_digest = sha(json.dumps(comparison, sort_keys=True).encode())
        if expected not in (plan['preview_digest'], unregistered_digest):
            raise PlanningError('Preview changed or missing; run prepare --dry-run again and review the exact diff')
        if plan['policy']['review_required'] and review != plan['policy']['digest']:
            raise PlanningError('Project policy review required; read the preview policy files and pass --policy-review DIGEST')
        if not delivery:
            raise PlanningError('Pass --delivery-mode under the worker authority; a preference does not authorize project writes')
        if all(c['action'] == 'keep' for c in plan['changes']):
            return verify(root, key)
        old = receipt(key)
        journal = {'schema': 1, 'state': 'preparing', 'root': str(root), 'files': {},
                   'created_dirs': [], 'previous_receipt': old, 'delivery_mode': delivery}
        if 'skill_aliases' in plan:
            journal['skill_aliases'] = plan['skill_aliases']
        for change in plan['changes']:
            name = change['path']
            content, info = read_file(root, name)
            if ((sha(content) if info else None) != change['before']
                    or (info and info.st_mode & 0o777 != old['files'][name]['mode'])):
                raise PlanningError(f'Managed file changed after preview: {name}; review a new preview')
            journal['files'][name] = {'before': base64.b64encode(content).decode() if info else None,
                                      'mode': info.st_mode & 0o777 if info else change['mode'],
                                      'after': change['after']}
            parent = (root / name).parent
            while parent != root and not parent.exists():
                rel = str(parent.relative_to(root))
                if rel not in journal['created_dirs']:
                    journal['created_dirs'].append(rel)
                parent = parent.parent
        check_layout(plan, skill_aliases(root))
        atomic(state / 'journal.json', journal)
        created = {}
        try:
            # Staging shares the project filesystem; the private journal retains the backup.
            with tempfile.TemporaryDirectory(prefix='.core-stage-', dir=root) as tmp:
                staging = Path(tmp)
                for name, (data, mode) in assets.items():
                    staged = staging / name
                    staged.parent.mkdir(parents=True, exist_ok=True)
                    staged.write_bytes(data)
                    staged.chmod(mode)
                for change in plan['changes']:
                    if change['action'] == 'create':
                        # Exclusive creation prevents overwriting a file that appeared since preflight.
                        create_file(root, change['path'], (staging / change['path']).read_bytes(),
                                    change['mode'], created)
            record = {'schema': 1, 'state': 'verified', 'digest': plan['core']['digest'],
                      'version': plan['core']['version'], 'root': str(root), 'delivery_mode': delivery,
                      'files': {c['path']: {'sha256': c['after'], 'mode': c['mode']} for c in plan['changes']}}
            if 'skill_aliases' in plan:
                record['skill_aliases'] = plan['skill_aliases']
            inspect_core_tree(root)
            verify_files(root, assets, record)
            project_policy.enforce(project_policy.inspect(root), 'speckit')
            smoke(assets)
            check_layout(plan, skill_aliases(root))
            atomic(state / 'receipt.json', record)
            # Keep exact pre-state as the explicit rollback receipt; active journal is removed last.
            atomic(state / 'backup.json', journal)
            (state / 'failure.json').unlink(missing_ok=True)
            (state / 'journal.json').unlink()
            return verified(plan['core'])
        except Exception as exc:
            try:
                restore(root, journal, assets, created)
                if old:
                    atomic(state / 'receipt.json', old)
                else:
                    (state / 'receipt.json').unlink(missing_ok=True)
                (state / 'journal.json').unlink()
            finally:
                atomic(state / 'failure.json', {'state': 'failed', 'cause': str(exc)})
            raise


def rollback(root, key):
    if not key:
        raise PlanningError('Project has no managed preparation; inspect planning status')
    state = directory(key)
    with locked(state):
        journal = read_json(state / 'journal.json') or read_json(state / 'backup.json')
        if not journal:
            raise PlanningError('No rollback backup; preserve authored files and inspect planning status')
        # A moved project is accepted only through registry relocation; the ID still owns its files.
        _, assets, aliases = project_assets(root)
        if not isinstance(journal, dict):
            raise PlanningError('Invalid rollback journal; restore its private backup before retrying')
        check_layout(journal, aliases)
        restore(root, journal, assets)
        if journal['previous_receipt']:
            atomic(state / 'receipt.json', journal['previous_receipt'])
        else:
            (state / 'receipt.json').unlink(missing_ok=True)
        for name in ('journal.json', 'backup.json', 'failure.json'):
            (state / name).unlink(missing_ok=True)
    return {'state': 'rolled-back', 'retained': 'All authored files and mode preferences; speckit is pending until prepared again'}

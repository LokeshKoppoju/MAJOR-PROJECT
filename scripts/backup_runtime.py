"""Encrypt SQLite snapshots and verify or restore them to a new offline directory."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import getpass
import hashlib
import hmac
import json
import os
import re
from pathlib import Path

from scripts.hyderabad_demo import FACILITIES
from scripts.facility_registry import configured_facilities
import secrets
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import warnings

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

DATABASES = (
    'users.sqlite', 'network/network.sqlite', 'pac.sqlite',
    'parking/pms_PARK-001.sqlite', 'parking/pms_PARK-002.sqlite',
)
_PMS_TABLES = frozenset({'parking_slots', 'reservations', 'parking_sessions', 'payments'})
SCHEMAS = {
    'users.sqlite': frozenset({'users', 'sessions', 'approvals'}),
    'network/network.sqlite': frozenset({'facilities', 'facility_credentials'}),
    'pac.sqlite': frozenset({'consumed_nonces', 'command_execution_journal', 'controller_states'}),
    'parking/pms_PARK-001.sqlite': _PMS_TABLES,
    'parking/pms_PARK-002.sqlite': _PMS_TABLES,
}
EXTRA_DATABASES = tuple(f'parking/pms_{f.parking_id}.sqlite' for f in FACILITIES[2:])
SCHEMAS.update(dict.fromkeys(EXTRA_DATABASES, _PMS_TABLES))
VERSION = 1
MAGIC = b'PFB1'
BLOCK = 1024 * 1024
CONTEXT = b'ParkFlow runtime backup v1:'


class BackupError(ValueError):
    pass


def _directory(path: Path):
    if not path.is_dir() or path.is_symlink():
        raise BackupError('An expected directory is missing or is a symbolic link')


def _file(path: Path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise BackupError('A required file is not a regular, unlinked member')
    return info.st_size


def _fresh_directory(path: Path):
    _directory(path.parent)
    try:
        path.mkdir(mode=0o700)
    except FileExistsError as exc:
        raise BackupError('Destination exists; choose an unused directory') from exc


def _open_private(path: Path):
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
    return os.fdopen(fd, 'wb')


def _write_json(path, value):
    with _open_private(path) as output:
        output.write(json.dumps(value, sort_keys=True, separators=(',', ':')).encode('ascii'))
        output.flush()
        os.fsync(output.fileno())


def _read_json(path, max_bytes):
    if _file(path) > max_bytes:
        raise BackupError('Bundle metadata exceeds the size limit')
    with path.open('rb') as f:
        return json.loads(f.read(max_bytes + 1))


def _key(passphrase, salt):
    if not isinstance(passphrase, str) or not 14 <= len(passphrase) <= 2048:
        raise BackupError('Use a backup passphrase of at least 14 characters')
    return hashlib.scrypt(passphrase.encode('utf-8'), salt=salt, n=32768, r=8, p=1, maxmem=64 * 1024**2, dklen=32)


def _safe_sqlite(path, *, readonly):
    return sqlite3.connect(path.resolve().as_uri() + ('?mode=ro' if readonly else '?mode=rw'),
                           uri=True, timeout=4)


def _integrity(database, relative):
    result = database.execute('PRAGMA integrity_check').fetchall()
    if result != [('ok',)]:
        raise BackupError('SQLite integrity verification failed')
    tables = {item[0] for item in database.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    required = SCHEMAS.get(relative, _PMS_TABLES)
    if not required <= tables:
        raise BackupError('A database does not match the expected ParkFlow component schema')


def _snapshot(src, dst, relative):
    end = time.monotonic() + 120
    def progress(_status, _left, _total):
        if time.monotonic() > end:
            raise BackupError('A database snapshot exceeded the time limit')
    with _open_private(dst):
        pass
    with closing(_safe_sqlite(src, readonly=True)) as source, closing(_safe_sqlite(dst, readonly=False)) as target:
        source.backup(target, pages=128, progress=progress, sleep=.05)
        target.execute('PRAGMA journal_mode=DELETE')
        _integrity(target, relative)


def _cipher(key, nonce, label, tag=None):
    cipher = Cipher(algorithms.AES(key), modes.GCM(nonce, tag))
    obj = cipher.encryptor() if tag is None else cipher.decryptor()
    obj.authenticate_additional_data(CONTEXT + label.encode('ascii'))
    return obj


def _encrypt(src, dst, key, label):
    nonce = secrets.token_bytes(12)
    enc = _cipher(key, nonce, label)
    digest = hashlib.sha256()
    size = 0
    with src.open('rb') as inp, _open_private(dst) as out:
        out.write(MAGIC + nonce)
        for block in iter(lambda: inp.read(BLOCK), b''):
            digest.update(block)
            size += len(block)
            out.write(enc.update(block))
        out.write(enc.finalize())
        out.write(enc.tag)
        out.flush()
        os.fsync(out.fileno())
    return {'sha256': digest.hexdigest(), 'bytes': size}


def _decrypt(src, dst, key, label, *, max_bytes=None):
    size = _file(src) - 32
    if size < 0 or max_bytes is not None and size > max_bytes:
        raise BackupError('Invalid encrypted member length')
    digest = hashlib.sha256()
    with src.open('rb') as inp, _open_private(dst) as out:
        header = inp.read(16)
        if header[:4] != MAGIC:
            raise BackupError('Invalid encrypted member header')
        inp.seek(-16, os.SEEK_END)
        dec = _cipher(key, header[4:], label, inp.read(16))
        inp.seek(16)
        remaining = size
        while remaining:
            cipherbytes = inp.read(min(remaining, BLOCK))
            if not cipherbytes:
                raise BackupError('Truncated encrypted member')
            remaining -= len(cipherbytes)
            block = dec.update(cipherbytes)
            digest.update(block)
            out.write(block)
        try:
            out.write(dec.finalize())
        except InvalidTag as exc:
            raise BackupError('Backup authentication failed: wrong passphrase or damaged bundle') from exc
    return {'sha256': digest.hexdigest(), 'bytes': size}


def _inside(path, parent):
    return path.resolve().is_relative_to(parent.resolve())


def _validate_sources(runtime, databases):
    _directory(runtime)
    for relative in databases:
        source = runtime / relative
        _directory(source.parent)
        _file(source)
        for suffix in ('-wal', '-shm', '-journal'):
            sidecar = Path(str(source) + suffix)
            if sidecar.exists() or sidecar.is_symlink():
                _file(sidecar)


def backup_runtime(runtime: Path, output: Path, passphrase: str, *, quiesced=False, scratch_parent=None):
    if _inside(output, runtime):
        raise BackupError('Use a backup directory outside the runtime directory')
    # The original five-file backup remains readable. Once any expanded PMS
    # exists, require the whole expanded profile so no garage is silently omitted.
    expanded = any((runtime / name).exists() or (runtime / name).is_symlink() for name in EXTRA_DATABASES)
    custom = tuple(sorted(f'parking/pms_{f.parking_id}.sqlite'
                          for f in configured_facilities(runtime/'users.sqlite')[len(FACILITIES):]))
    databases = (DATABASES + EXTRA_DATABASES if expanded or custom else DATABASES) + custom
    _validate_sources(runtime, databases)
    scratch_parent = scratch_parent if scratch_parent is not None else output.parent
    _directory(scratch_parent)
    if _inside(scratch_parent, runtime):
        raise BackupError('Use a private scratch directory outside the runtime directory')
    salt = secrets.token_bytes(16)
    key = _key(passphrase, salt)
    _fresh_directory(output)
    files = {}
    with tempfile.TemporaryDirectory(prefix='.snapshot-', dir=scratch_parent) as name:
        scratch = Path(name)
        for index, relative in enumerate(databases):
            raw = scratch / 'snapshot.sqlite'
            _snapshot(runtime / relative, raw, relative)
            files[relative] = _encrypt(raw, output / f'{index}.gcm', key, relative)
            raw.unlink()
        manifest = {
            'version': VERSION, 'created_utc': datetime.now(timezone.utc).isoformat(),
            'operator_declared_quiesced': quiesced, 'files': files,
        }
        raw_manifest = scratch / 'manifest.json'
        _write_json(raw_manifest, manifest)
        _encrypt(raw_manifest, output / 'manifest.gcm', key, 'manifest')
    # Completeness marker is written last. Source databases are opened read-only.
    _write_json(output / 'bundle.json', {'format': VERSION, 'salt': salt.hex()})
    return manifest


def _verified(bundle, scratch, passphrase):
    _directory(bundle)
    header = _read_json(bundle / 'bundle.json', 1024)
    if type(header) is not dict or set(header) != {'format', 'salt'} or header['format'] != VERSION:
        raise BackupError('Unsupported backup bundle header')
    try:
        salt = bytes.fromhex(header['salt'])
    except (TypeError, ValueError) as exc:
        raise BackupError('Invalid backup salt') from exc
    if len(salt) != 16:
        raise BackupError('Invalid backup salt')
    key = _key(passphrase, salt)
    raw_manifest = scratch / 'manifest.json'
    _decrypt(bundle / 'manifest.gcm', raw_manifest, key, 'manifest', max_bytes=65536)
    manifest = _read_json(raw_manifest, 65536)
    if (type(manifest) is not dict or manifest.get('version') != VERSION
            or type(manifest.get('files')) is not dict):
        raise BackupError('Backup package does not contain the expected database set')
    entries = set(manifest['files'])
    expanded = set(DATABASES + EXTRA_DATABASES)
    custom = tuple(sorted(entries - expanded))
    if entries != set(DATABASES) and (not expanded <= entries or any(
        not re.fullmatch(r'parking/pms_PARK-(?:01[3-9]|0[2-9][0-9]|[1-9][0-9]{2})\.sqlite', key) for key in custom
    )):
        raise BackupError('Backup package does not contain the expected database set')
    databases = DATABASES if entries == set(DATABASES) else DATABASES + EXTRA_DATABASES + custom
    for index, relative in enumerate(databases):
        output = scratch / relative
        output.parent.mkdir(mode=0o700, exist_ok=True)
        expected = manifest['files'][relative]
        if (type(expected) is not dict or set(expected) != {'bytes', 'sha256'}
                or type(expected['bytes']) is not int or expected['bytes'] <= 0
                or type(expected['sha256']) is not str or not re.fullmatch(r'[0-9a-f]{64}', expected['sha256'])):
            raise BackupError('Invalid backup database manifest metadata')
        actual = _decrypt(bundle / f'{index}.gcm', output, key, relative, max_bytes=expected['bytes'])
        if actual['bytes'] != expected['bytes'] or not hmac.compare_digest(actual['sha256'], expected['sha256']):
            raise BackupError('Restored database digest does not match')
        with closing(_safe_sqlite(output, readonly=True)) as database:
            _integrity(database, relative)
    registered = tuple(sorted(f'parking/pms_{f.parking_id}.sqlite'
                              for f in configured_facilities(scratch/'users.sqlite')[len(FACILITIES):]))
    if custom != registered:
        raise BackupError('Facility registry and backed-up databases do not match')
    return manifest


def verify_runtime(bundle: Path, passphrase: str, *, scratch_parent: Path):
    _directory(scratch_parent)
    with tempfile.TemporaryDirectory(prefix='.verify-', dir=scratch_parent) as name:
        return _verified(bundle, Path(name), passphrase)


def restore_runtime(bundle: Path, runtime: Path, passphrase: str):
    if _inside(runtime, bundle) or _inside(bundle, runtime):
        raise BackupError('Backup and new runtime directories must be separate')
    _directory(runtime.parent)
    if runtime.exists() or runtime.is_symlink():
        raise BackupError('Destination exists; restore requires an unused offline directory')
    with tempfile.TemporaryDirectory(prefix='.restore-', dir=runtime.parent) as name:
        scratch = Path(name)
        manifest = _verified(bundle, scratch, passphrase)
        _fresh_directory(runtime)
        for relative in manifest["files"]:
            src, dst = scratch / relative, runtime / relative
            dst.parent.mkdir(mode=0o700, exist_ok=True)
            with src.open('rb') as inp, _open_private(dst) as out:
                shutil.copyfileobj(inp, out, BLOCK)
                out.flush()
                os.fsync(out.fileno())
            # Verify the installed copy too, not just the verified staging file.
            with dst.open('rb') as inp:
                if not hmac.compare_digest(hashlib.file_digest(inp, 'sha256').hexdigest(),
                                           manifest['files'][relative]['sha256']):
                    raise BackupError('Installed restore digest does not match; do not start this directory')
    return manifest


def _password(confirm=False):
    if not sys.stdin.isatty():
        raise BackupError('Use an interactive terminal; backup passwords are never read from pipes, flags, or environment')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        value = getpass.getpass('Backup passphrase: ')
        if confirm and value != getpass.getpass('Confirm backup passphrase: '):
            raise BackupError('Backup passphrases do not match')
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    backup = commands.add_parser('backup')
    backup.add_argument('--runtime', type=Path, required=True)
    backup.add_argument('--output', type=Path, required=True)
    backup.add_argument('--scratch-parent', type=Path, help='Existing private directory for temporary plaintext snapshots; defaults to the output parent')
    backup.add_argument('--quiesced', action='store_true', help='Assert that all ParkFlow writers were stopped before taking the backup')
    verify = commands.add_parser('verify')
    verify.add_argument('--backup', type=Path, required=True)
    verify.add_argument('--scratch-parent', type=Path, required=True, help='An existing private local directory for temporary decrypted files')
    restore = commands.add_parser('restore')
    restore.add_argument('--backup', type=Path, required=True)
    restore.add_argument('--runtime', type=Path, required=True, help='New, never-active destination directory')
    args = parser.parse_args(argv)
    try:
        password = _password(args.command == 'backup')
        if args.command == 'backup':
            result = backup_runtime(args.runtime, args.output, password, quiesced=args.quiesced,
                                    scratch_parent=args.scratch_parent)
        elif args.command == 'verify':
            result = verify_runtime(args.backup, password, scratch_parent=args.scratch_parent)
        else:
            result = restore_runtime(args.backup, args.runtime, password)
    except BackupError as exc:
        print(f'Backup operation failed: {exc}', file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError, getpass.GetPassWarning, EOFError):
        print('Backup operation failed: input, permissions, or SQLite error. Do not start an incomplete restore.', file=sys.stderr)
        return 1
    print(f"{args.command.capitalize()} verified {len(result['files'])} SQLite databases.")
    if not result.get('operator_declared_quiesced'):
        print('This is a per-database online snapshot, not a cross-service atomic recovery point.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

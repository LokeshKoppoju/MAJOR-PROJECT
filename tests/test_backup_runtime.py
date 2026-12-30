from contextlib import closing
import os
from pathlib import Path
import sqlite3

import pytest

from scripts.backup_runtime import (
    BackupError, DATABASES, SCHEMAS, backup_runtime, restore_runtime, verify_runtime,
)

PASSWORD = 'sample test passphrase for backup, not a real credential'


def populate(runtime):
    runtime.mkdir()
    for i, rel in enumerate(DATABASES):
        path = runtime / rel
        path.parent.mkdir(exist_ok=True)
        with closing(sqlite3.connect(path)) as db:
            for table in SCHEMAS[rel]:
                db.execute('CREATE TABLE "' + table + '" (id INTEGER)')
            db.execute('CREATE TABLE payload (value TEXT NOT NULL)')
            db.execute('INSERT INTO payload VALUES (?)', (f'private database value {i}',))
            db.commit()
    (runtime / '.env').write_text('EXAMPLE_PRIVATE_KEY=do-not-copy')
    (runtime / 'service.log').write_text('do-not-copy-log')


def test_online_wal_snapshot_is_encrypted_verified_and_cleanly_restored(tmp_path):
    runtime, bundle, restored = [tmp_path / name for name in ('runtime', 'bundle', 'restored')]
    populate(runtime)
    with closing(sqlite3.connect(runtime / 'users.sqlite')) as active:
        active.execute('PRAGMA journal_mode=WAL')
        active.execute('PRAGMA wal_autocheckpoint=0')
        active.execute("INSERT INTO payload VALUES ('latest value exists only in WAL')")
        active.commit()
        assert (runtime / 'users.sqlite-wal').stat().st_size > 0
        report = backup_runtime(runtime, bundle, PASSWORD)
        assert not report['operator_declared_quiesced']
        assert set(report['files']) == set(DATABASES)
        assert 'latest value exists only in WAL' in active.execute('SELECT value FROM payload ORDER BY rowid DESC').fetchone()[0]
    assert set(x.name for x in bundle.iterdir()) == {
        'bundle.json', 'manifest.gcm', *(f'{i}.gcm' for i in range(len(DATABASES))),
    }
    for file in bundle.iterdir():
        assert b'private database value' not in file.read_bytes()
        assert b'do-not-copy' not in file.read_bytes()
        if os.name != 'nt':
            assert file.stat().st_mode & 0o077 == 0
    assert verify_runtime(bundle, PASSWORD, scratch_parent=tmp_path) == report
    assert restore_runtime(bundle, restored, PASSWORD) == report
    assert {p.relative_to(restored).as_posix() for p in restored.rglob('*') if p.is_file()} == set(DATABASES)
    with closing(sqlite3.connect(restored / 'users.sqlite')) as db:
        assert db.execute('SELECT value FROM payload ORDER BY rowid').fetchall() == [
            ('private database value 0',), ('latest value exists only in WAL',),
        ]
    assert not list(tmp_path.glob('.verify-*')) and not list(tmp_path.glob('.restore-*'))


def test_tampered_bundle_or_wrong_password_never_writes_restore_target(tmp_path):
    runtime, bundle, restore = [tmp_path / name for name in ('runtime', 'bundle', 'restore')]
    populate(runtime)
    backup_runtime(runtime, bundle, PASSWORD, quiesced=True)
    with pytest.raises(BackupError, match='authentication failed'):
        restore_runtime(bundle, restore, PASSWORD + ' incorrect')
    assert not restore.exists()
    member = bundle / '4.gcm'
    with member.open('r+b') as f:
        f.seek(24)
        b = f.read(1)
        f.seek(24)
        f.write(bytes([b[0] ^ 1]))
    with pytest.raises(BackupError, match='authentication failed'):
        restore_runtime(bundle, restore, PASSWORD)
    assert not restore.exists()


def test_destination_must_be_new_and_separate(tmp_path):
    runtime, bundle = tmp_path / 'runtime', tmp_path / 'bundle'
    populate(runtime)
    with pytest.raises(BackupError, match='outside'):
        backup_runtime(runtime, runtime / 'new', PASSWORD)
    backup_runtime(runtime, bundle, PASSWORD)
    with pytest.raises(BackupError, match='Destination exists'):
        backup_runtime(runtime, bundle, PASSWORD)
    with pytest.raises(BackupError, match='unused offline'):
        restore_runtime(bundle, runtime, PASSWORD)
    with pytest.raises(BackupError, match='must be separate'):
        restore_runtime(bundle, bundle / 'new', PASSWORD)
    assert (runtime / '.env').read_text() == 'EXAMPLE_PRIVATE_KEY=do-not-copy'


@pytest.mark.skipif(os.name == 'nt', reason='Windows symlink creation depends on machine privileges')
def test_backup_rejects_linked_known_member_before_read(tmp_path):
    runtime, bundle = tmp_path / 'runtime', tmp_path / 'bundle'
    populate(runtime)
    path = runtime / DATABASES[0]
    external = tmp_path / 'outside.sqlite'
    path.rename(external)
    path.symlink_to(external)
    with pytest.raises(BackupError, match='not a regular'):
        backup_runtime(runtime, bundle, PASSWORD)
    assert not bundle.exists()


def test_missing_required_member_does_not_create_backup(tmp_path):
    runtime, bundle = tmp_path / 'runtime', tmp_path / 'bundle'
    populate(runtime)
    (runtime / DATABASES[-1]).unlink()
    with pytest.raises(FileNotFoundError):
        backup_runtime(runtime, bundle, PASSWORD)
    assert not bundle.exists()


def test_wrong_component_database_rejected_without_completion_marker(tmp_path):
    runtime, bundle = tmp_path / 'runtime', tmp_path / 'bundle'
    populate(runtime)
    with closing(sqlite3.connect(runtime / 'pac.sqlite')) as db:
        db.execute('DROP TABLE command_execution_journal')
        db.commit()
    with pytest.raises(BackupError, match='component schema'):
        backup_runtime(runtime, bundle, PASSWORD)
    assert not (bundle / 'bundle.json').exists()

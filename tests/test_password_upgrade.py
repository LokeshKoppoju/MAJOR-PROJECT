import secrets

from fastapi.testclient import TestClient

from application import main

PASSWORD = 'upgrade-test-password'


def test_legacy_scrypt_hash_is_upgraded_on_login(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'DB', tmp_path / 'users.sqlite')
    salt = secrets.token_hex(16)
    with TestClient(main.app) as client:
        with main.dbconn() as db:
            db.execute('INSERT INTO users VALUES (?,?,?,?,?)',
                       ('u1', 'old@test.invalid', salt, main.legacy_pwd(PASSWORD, salt), 'customer'))

        def stored():
            with main.dbconn() as db:
                return db.execute('SELECT password FROM users WHERE id=?', ('u1',)).fetchone()[0]

        def login(password):
            return client.post('/api/login', json={'email': 'old@test.invalid', 'password': password}).status_code

        assert login('wrong-password-here') == 401 and not stored().startswith('argon2id$')
        assert login(PASSWORD) == 200 and stored().startswith('argon2id$')
        assert login(PASSWORD) == 200 and login('wrong-password-here') == 401

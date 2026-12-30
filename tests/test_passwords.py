import secrets

from application.passwords import hash_password
from application.main import verify_password


def test_shared_password_primitive_matches_gateway_argon2id_verifier():
    password = "research-admin-password-123"
    salt = secrets.token_hex(16)
    stored = hash_password(password, salt)
    assert stored.startswith("argon2id$")
    assert verify_password(password, stored, salt)
    assert not verify_password("incorrect-password", stored, salt)

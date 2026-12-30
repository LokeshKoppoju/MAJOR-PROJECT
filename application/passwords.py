"""Password hashing primitives shared by the gateway and isolated test worlds."""
from argon2.low_level import Type, hash_secret_raw


def hash_password(password: str, salt: str) -> str:
    """Return the application's Argon2id encoding for an existing random hex salt."""
    return "argon2id$" + hash_secret_raw(
        password.encode("utf-8"), bytes.fromhex(salt), time_cost=2,
        memory_cost=19456, parallelism=1, hash_len=32, type=Type.ID,
    ).hex()

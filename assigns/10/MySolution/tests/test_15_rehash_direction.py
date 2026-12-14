"""Spec item 2 (password verification), API.md §5.4: re-hashing on sign-in only
ever strengthens a stored verifier.

Each test registers an account under one Argon2id configuration, then signs
in on the SAME database under another configuration (a restart with new
settings) and inspects the stored verifier through SQLite.

TEST_ONLY_HELPERS: none. Stored verifiers are only read (SELECT), never
written, by these tests.
"""

import sqlite3

import pytest
from argon2 import PasswordHasher, extract_parameters

from conftest import make_password
from studio_auth import AuthConfig
from studio_auth.passwords import Hasher

PW = make_password()


def stored_verifier(test_app, key):
    conn = sqlite3.connect(str(test_app.db_path))
    try:
        return conn.execute("SELECT verifier FROM accounts WHERE username_key = ?",
                            (key,)).fetchone()[0]
    finally:
        conn.close()


def register(test_app, username):
    api = test_app.client()
    api.bootstrap_csrf()
    assert api.register(username, PW).status_code == 202


def sign_in(test_app, username):
    api = test_app.client()
    api.bootstrap_csrf()
    return api.post("/auth/login", {"username": username, "password": PW})


def config(t, m, p=1):
    return AuthConfig(argon2_time_cost=t, argon2_memory_kib=m, argon2_parallelism=p)


def params(verifier):
    p = extract_parameters(verifier)
    return p.time_cost, p.memory_cost, p.parallelism


def test_stronger_stored_verifier_is_left_alone(make_app):
    strong = make_app(auth_config=config(3, 24576))
    register(strong, "strong")
    before = stored_verifier(strong, "strong")
    assert params(before) == (3, 24576, 1)

    weaker_config = make_app(db_path=strong.db_path, auth_config=config(2, 19456))
    assert sign_in(weaker_config, "strong").status_code == 200
    assert stored_verifier(weaker_config, "strong") == before  # byte for byte


def test_mixed_verifier_is_raised_where_weaker_and_kept_where_stronger(make_app):
    # Stored: more memory (65536) but lower time cost (2) than the new config.
    first = make_app(auth_config=config(2, 65536))
    register(first, "mixed")
    assert params(stored_verifier(first, "mixed")) == (2, 65536, 1)

    second = make_app(db_path=first.db_path, auth_config=config(3, 19456))
    assert sign_in(second, "mixed").status_code == 200
    after = stored_verifier(second, "mixed")
    # Time cost goes up to the config; memory is NOT lowered to the config.
    assert params(after) == (3, 65536, 1)
    assert PasswordHasher().verify(after, PW)

    # Now equal or stronger everywhere: the next sign-in leaves it alone.
    assert sign_in(second, "mixed").status_code == 200
    assert stored_verifier(second, "mixed") == after


def test_weaker_stored_verifier_is_upgraded_to_the_config(make_app):
    old = make_app()  # defaults: t=2, m=19456
    register(old, "older")
    new = make_app(db_path=old.db_path, auth_config=config(3, 24576))
    assert sign_in(new, "older").status_code == 200
    assert params(stored_verifier(new, "older")) == (3, 24576, 1)


def test_a_different_parallelism_alone_never_rehashes(make_app):
    first = make_app(auth_config=config(2, 19456, p=2))
    register(first, "lanes")
    before = stored_verifier(first, "lanes")
    assert params(before) == (2, 19456, 2)

    second = make_app(db_path=first.db_path, auth_config=config(2, 19456, p=1))
    assert sign_in(second, "lanes").status_code == 200
    assert stored_verifier(second, "lanes") == before


@pytest.mark.parametrize("stored, configured, expected", [
    ((2, 19456), (2, 19456), None),            # equal: keep
    ((3, 24576), (2, 19456), None),            # stronger: keep
    ((2, 19456), (3, 24576), (3, 24576)),      # weaker: raise to config
    ((2, 65536), (3, 19456), (3, 65536)),      # mixed: max of each
    ((4, 19456), (2, 24576), (4, 24576)),      # mixed the other way
])
def test_hasher_rehash_never_lowers_a_cost(stored, configured, expected):
    old = Hasher(*stored, 1).hash(PW)
    new = Hasher(*configured, 1).rehash(old, PW)
    if expected is None:
        assert new is None
    else:
        assert params(new)[:2] == expected
        assert PasswordHasher().verify(new, PW)

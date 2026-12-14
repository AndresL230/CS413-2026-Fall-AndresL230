"""Task 4 item 1: registration validation, duplicate usernames, password length,
blocklist, NFC normalization, and password change (API.md §5, §8.2, §8.6).

Everything goes through HTTP. The persistence boundary is checked by reading
the SQLite file directly (read-only SELECTs) to confirm what was stored.

Test-only helpers used in this file (see TEST_ONLY_HELPERS):
- monkeypatch spy on studio_auth.passwords.Hasher.hash (counts hash calls, the
  real hash still runs) to prove a too-long password is rejected before hashing.
"""

import re
import secrets
import sqlite3
import string
import unicodedata

import pytest
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from conftest import DEFAULT_PASSWORD, JSON, SESSION_COOKIE, assert_error, make_password
from studio_auth import passwords as pw_module

TEST_ONLY_HELPERS = [
    "test_password_over_256_rejected_before_any_hashing",  # monkeypatch spy on Hasher.hash
]

PW = DEFAULT_PASSWORD
PW2 = make_password("pw2")
ACCEPTED = {
    "status": "accepted",
    "message": "If this username is available, the account was created. Sign in to continue.",
}
USER_ID_RE = re.compile(r"usr_[0-9a-f]{16}")

# Letters that each compose with U+0301 (combining acute) into one NFC code point.
ACUTE_BASES = "aeiouyAEIOUYcnszCNSZ"


# ------------------------------------------------------------------ helpers

def rows(test_app, sql, params=()):
    """Read-only query on the live SQLite file (persistence boundary)."""
    conn = sqlite3.connect(str(test_app.db_path))
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def account_rows(test_app):
    return rows(test_app, "SELECT id, username, username_key, verifier, created_at "
                          "FROM accounts ORDER BY username_key")


def account(test_app, username_key):
    found = rows(test_app, "SELECT id, username, username_key, verifier, created_at "
                           "FROM accounts WHERE username_key = ?", (username_key,))
    return found[0] if found else None


def anon(test_app):
    api = test_app.client()
    api.bootstrap_csrf()
    return api


def register(api, username, password=PW, **kw):
    if api.csrf_token is None:
        api.bootstrap_csrf()
    return api.post("/auth/register", {"username": username, "password": password}, **kw)


def login_status(test_app, username, password):
    return anon(test_app).login(username, password).status_code


def sized_password(n, label="pw"):
    """A per-run random password of exactly n code points."""
    text = make_password(label)
    while len(text) < n:
        text += " " + secrets.token_urlsafe(24)
    text = text[:n]
    assert len(text) == n
    return text


def random_chars(alphabet, n):
    return "".join(secrets.choice(alphabet) for _ in range(n))


def decomposed(n):
    """n random letters with a combining acute accent: 2n code points, n after NFC."""
    bases = random_chars(ACUTE_BASES, n)
    text = "".join(c + "́" for c in bases)
    assert len(text) == 2 * n and len(unicodedata.normalize("NFC", text)) == n
    return text


def assert_accepted(r):
    assert r.status_code == 202, r.get_data(as_text=True)
    assert r.mimetype == JSON
    assert r.get_json() == ACCEPTED


def change_password(api, current, new, **kw):
    return api.put("/auth/password", {"current_password": current, "new_password": new}, **kw)


# ------------------------------------------------------------- registration

def test_register_returns_generic_202_stores_argon2id_and_sets_no_session(test_app):
    api = anon(test_app)
    r = register(api, "Ada_Lovelace")
    assert_accepted(r)
    assert not any(h.startswith(SESSION_COOKIE + "=") for h in r.headers.getlist("Set-Cookie"))
    assert api.cookie() is None

    (uid, username, key, verifier, created_at), = account_rows(test_app)
    assert USER_ID_RE.fullmatch(uid)
    assert (username, key) == ("Ada_Lovelace", "ada_lovelace")
    assert verifier.startswith("$argon2id$v=19$m=19456,t=2,p=1$")
    assert PW not in verifier
    assert PasswordHasher().verify(verifier, PW)
    assert created_at


def test_registration_does_not_sign_in(test_app):
    api = anon(test_app)
    assert_accepted(register(api, "nosignin"))
    assert_error(api.get("/auth/me"), 401, "authentication_required")


def test_username_is_trimmed_and_display_spelling_is_kept(test_app):
    api = anon(test_app)
    assert_accepted(register(api, "  \tAda-Lovelace_1 \n"))
    _, username, key, _, _ = account(test_app, "ada-lovelace_1")
    assert (username, key) == ("Ada-Lovelace_1", "ada-lovelace_1")
    for spelling in ("ada-lovelace_1", "ADA-LOVELACE_1", "  Ada-Lovelace_1  "):
        r = anon(test_app).login(spelling, PW)
        assert r.status_code == 200, spelling
        assert r.get_json()["user"]["username"] == "Ada-Lovelace_1"


@pytest.mark.parametrize("username", [
    "abc",                    # 3: minimum length
    "a" * 32,                 # 32: maximum length
    "  " + "b" * 32 + "  ",   # 32 after trimming
    "0zz",                    # digit first
    "9-_",                    # digit first, then hyphen and underscore
    "A_b-C9",
    "Z" * 3,
])
def test_valid_usernames_are_accepted(test_app, username):
    assert_accepted(register(anon(test_app), username))
    assert account(test_app, username.strip().lower()) is not None


@pytest.mark.parametrize("username", [
    "ab",                     # 2: too short
    "  ab  ",                 # 2 after trimming
    "a" * 33,                 # 33: too long
    "_abc",                   # must start with a letter or digit
    "-abc",
    "ab c",                   # inner space
    "abc!",
    "abc.def",
    "ab@c",
    "",
    "     ",
    "café",              # é: not ASCII
    "ａbc",               # fullwidth a
    "аbc",               # Cyrillic а, looks like Latin a
    "abć",              # combining mark
    "ångström",
])
def test_invalid_usernames_rejected_with_invalid_format_and_nothing_stored(test_app, username):
    r = register(anon(test_app), username)
    assert_error(r, 400, "invalid_request", location="body", field="username",
                 problem="invalid_format")
    assert account_rows(test_app) == []


def test_duplicate_username_is_case_insensitive_and_keeps_the_original_row(test_app):
    api = anon(test_app)
    assert_accepted(register(api, "Grace", PW))
    original = account(test_app, "grace")

    for spelling in ("Grace", "GRACE", "grace", "  gRaCe  "):
        assert_accepted(register(anon(test_app), spelling, PW2))

    # Persistence boundary: still one row, byte-for-byte the original one.
    assert account_rows(test_app) == [original]
    assert PasswordHasher().verify(original[3], PW)
    assert login_status(test_app, "grace", PW) == 200
    assert login_status(test_app, "grace", PW2) == 401


def test_register_response_is_identical_for_free_and_taken_usernames(test_app):
    def shape(r):
        headers = sorted((k, v) for k, v in r.headers.items() if k.lower() != "date")
        return r.status_code, headers, r.get_data()

    assert_accepted(register(anon(test_app), "taken"))
    free = register(anon(test_app), "free-name", PW2)
    taken = register(anon(test_app), "TAKEN", PW2)
    assert shape(free) == shape(taken)
    assert free.get_json() == ACCEPTED


def test_register_validation_errors_do_not_depend_on_existing_usernames(test_app):
    assert_accepted(register(anon(test_app), "existing"))
    a = register(anon(test_app), "existing", "too short")
    b = register(anon(test_app), "newcomer", "too short")
    assert a.status_code == b.status_code == 400
    assert a.get_data() == b.get_data()


@pytest.mark.parametrize("field", ["owner_id", "id", "user_id", "role"])
def test_register_rejects_owner_or_id_fields_as_unknown_field(test_app, field):
    api = anon(test_app)
    r = api.post("/auth/register", {"username": "mallory", "password": PW,
                                    field: "usr_0000000000000000"})
    assert_error(r, 400, "invalid_request", location="body", field=field,
                 problem="unknown_field")
    assert account_rows(test_app) == []


@pytest.mark.parametrize("body, field, problem", [
    ({"password": PW}, "username", "required"),
    ({"username": "nopass"}, "password", "required"),
    ({"username": 7, "password": PW}, "username", "type"),
    ({"username": "typed", "password": None}, "password", "type"),
    ({"username": "typed", "password": ["a" * 20]}, "password", "type"),
])
def test_register_body_shape_errors(test_app, body, field, problem):
    r = anon(test_app).post("/auth/register", body)
    assert_error(r, 400, "invalid_request", location="body", field=field, problem=problem)
    assert account_rows(test_app) == []


# ---------------------------------------------------------- password length

def test_password_of_14_code_points_rejected_and_15_accepted(test_app):
    fifteen = sized_password(15)
    fourteen = fifteen[:14]
    assert (len(fourteen), len(fifteen)) == (14, 15)
    r = register(anon(test_app), "len14", fourteen)
    assert_error(r, 400, "invalid_request", field="password", problem="too_short",
                 min=15, actual=14)
    assert account(test_app, "len14") is None
    assert_accepted(register(anon(test_app), "len15", fifteen))
    assert login_status(test_app, "len15", fifteen) == 200


def test_password_of_256_code_points_accepted_and_257_rejected_too_long(test_app):
    p257 = sized_password(257)
    p256 = p257[:256]
    assert (len(p256), len(p257)) == (256, 257)
    r = register(anon(test_app), "len257", p257)
    assert_error(r, 400, "invalid_request", field="password", problem="too_long",
                 max=256, actual=257)
    assert account(test_app, "len257") is None

    assert_accepted(register(anon(test_app), "len256", p256))
    # No truncation: the full 256 code points are the password.
    assert login_status(test_app, "len256", p256) == 200
    assert login_status(test_app, "len256", p256[:255]) == 401
    assert login_status(test_app, "len256", p256[:64]) == 401


def test_password_over_256_rejected_before_any_hashing(test_app, monkeypatch):
    # TEST-ONLY HELPER: monkeypatch spy on Hasher.hash (the real hash still runs).
    calls = []
    real_hash = pw_module.Hasher.hash

    def spy(self, nfc_password):
        calls.append(len(nfc_password))
        return real_hash(self, nfc_password)

    monkeypatch.setattr(pw_module.Hasher, "hash", spy)
    long_pw = sized_password(257)
    assert len(long_pw[:256]) == 256

    r = register(anon(test_app), "toolong", long_pw)
    assert_error(r, 400, "invalid_request", problem="too_long")
    assert calls == []

    assert_accepted(register(anon(test_app), "justright", long_pw[:256]))
    assert calls == [256]


def test_too_long_passwords_are_rejected_before_the_throttle_step(test_app):
    # §2.1.2: too_long is a body-shape error (step 7), before the throttle (step 8):
    # more attempts than the register IP threshold (10) never produce a 429.
    long_pw = "x" + ("filler text for too long tests " * 10)[:256]
    api = anon(test_app)
    for _ in range(12):
        assert_error(register(api, "spammer", long_pw), 400, "invalid_request",
                     problem="too_long")
    assert_accepted(register(api, "spammer", PW))


def test_password_length_is_counted_in_code_points_after_nfc(test_app):
    # 14 letters typed decomposed (28 code points) are 14 after NFC: too short.
    r = register(anon(test_app), "nfc14", decomposed(14))
    assert_error(r, 400, "invalid_request", field="password", problem="too_short",
                 min=15, actual=14)
    # 15 letters typed decomposed are 15 after NFC: accepted.
    assert_accepted(register(anon(test_app), "nfc15", decomposed(15)))
    # 140 letters typed decomposed are 280 code points raw but 140 after NFC: accepted.
    assert_accepted(register(anon(test_app), "nfc140", decomposed(140)))
    # 257 letters after NFC (514 raw) are too long; actual reports the NFC count.
    r = register(anon(test_app), "nfc257", decomposed(257))
    assert_error(r, 400, "invalid_request", field="password", problem="too_long",
                 max=256, actual=257)


def test_login_and_password_change_reject_over_256_with_too_long(test_app):
    api = test_app.user("longlogin")
    long_pw = ("filler text for too long tests " * 10)[:257]
    r = anon(test_app).login("longlogin", long_pw)
    assert_error(r, 400, "invalid_request", field="password", problem="too_long", max=256)
    r = change_password(api, long_pw, PW2)
    assert_error(r, 400, "invalid_request", field="current_password", problem="too_long")
    r = change_password(api, PW, long_pw)
    assert_error(r, 400, "invalid_request", field="new_password", problem="too_long")


# ------------------------------------------------------------------ NFC

COMPOSED = "café crème brûlée " + secrets.token_urlsafe(16)
DECOMPOSED = unicodedata.normalize("NFD", COMPOSED)
assert unicodedata.normalize("NFC", COMPOSED) == COMPOSED


def test_nfc_composed_registration_logs_in_with_decomposed_form(test_app):
    assert COMPOSED != DECOMPOSED and len(DECOMPOSED) > len(COMPOSED)
    assert_accepted(register(anon(test_app), "composed", COMPOSED))
    assert login_status(test_app, "composed", DECOMPOSED) == 200
    assert login_status(test_app, "composed", COMPOSED) == 200


def test_nfc_decomposed_registration_logs_in_with_composed_form(test_app):
    assert_accepted(register(anon(test_app), "decomposed", DECOMPOSED))
    assert login_status(test_app, "decomposed", COMPOSED) == 200
    assert login_status(test_app, "decomposed", DECOMPOSED) == 200
    # Persistence boundary: the stored verifier is the hash of the NFC form.
    verifier = account(test_app, "decomposed")[3]
    assert PasswordHasher().verify(verifier, COMPOSED.encode("utf-8"))
    with pytest.raises(VerifyMismatchError):
        PasswordHasher().verify(verifier, DECOMPOSED.encode("utf-8"))


def test_password_change_applies_nfc_to_both_fields(test_app):
    api = test_app.user("nfcchange", COMPOSED)
    r = change_password(api, DECOMPOSED, PW2)
    assert r.status_code == 200, r.get_json()
    api.csrf_token = r.get_json()["csrf_token"]
    r = change_password(api, PW2, DECOMPOSED)
    assert r.status_code == 200, r.get_json()
    assert login_status(test_app, "nfcchange", COMPOSED) == 200


# ------------------------------------------- characters, spaces, composition

CYRILLIC = "абвгдежзийклмнопрстуфхцчшщыэюя"
KANA = "あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわん"
SYMBOLS = "!@#$%^&*()_+-=[]{};':,./<>?"


def random_words(alphabet, words, letters):
    return " ".join(random_chars(alphabet, letters) for _ in range(words))


# Each password has the property in its id, around a random part made per run.
ANY_CHARS = [
    pytest.param("   " + make_password() + "   ", id="leading-and-trailing-spaces"),
    pytest.param(random_words(string.ascii_lowercase, 5, 6), id="lowercase-words-no-digits"),
    pytest.param(random_words(CYRILLIC, 4, 6), id="cyrillic"),
    pytest.param("λx. λy. x y — \U0001F98A\U0001F98A " + secrets.token_urlsafe(12),
                 id="greek-dash-emoji"),
    pytest.param(random_chars(KANA, 16), id="japanese"),
    pytest.param("tab\t" + secrets.token_urlsafe(12) + "\nnewline", id="tab-and-newline"),
    pytest.param(random_chars(SYMBOLS, 27), id="symbols-only"),
]


@pytest.mark.parametrize("password", ANY_CHARS)
def test_spaces_unicode_and_any_composition_accepted_and_used_exactly(test_app, password):
    assert len(password) >= 15
    assert_accepted(register(anon(test_app), "anychars", password))
    assert login_status(test_app, "anychars", password) == 200


def test_password_is_not_trimmed(test_app):
    padded = "   " + make_password("padded") + "   "
    assert padded != padded.strip()
    assert_accepted(register(anon(test_app), "padded", padded))
    assert login_status(test_app, "padded", padded) == 200
    assert login_status(test_app, "padded", padded.strip()) == 401


@pytest.mark.parametrize("password", [
    "nul test filler text\x00canvas",   # NUL
    "nul test filler text \ud800 x",    # lone surrogate
])
def test_nul_and_lone_surrogates_rejected_with_invalid_characters(test_app, password):
    r = register(anon(test_app), "badchars", password)
    assert_error(r, 400, "invalid_request", field="password", problem="invalid_characters")
    assert account_rows(test_app) == []


def test_policy_order_too_short_before_invalid_characters_before_blocklisted(test_app):
    r = register(anon(test_app), "order", "aaaa\x00")
    assert_error(r, 400, "invalid_request", problem="too_short")
    r = register(anon(test_app), "order", "a" * 20 + "\x00")
    assert_error(r, 400, "invalid_request", problem="invalid_characters")


# ------------------------------------------------------------------ blocklist

BLOCKLISTED = [
    pytest.param("correct horse battery staple", id="common-list"),
    pytest.param("CORRECT Horse battery STAPLE", id="common-list-casefold"),
    pytest.param("marigold7marigold7!!", id="username-repeated"),
    pytest.param("Marigold7 Lambda Studio 2026", id="username-plus-app-words"),
    pytest.param("MARIGOLD7 marigold7 2026 !!", id="username-other-case"),
    pytest.param("lambdastudio2026!!!", id="app-words"),
    pytest.param("password password 123", id="password-word"),
    pytest.param("LAMBDA3 studio cs413 !!", id="lambda3-studio-cs413"),
    pytest.param("password$$$$$$$$", id="word-plus-symbols"),
    pytest.param("a" * 20, id="repeated-char"),
    pytest.param(" " * 20, id="repeated-space"),
    pytest.param("é" * 16, id="repeated-composed-char"),
    pytest.param("é" * 16, id="repeated-char-after-nfc"),
]


@pytest.mark.parametrize("password", BLOCKLISTED)
def test_blocklisted_passwords_rejected_with_actionable_message(test_app, password):
    r = register(anon(test_app), "marigold7", password)
    err = assert_error(r, 400, "invalid_request", location="body", field="password",
                       problem="blocklisted")
    assert "too common or too easy to guess" in err["message"]
    assert "username" in err["message"]
    assert password not in err["message"]
    assert account_rows(test_app) == []


# Each near miss is a blocklisted shape plus a random suffix made per run.
NEAR_MISSES = [
    pytest.param("marigold7 " + random_words(string.ascii_lowercase, 3, 6),
                 id="username-plus-other-words"),
    pytest.param("correct horse battery staple " + random_words(string.ascii_lowercase, 1, 8),
                 id="list-entry-plus-a-word"),
    pytest.param("z" * 16 + random_chars(string.ascii_lowercase[:-1], 8),
                 id="not-one-repeated-character"),
    pytest.param("lambda " + random_words(string.ascii_lowercase, 3, 6),
                 id="app-word-plus-other-words"),
]


@pytest.mark.parametrize("password", NEAR_MISSES)
def test_blocklist_does_not_reject_near_misses(test_app, password):
    assert_accepted(register(anon(test_app), "marigold7", password))
    assert login_status(test_app, "marigold7", password) == 200


def test_blocklist_uses_the_registering_username_only(test_app):
    # "<name><name>!!" is blocked for <name> but fine for someone else. The name
    # is random per run, so the accepted password is too.
    name = "m" + secrets.token_hex(6)
    password = name + name + "!!"
    r = register(anon(test_app), name, password)
    assert_error(r, 400, "invalid_request", field="password", problem="blocklisted")
    assert_accepted(register(anon(test_app), "someoneelse", password))
    assert login_status(test_app, "someoneelse", password) == 200


# ------------------------------------------------------------ password change

def test_password_change_success_then_only_the_new_password_works(test_app):
    api = test_app.user("henry")
    before = account(test_app, "henry")
    r = change_password(api, PW, PW2)
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert set(body) == {"user", "csrf_token"}
    assert body["user"] == api.user
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", body["csrf_token"])

    after = account(test_app, "henry")
    assert after[:3] == before[:3] and after[4] == before[4]   # same id, names, created_at
    assert after[3] != before[3]
    assert PasswordHasher().verify(after[3], PW2)

    assert login_status(test_app, "henry", PW2) == 200
    assert login_status(test_app, "henry", PW) == 401


def test_password_change_wrong_current_is_400_incorrect_and_changes_nothing(test_app):
    api = test_app.user("ivy")
    before = account(test_app, "ivy")
    r = change_password(api, make_password("wrong"), PW2)
    err = assert_error(r, 400, "invalid_request", location="body", field="current_password",
                       problem="incorrect")
    assert set(err["details"]) == {"location", "field", "problem"}
    assert not r.headers.getlist("Set-Cookie")
    assert account(test_app, "ivy") == before
    # The session and its CSRF token stay valid (not a 401).
    assert api.get("/auth/me").status_code == 200
    api.create_program("still-signed-in")
    assert login_status(test_app, "ivy", PW) == 200
    assert login_status(test_app, "ivy", PW2) == 401


@pytest.mark.parametrize("new_password, problem", [
    ("short new one", "too_short"),
    ("nul test filler text\x00canvas", "invalid_characters"),
    ("correct horse battery staple", "blocklisted"),
    ("Jasper2026 jasper!!", "blocklisted"),          # this account's username
    ("lambda studio lambda 2026", "blocklisted"),
    ("z" * 30, "blocklisted"),
    (("other filler for too long case " * 10)[:257], "too_long"),
])
def test_password_change_enforces_new_password_policy(test_app, new_password, problem):
    api = test_app.user("jasper")
    before = account(test_app, "jasper")
    r = change_password(api, PW, new_password)
    err = assert_error(r, 400, "invalid_request", location="body", field="new_password",
                       problem=problem)
    assert new_password not in err["message"]
    assert account(test_app, "jasper") == before
    assert login_status(test_app, "jasper", PW) == 200


def test_password_change_policy_error_reported_before_current_password_check(test_app):
    api = test_app.user("kara")
    r = change_password(api, make_password("wrong"), "kara kara kara 1")
    assert_error(r, 400, "invalid_request", field="new_password", problem="blocklisted")


def test_password_change_rejects_unknown_fields(test_app):
    api = test_app.user("leo")
    r = api.put("/auth/password", {"current_password": PW, "new_password": PW2,
                                   "user_id": "usr_0000000000000000"})
    assert_error(r, 400, "invalid_request", field="user_id", problem="unknown_field")
    assert login_status(test_app, "leo", PW) == 200


def test_password_change_to_the_same_password_is_allowed(test_app):
    api = test_app.user("mona")
    before = account(test_app, "mona")[3]
    r = change_password(api, PW, PW)
    assert r.status_code == 200, r.get_json()
    after = account(test_app, "mona")[3]
    assert after != before            # re-hashed with a new salt
    assert login_status(test_app, "mona", PW) == 200

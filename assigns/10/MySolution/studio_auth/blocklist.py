"""Password blocklist (API.md §5.3).

A password is blocklisted if any of these holds:

1. After NFC and case folding it equals an entry of the bundled list
   (`common_passwords.txt`, one entry per line, `#` lines are comments).
2. After case folding and removing digits, whitespace, and punctuation, what
   remains is made only of repetitions or combinations of the context words:
   the account's username, "lambda", "lambda3", "studio", "lambdastudio",
   "cs413", "password". The words get the same stripping, so "lambda3" becomes
   "lambda", "cs413" becomes "cs", and "ada_l" becomes "adal".
   Interpretation: "punctuation" also covers Unicode symbols (categories S*,
   e.g. "$", "+", emoji), so "password$$$$$$$$" is caught. An empty remainder
   (a password of only digits/punctuation) is NOT a context-word match: rule 2
   is about context words, and the common digit runs are in the bundled list.
3. It is one character repeated (checked after NFC and case folding).
"""

import functools
import importlib.resources
import unicodedata

_CONTEXT_WORDS = ("lambda", "lambda3", "studio", "lambdastudio", "cs413", "password")


def _fold(text):
    return unicodedata.normalize("NFC", text).casefold()


@functools.cache
def common_passwords():
    data = importlib.resources.files(__package__).joinpath("common_passwords.txt")
    entries = set()
    for line in data.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            entries.add(_fold(line))
    return frozenset(entries)


def _strip(text):
    """Case fold, then drop digits, whitespace, punctuation, and symbols."""
    out = []
    for ch in text.casefold():
        if ch.isspace():
            continue
        cat = unicodedata.category(ch)
        if cat[0] in "NPSZ" or cat == "Cc":
            continue
        out.append(ch)
    return "".join(out)


def _composed_of(text, words):
    """True if text (non-empty) is a concatenation of one or more words."""
    if not text:
        return False
    n = len(text)
    ok = [False] * (n + 1)
    ok[0] = True
    for i in range(n):
        if not ok[i]:
            continue
        for w in words:
            if text.startswith(w, i):
                ok[i + len(w)] = True
    return ok[n]


def is_blocklisted(nfc_password, username):
    folded = _fold(nfc_password)
    if folded in common_passwords():
        return True
    if len(set(folded)) == 1:
        return True
    words = {_strip(w) for w in (*_CONTEXT_WORDS, username or "")}
    words.discard("")
    return _composed_of(_strip(nfc_password), words)

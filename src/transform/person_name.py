"""A Form 4 reporting owner's name, read forward.

Section 16 filings name an individual surname first ("Burak Mallorie Sara",
"ROBERSON DAVID EARLE"). That order suits a sortable insider table, but a
profile that says "CEO: Ternus John" reads as a typo. This turns the filed
name around for prose.

The filing marks no boundary between a compound surname and the given names,
so "Van Der Berg Anna" cannot be told from a three-word surname: only a comma
says where the surname ends, and without one the first word is taken.
"""
from __future__ import annotations

import re

#: Not "v": a middle initial ("Smith John V") is likelier than a fifth.
_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "md", "phd", "esq"}


def _title(word: str) -> str:
    """Title-case one all-capitals word, keeping roman numerals and joining
    hyphenated or apostrophe'd parts ("O'BRIEN" -> "O'Brien")."""
    if word.rstrip(".").lower() in {"ii", "iii", "iv"}:
        return word
    return re.sub(r"[A-Za-z]+", lambda m: m.group(0).capitalize(), word)


def forward_name(filed: str) -> str:
    """"Last First Middle [Suffix]" -> "First Middle Last [Suffix]"."""
    name = " ".join((filed or "").split())
    if not name:
        return ""
    if name.isupper():
        name = " ".join(_title(w) for w in name.split())

    if "," in name:
        surname, _, given = name.partition(",")
        words = given.replace(",", " ").split()  # "Smith, John, Jr."
        surname_words = surname.split()
    else:
        words = name.split()
        if len(words) < 2:
            return name
        surname_words, words = words[:1], words[1:]

    suffix = []
    while words and words[-1].rstrip(".").lower() in _SUFFIXES and len(words) > 1:
        suffix.insert(0, words.pop())
    return " ".join(words + surname_words + suffix)

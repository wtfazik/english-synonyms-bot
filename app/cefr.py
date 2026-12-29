"""Offline CEFR lookup backed by CEFR-J v1.5 and Octanove C1/C2 v1.0 datasets."""

import csv
from functools import lru_cache
from pathlib import Path

RESOURCES_DIR = Path(__file__).resolve().parent / "resources"
CEFR_ORDER = {"A1": 1, "A2": 2, "B1": 3, "B2": 4, "C1": 5, "C2": 6}
POS_MAP = {
    "существительное": "noun",
    "noun": "noun",
    "глагол": "verb",
    "verb": "verb",
    "прилагательное": "adjective",
    "adjective": "adjective",
    "наречие": "adverb",
    "adverb": "adverb",
    "предлог": "preposition",
    "preposition": "preposition",
    "союз": "conjunction",
    "conjunction": "conjunction",
    "местоимение": "pronoun",
    "pronoun": "pronoun",
}


def _normalize_headword(word: str) -> str:
    return " ".join((word or "").strip().casefold().split())


@lru_cache(maxsize=1)
def _load_tables():
    by_word_pos: dict[tuple[str, str], str] = {}
    by_word: dict[str, str] = {}
    for filename in (
        "cefrj-vocabulary-profile-1.5.csv",
        "octanove-vocabulary-profile-c1c2-1.0.csv",
    ):
        path = RESOURCES_DIR / filename
        if not path.is_file():
            continue
        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                level = (row.get("CEFR") or "").strip().upper()
                if level not in CEFR_ORDER:
                    continue
                pos = (row.get("pos") or "").strip().casefold()
                headword = (row.get("headword") or "").strip()
                # CEFR-J packs slash variants like "a.m./A.M./am/AM".
                for variant in headword.split("/"):
                    key = _normalize_headword(variant)
                    if not key:
                        continue
                    prev_pos = by_word_pos.get((key, pos))
                    if prev_pos is None or CEFR_ORDER[level] < CEFR_ORDER[prev_pos]:
                        by_word_pos[(key, pos)] = level
                    prev_word = by_word.get(key)
                    if prev_word is None or CEFR_ORDER[level] < CEFR_ORDER[prev_word]:
                        by_word[key] = level
    return by_word_pos, by_word


def lookup_cefr(word: str, part_of_speech: str = "") -> str | None:
    """Return verified CEFR level ('A1'..'C2') or None if absent from CEFR-J/Octanove."""
    key = _normalize_headword(word)
    if not key:
        return None
    by_word_pos, by_word = _load_tables()
    pos_low = (part_of_speech or "").casefold()
    mapped_pos = next((v for k, v in POS_MAP.items() if k in pos_low), "")
    if mapped_pos and (key, mapped_pos) in by_word_pos:
        return by_word_pos[(key, mapped_pos)]
    return by_word.get(key)

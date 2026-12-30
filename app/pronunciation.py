"""Deterministic ELSA-style pronunciation scoring built on Deepgram Nova-3 word output.

Scores intelligibility and word/phonetic alignment (0..100). This is NOT a phoneme-level
forced acoustic aligner — always present the label honestly in UI.
"""

from difflib import SequenceMatcher
import re
from typing import Any

_CONTRACTIONS: dict[str, str] = {
    "i'm": "i am",
    "you're": "you are",
    "he's": "he is",
    "she's": "she is",
    "it's": "it is",
    "we're": "we are",
    "they're": "they are",
    "i've": "i have",
    "you've": "you have",
    "we've": "we have",
    "they've": "they have",
    "i'll": "i will",
    "you'll": "you will",
    "he'll": "he will",
    "she'll": "she will",
    "we'll": "we will",
    "they'll": "they will",
    "don't": "do not",
    "doesn't": "does not",
    "didn't": "did not",
    "can't": "can not",
    "won't": "will not",
    "isn't": "is not",
    "aren't": "are not",
    "wasn't": "was not",
    "weren't": "were not",
    "couldn't": "could not",
    "shouldn't": "should not",
    "wouldn't": "would not",
    "that's": "that is",
    "there's": "there is",
    "let's": "let us",
}

_TOKEN_RE = re.compile(r"[a-z0-9']+")


def normalize_tokens(text: str) -> list[str]:
    clean = (text or "").replace("\u2019", "'").casefold()
    raw = _TOKEN_RE.findall(clean)
    tokens: list[str] = []
    for tok in raw:
        tok = tok.strip("'")
        if not tok:
            continue
        expanded = _CONTRACTIONS.get(tok)
        if expanded:
            tokens.extend(expanded.split())
        else:
            tokens.append(tok)
    return tokens


def phonetic_key(word: str) -> str:
    """Compact Metaphone-inspired skeleton for rough English sound similarity."""
    w = re.sub(r"[^a-z]", "", (word or "").casefold())
    if not w:
        return ""
    if len(w) <= 2:
        return w
    # Normalize common silent/digraph starts.
    for prefix, repl in (("kn", "n"), ("gn", "n"), ("pn", "n"), ("wr", "r"), ("wh", "w")):
        if w.startswith(prefix):
            w = repl + w[len(prefix):]
            break
    # Replace common digraphs / clusters.
    replacements = (
        ("ph", "f"),
        ("sh", "S"),
        ("ch", "C"),
        ("th", "T"),
        ("dg", "j"),
        ("ck", "k"),
        ("qu", "kw"),
        ("ce", "se"),
        ("ci", "si"),
        ("cy", "sy"),
        ("ge", "je"),
        ("gi", "ji"),
        ("gy", "jy"),
        ("ee", "i"),
        ("ea", "i"),
        ("oo", "u"),
        ("gh", ""),
        ("x", "ks"),
        ("c", "k"),
        ("q", "k"),
        ("z", "s"),
    )
    for old, new in replacements:
        w = w.replace(old, new)
    if w.endswith("e") and len(w) > 3:
        w = w[:-1]
    # Keep first char (including vowel), collapse repeated chars, drop interior vowels.
    out: list[str] = [w[0]]
    for ch in w[1:]:
        if ch == out[-1]:
            continue
        if ch in "aeiouy":
            continue
        out.append(ch)
    return "".join(out)


def _pair_similarity(target: str, spoken: str) -> float:
    if target == spoken:
        return 1.0
    char_ratio = SequenceMatcher(None, target, spoken).ratio()
    p1 = phonetic_key(target)
    p2 = phonetic_key(spoken)
    phon_ratio = SequenceMatcher(None, p1, p2).ratio() if (p1 and p2) else char_ratio
    return 0.55 * char_ratio + 0.45 * phon_ratio


def _grade_label(score: int) -> str:
    if score >= 90:
        return "Отлично"
    if score >= 75:
        return "Хорошо"
    if score >= 55:
        return "Почти"
    return "Повторите ещё раз"


def _pace_feedback(word_entries: list[dict[str, Any]], duration_s: float) -> tuple[float | None, str]:
    if len(word_entries) < 3:
        return None, ""
    starts = [float(w["start"]) for w in word_entries if w.get("start") is not None]
    ends = [float(w["end"]) for w in word_entries if w.get("end") is not None]
    if starts and ends and max(ends) > min(starts) + 0.25:
        span = max(ends) - min(starts)
    elif duration_s and duration_s > 0.4:
        span = float(duration_s)
    else:
        return None, ""
    wpm = len(word_entries) / (span / 60.0)
    if wpm < 65:
        return round(wpm, 1), f"медленно (~{round(wpm)} сл/мин) — попробуйте чуть слитнее"
    if wpm > 185:
        return round(wpm, 1), f"быстро (~{round(wpm)} сл/мин) — чуть чётче разделяйте слова"
    return round(wpm, 1), f"хороший темп (~{round(wpm)} сл/мин)"


def _mismatch_tip(target: str, heard: str) -> str:
    if not heard:
        return f"Слово «{target}» не прозвучало — произнесите его отдельно."
    if target[0] != heard[0]:
        return f"«{target}» услышано как «{heard}» — проверьте первый звук ({target[0]})."
    if target[-1] != heard[-1]:
        return f"«{target}» услышано как «{heard}» — доведите окончание ({target[-1]})."
    return f"«{target}» услышано как «{heard}» — обратите внимание на гласный и ударение."


def score_pronunciation(
    target_text: str,
    stt_words: list[dict[str, Any]],
    *,
    transcript: str = "",
    overall_conf: float = 0.0,
    duration_s: float = 0.0,
) -> dict[str, Any]:
    """Compare spoken Deepgram Nova-3 output against target_text and return 0..100 report."""
    target_tokens = normalize_tokens(target_text)
    if not target_tokens:
        return {
            "score": 0,
            "grade": "Нет эталона",
            "words": [],
            "transcript": transcript.strip(),
            "tips": ["Выберите английское слово или фразу для оценки."],
            "wpm": None,
            "pace_note": "",
            "avg_confidence": 0.0,
        }

    # Expand Deepgram words while preserving per-word confidence & timestamps.
    spoken_items: list[dict[str, Any]] = []
    for raw in stt_words or []:
        word_raw = str(raw.get("word") or raw.get("punctuated_word") or "")
        conf = float(raw.get("confidence") if raw.get("confidence") is not None else overall_conf or 0.0)
        conf = max(0.0, min(1.0, conf))
        for tok in normalize_tokens(word_raw):
            spoken_items.append({
                "token": tok,
                "confidence": conf,
                "start": raw.get("start"),
                "end": raw.get("end"),
            })
    if not spoken_items and transcript:
        for tok in normalize_tokens(transcript):
            spoken_items.append({"token": tok, "confidence": max(0.0, min(1.0, float(overall_conf or 0.0))), "start": None, "end": None})

    spoken_tokens = [s["token"] for s in spoken_items]
    matcher = SequenceMatcher(None, target_tokens, spoken_tokens, autojunk=False)

    word_results: list[dict[str, Any]] = []
    extra_count = 0
    tips: list[str] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for ti, si in zip(range(i1, i2), range(j1, j2), strict=True):
                t_tok = target_tokens[ti]
                s_item = spoken_items[si]
                conf = s_item["confidence"]
                if conf >= 0.85:
                    status = "ok"
                    w_score = round(100 * (0.72 + 0.28 * conf))
                else:
                    status = "unclear"
                    w_score = round(100 * (0.35 + 0.65 * conf))
                    if len(tips) < 3:
                        tips.append(f"«{t_tok}» распознано неуверенно ({round(conf * 100)}%) — проговорите чётче ударение.")
                word_results.append({
                    "target": t_tok,
                    "heard": s_item["token"],
                    "status": status,
                    "confidence": round(conf, 3),
                    "score": max(0, min(100, w_score)),
                })
        elif tag == "replace":
            t_slice = target_tokens[i1:i2]
            s_slice = spoken_items[j1:j2]
            paired = min(len(t_slice), len(s_slice))
            for k in range(paired):
                t_tok = t_slice[k]
                s_item = s_slice[k]
                sim = _pair_similarity(t_tok, s_item["token"])
                # Near-homophones / phonetic matches get fair partial credit.
                if sim >= 0.55:
                    w_score = round(72 * sim)
                    status = "near"
                else:
                    w_score = round(30 * sim)
                    status = "wrong"
                word_results.append({
                    "target": t_tok,
                    "heard": s_item["token"],
                    "status": status,
                    "confidence": round(s_item["confidence"], 3),
                    "score": max(0, min(100, w_score)),
                })
                if len(tips) < 3:
                    tips.append(_mismatch_tip(t_tok, s_item["token"]))
            for t_tok in t_slice[paired:]:
                word_results.append({"target": t_tok, "heard": "", "status": "missing", "confidence": 0.0, "score": 0})
                if len(tips) < 3:
                    tips.append(_mismatch_tip(t_tok, ""))
            if len(s_slice) > paired:
                extra_count += len(s_slice) - paired
        elif tag == "delete":
            for t_tok in target_tokens[i1:i2]:
                word_results.append({"target": t_tok, "heard": "", "status": "missing", "confidence": 0.0, "score": 0})
                if len(tips) < 3:
                    tips.append(_mismatch_tip(t_tok, ""))
        elif tag == "insert":
            extra_count += j2 - j1

    if not word_results:
        final_score = 0
    else:
        raw_avg = sum(w["score"] for w in word_results) / len(word_results)
        penalty = min(12.0, extra_count * 3.0)
        final_score = max(0, min(100, round(raw_avg - penalty)))

    if not spoken_items:
        tips = ["Речь не распознана — попробуйте записать ближе к микрофону в тишине."]
    elif extra_count > 0 and len(tips) < 3:
        tips.append(f"Услышано лишних слов: {extra_count} — произносите только целевую фразу.")

    confs = [s["confidence"] for s in spoken_items]
    avg_conf = round(sum(confs) / len(confs), 3) if confs else 0.0
    wpm, pace_note = _pace_feedback(spoken_items, duration_s)

    return {
        "score": final_score,
        "grade": _grade_label(final_score),
        "words": word_results,
        "transcript": (transcript or " ".join(spoken_tokens)).strip(),
        "tips": tips[:3],
        "wpm": wpm,
        "pace_note": pace_note,
        "avg_confidence": avg_conf,
        "extra_words": extra_count,
    }


def render_score_bar(score: int, width: int = 10) -> str:
    clamped = max(0.0, min(100.0, float(score))) / 100.0
    filled = int(round(clamped * width))
    return "█" * filled + "░" * (width - filled)

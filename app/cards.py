"""Shared helpers for card interactions, quizzes, streaks, and modern Telegram buttons."""

import json
import random
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from aiogram.types import DisabledButton, InlineKeyboardButton, InlineKeyboardMarkup
from .db import normalize
from .lexicon import is_safe_audio_url
from .render import contains_word, select_main_card, short
from .schema import Card, Collection, parse_result

QUIZ_TTL_SECONDS = 7 * 24 * 3600
CACHE_TTL_SECONDS = 14 * 24 * 3600


def card_cache_key(word, user, sense=None):
    levels = ",".join(sorted(x for x in (user.get("levels") or "").split(",") if x))
    topics = normalize(user.get("topics") or "")
    sense_norm = normalize(sense or "")
    return f"v1|{normalize(word)}|{sense_norm}|{levels}|{topics}"


async def fetch_card_cached(db, model, word, user, sense=None):
    key = card_cache_key(word, user, sense)
    cached = db.get_cached_card(key)
    if cached:
        try:
            parsed = parse_result(cached)
            stats = getattr(model, "stats", None)
            if isinstance(stats, dict):
                stats["cache_hits"] = stats.get("cache_hits", 0) + 1
            return parsed
        except ValueError:
            pass
    result = await model.card(word, user, sense)
    if isinstance(result, (Card, Collection)):
        db.save_cached_card(key, result.model_dump_json(), ttl=CACHE_TTL_SECONDS)
    return result


def user_today(user, now=None):
    moment = now or datetime.now(timezone.utc)
    tz_name = user.get("timezone") if user else None
    if tz_name:
        try:
            return moment.astimezone(ZoneInfo(tz_name)).date().isoformat()
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return moment.astimezone(timezone.utc).date().isoformat()


def current_streak(days, today_iso):
    parsed = set()
    for item in days:
        try:
            parsed.add(date.fromisoformat(item))
        except ValueError:
            continue
    today = date.fromisoformat(today_iso)
    if today in parsed:
        cursor = today
    elif today - timedelta(days=1) in parsed:
        cursor = today - timedelta(days=1)
    else:
        return 0
    streak = 0
    while cursor in parsed:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def build_card_markup(
    action_token,
    *,
    quiz_token=None,
    top_word=None,
    saved=False,
    reported=False,
    include_feedback=True,
    has_audio=False,
    audio_url="",
    has_examples=False,
):
    rows = []
    if quiz_token:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🎯 Проверить себя",
                    callback_data=f"quiz:{quiz_token}",
                    style="primary",
                )
            ]
        )

    if has_audio:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🔊 Аудио",
                    callback_data=f"aud:{action_token}",
                ),
                InlineKeyboardButton(
                    text="🎤 Произнести",
                    callback_data=f"prac:{action_token}:0:w",
                    style="primary",
                ),
            ]
        )
        if has_examples:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="📚 Примеры",
                        callback_data=f"tat:{action_token}",
                    )
                ]
            )
    else:
        media_row = []
        if audio_url:
            media_row.append(
                InlineKeyboardButton(
                    text="🔊 Аудио",
                    url=audio_url,
                )
            )
        if has_examples:
            media_row.append(
                InlineKeyboardButton(
                    text="📚 Примеры",
                    callback_data=f"tat:{action_token}",
                )
            )
        if media_row:
            rows.append(media_row)

    bottom_row = []
    if top_word:
        bottom_row.append(
            InlineKeyboardButton(
                text="✅ В словаре" if saved else "⭐ В словарь",
                callback_data=f"voc:{action_token}",
                style="success" if saved else "primary",
            )
        )
    if include_feedback:
        if reported:
            bottom_row.append(
                InlineKeyboardButton(
                    text="✓ Отправлено",
                    disabled=DisabledButton(),
                )
            )
        else:
            bottom_row.append(
                InlineKeyboardButton(
                    text="👎 Ошибка",
                    callback_data=f"fb:{action_token}",
                    style="danger",
                )
            )
    if bottom_row:
        rows.append(bottom_row)
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def update_card_markup(markup, *, voc_token=None, saved=None, fb_token=None, fb_disabled=False):
    if not markup or not markup.inline_keyboard:
        return None
    rows = []
    for row in markup.inline_keyboard:
        new_row = []
        for btn in row:
            if voc_token is not None and btn.callback_data == f"voc:{voc_token}" and saved is not None:
                new_row.append(
                    InlineKeyboardButton(
                        text="✅ В словаре" if saved else "⭐ В словарь",
                        callback_data=f"voc:{voc_token}",
                        style="success" if saved else "primary",
                    )
                )
            elif fb_token is not None and btn.callback_data == f"fb:{fb_token}" and fb_disabled:
                new_row.append(
                    InlineKeyboardButton(
                        text="✓ Отправлено",
                        disabled=DisabledButton(),
                    )
                )
            else:
                new_row.append(btn)
        rows.append(new_row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def prepare_card_interaction(
    db,
    uid,
    word,
    result,
    active_levels,
    *,
    include_feedback=True,
    reported=False,
    enrichment=None,
    tts_enabled=False,
):
    _, _, main, visible = select_main_card(result, active_levels)
    meta = enrichment or {}
    verified = meta.get("verified_cefr") or {}
    quiz_token = None
    if len(visible) >= 2:
        eligible = [w for w in visible if contains_word(w.example.en, w.en)]
        if eligible:
            answer = random.choice(eligible)
            answer_pattern = r"(?<![A-Za-z])" + re.escape(answer.en) + r"(?![A-Za-z])"
            distractors = [w.en for w in visible if w.en.casefold() != answer.en.casefold()]
            random.shuffle(distractors)
            options = [answer.en] + distractors[:3]
            random.shuffle(options)
            question = re.sub(answer_pattern, "_____", answer.example.en, count=1, flags=re.IGNORECASE)
            quiz_token = secrets.token_hex(4)
            db.save_quiz(quiz_token, uid, answer.en, answer.context, QUIZ_TTL_SECONDS, options, question)

    top_word = visible[0] if visible else None
    top_en = top_word.en if top_word else ""
    top_tr = top_word.translation if top_word else ""
    top_cefr = (verified.get(top_en.casefold()) or top_word.cefr) if top_word else ""
    audio_url = meta.get("audio_url") or ""
    example_word = meta.get("example_word") or ""
    snippet = f"{main.sense} | " + ", ".join(f"{w.en} ({verified.get(w.en.casefold()) or w.cefr})" for w in visible[:5])
    tts_items = [
        {"w": w.en[:80], "ex": (w.example.en or "")[:200]}
        for w in visible[:5]
        if w.en and re.search(r"[A-Za-z]", w.en)
    ]
    action_token = secrets.token_hex(4)
    db.save_card_action(
        action_token,
        uid,
        word,
        main.sense,
        top_en,
        top_tr,
        top_cefr,
        snippet,
        audio_url=audio_url,
        example_word=example_word,
        tts_items_json=json.dumps(tts_items, ensure_ascii=False),
    )
    if reported:
        db.mark_feedback_reported(action_token)
    saved = db.has_vocab(uid, top_en) if top_en else False
    has_tts_audio = bool(tts_enabled and top_en and re.search(r"[A-Za-z]", top_en))
    direct_audio_url = audio_url if (not has_tts_audio and audio_url and is_safe_audio_url(audio_url)) else ""
    return build_card_markup(
        action_token,
        quiz_token=quiz_token,
        top_word=top_en or None,
        saved=saved,
        reported=reported,
        include_feedback=include_feedback,
        has_audio=has_tts_audio,
        audio_url=direct_audio_url,
        has_examples=bool(example_word),
    )


def vocab_markup(items, offset, total, page_size=8):
    rows = []
    for item in items:
        label = short(item["display_word"], 24)
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"✕ {label}",
                    callback_data=f"vcdel:{item['rowid']}:{offset}",
                )
            ]
        )
    nav = []
    if offset > 0:
        prev_offset = max(0, offset - page_size)
        nav.append(InlineKeyboardButton(text="← Назад", callback_data=f"vcpage:{prev_offset}", style="primary"))
    if offset + page_size < total:
        nav.append(InlineKeyboardButton(text="Вперёд →", callback_data=f"vcpage:{offset + page_size}", style="primary"))
    if nav:
        rows.append(nav)
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None

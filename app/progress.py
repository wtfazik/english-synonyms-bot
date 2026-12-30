"""Minimalist native RichMessage learning progress hub with HTML fallbacks."""

import random
from datetime import date, timedelta
from html import escape

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputRichBlockDetails,
    InputRichBlockFooter,
    InputRichBlockParagraph,
    InputRichBlockPreformatted,
    InputRichBlockSectionHeading,
    InputRichBlockTable,
    InputRichMessage,
    RichBlockTableCell,
)

RANKS = (
    (0, "Новичок"),
    (100, "Практик"),
    (250, "Собеседник"),
    (500, "Уверенный"),
    (900, "Знаток нюансов"),
    (1500, "Мастер синонимов"),
    (2500, "Эксперт C2"),
)

WEEKDAYS_RU = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


def _cell(text, align="left", header=False):
    return RichBlockTableCell(text=str(text), align=align, valign="middle", is_header=header)


def progress_bar(current, target, width=10):
    if target <= 0:
        return "━" * width
    ratio = max(0.0, min(1.0, current / target))
    filled = round(ratio * width)
    return "━" * filled + "─" * (width - filled)


def _valid_iso(value):
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def best_streak(days):
    parsed = sorted({date.fromisoformat(d) for d in days if _valid_iso(d)})
    if not parsed:
        return 0
    best = 1
    run = 1
    for prev, curr in zip(parsed, parsed[1:], strict=False):
        if curr - prev == timedelta(days=1):
            run += 1
            best = max(best, run)
        else:
            run = 1
    return best


def week_strip(days, today_iso):
    parsed = {d for d in days if _valid_iso(d)}
    today = date.fromisoformat(today_iso)
    header = []
    marks = []
    for delta in range(6, -1, -1):
        d = today - timedelta(days=delta)
        header.append(WEEKDAYS_RU[d.weekday()])
        marks.append(" ●" if d.isoformat() in parsed else " ·")
    return "  ".join(header) + "\n" + "  ".join(marks)


def compute_xp(*, studied, saved, answered, correct):
    wrong = max(0, answered - correct)
    return studied * 10 + saved * 5 + correct * 15 + wrong * 5


def rank_info(xp):
    current_title = RANKS[0][1]
    current_floor = 0
    next_threshold = None
    next_title = None
    for threshold, title in RANKS:
        if xp >= threshold:
            current_floor = threshold
            current_title = title
        elif next_threshold is None:
            next_threshold = threshold
            next_title = title
            break
    return current_title, current_floor, next_threshold, next_title


def badges_status(*, studied, saved, streak, best, answered, correct):
    acc = (correct * 100 / answered) if answered else 0.0
    return [
        ("Первое слово", "Изучить 1 слово", studied >= 1, min(studied, 1), 1),
        ("Три дня", "Серия 3 дня подряд", best >= 3, min(best, 3), 3),
        ("Неделя", "Серия 7 дней подряд", best >= 7, min(best, 7), 7),
        ("Месяц", "Серия 30 дней подряд", best >= 30, min(best, 30), 30),
        ("Словарь", "Сохранить 10 слов", saved >= 10, min(saved, 10), 10),
        ("Точность", "5+ верных ответов при ≥80%", correct >= 5 and acc >= 80.0, min(correct, 5), 5),
        ("Практика", "Ответить на 20 квизов", answered >= 20, min(answered, 20), 20),
        ("Сотня", "Изучить 100 слов", studied >= 100, min(studied, 100), 100),
    ]


def _collect_metrics(db, uid, today_iso):
    from .cards import current_streak

    u = db.user(uid)
    studied = db.conn.execute("SELECT count(*) FROM history WHERE user_id=?", (uid,)).fetchone()[0]
    saved = db.vocab_count(uid)
    days = db.activity_days(uid)
    streak = current_streak(days, today_iso)
    best = best_streak(days)
    today_done = db.today_cards(uid, today_iso)
    goal = max(1, min(5, int(u.get("word_count") or 3)))
    answered, correct = db.quiz_stats(uid)
    pron_count, pron_avg, pron_best = db.pronunciation_stats(uid) if hasattr(db, "pronunciation_stats") else (0, 0.0, 0)
    xp = compute_xp(studied=studied, saved=saved, answered=answered, correct=correct)
    title, floor, next_xp, next_title = rank_info(xp)
    return {
        "studied": studied,
        "saved": saved,
        "days": days,
        "streak": streak,
        "best": best,
        "today_done": today_done,
        "goal": goal,
        "answered": answered,
        "correct": correct,
        "pron_count": pron_count,
        "pron_avg": pron_avg,
        "pron_best": pron_best,
        "xp": xp,
        "title": title,
        "floor": floor,
        "next_xp": next_xp,
        "next_title": next_title,
    }


def progress_home_view(db, uid, today_iso):
    m = _collect_metrics(db, uid, today_iso)
    daily_bar = progress_bar(m["today_done"], m["goal"], width=8)
    if m["next_xp"] is not None:
        xp_bar = progress_bar(m["xp"] - m["floor"], m["next_xp"] - m["floor"], width=8)
        rank_meta = f"{m['title']} · {m['xp']} XP (до «{m['next_title']}» — {m['next_xp'] - m['xp']} XP)"
        xp_line = f"Ранг     {xp_bar}  {m['xp']}/{m['next_xp']}"
    else:
        rank_meta = f"{m['title']} · {m['xp']} XP"
        xp_line = f"Ранг     {progress_bar(1, 1, 8)}  {m['xp']} XP"

    quiz_val = f"{m['correct']}/{m['answered']} ({round(m['correct'] * 100 / m['answered'])}%)" if m["answered"] else "—"
    badges = badges_status(
        studied=m["studied"],
        saved=m["saved"],
        streak=m["streak"],
        best=m["best"],
        answered=m["answered"],
        correct=m["correct"],
    )
    unlocked = sum(1 for b in badges if b[2])
    week_text = week_strip(m["days"], today_iso)
    badge_lines = [
        f"{'✓' if done else '·'} {name}  ({cur}/{target})"
        for name, _, done, cur, target in badges
    ]
    bars_block = f"Сегодня  {daily_bar}  {m['today_done']}/{m['goal']}\n{xp_line}"
    table_rows = [
        [_cell("Показатель", header=True), _cell("Значение", align="right", header=True)],
        [_cell("Серия"), _cell(f"{m['streak']} дн. (макс. {m['best']})", align="right")],
        [_cell("Изучено"), _cell(f"{m['studied']} сл.", align="right")],
        [_cell("Словарь"), _cell(f"{m['saved']} сл.", align="right")],
        [_cell("Квизы"), _cell(quiz_val, align="right")],
    ]
    pron_fb = ""
    if m["pron_count"] > 0:
        pron_label = f"{round(m['pron_avg'])}/100 ({m['pron_count']} попыток)"
        table_rows.append([_cell("Речь (ср.)"), _cell(pron_label, align="right")])
        pron_fb = f"\nРечь     : {pron_label} (макс. {m['pron_best']})"

    rich = InputRichMessage(
        blocks=[
            InputRichBlockSectionHeading(text="📊 Прогресс", size=1),
            InputRichBlockParagraph(text=f"🏅 {rank_meta}"),
            InputRichBlockPreformatted(text=bars_block, language="text"),
            InputRichBlockTable(
                cells=table_rows,
                is_bordered=True,
                is_striped=True,
                is_compact=True,
            ),
            InputRichBlockPreformatted(text=week_text, language="text"),
            InputRichBlockDetails(
                summary=f"🏆 Достижения · {unlocked}/{len(badges)}",
                blocks=[InputRichBlockPreformatted(text="\n".join(badge_lines), language="text")],
                is_open=False,
            ),
            InputRichBlockFooter(text="+10 XP карточка · +5 XP слово/попытка · +15 XP верный ответ"),
        ]
    )
    fallback = (
        f"📊 <b>Прогресс</b> · {escape(m['title'])} ({m['xp']} XP)\n\n"
        f"<pre>{escape(bars_block)}\n\n"
        f"Серия    : {m['streak']} дн. (макс. {m['best']})\n"
        f"Изучено  : {m['studied']} · словарь {m['saved']}\n"
        f"Квизы    : {escape(quiz_val)}{escape(pron_fb)}\n\n"
        f"{escape(week_text)}</pre>"
        f"\n🏆 Достижения: {unlocked}/{len(badges)}"
    )
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⚡ Блиц-квиз", callback_data="prog:quiz", style="primary"),
                InlineKeyboardButton(text="🃏 Карточка", callback_data="prog:flash:0", style="primary"),
            ],
            [
                InlineKeyboardButton(text="🏆 Достижения", callback_data="prog:badges"),
                InlineKeyboardButton(text="📖 Словарь", callback_data="vcpage:0"),
                InlineKeyboardButton(text="🔄 Обновить", callback_data="prog:home"),
            ],
        ]
    )
    return rich, fallback, markup


def badges_view(db, uid, today_iso):
    m = _collect_metrics(db, uid, today_iso)
    items = badges_status(
        studied=m["studied"],
        saved=m["saved"],
        streak=m["streak"],
        best=m["best"],
        answered=m["answered"],
        correct=m["correct"],
    )
    unlocked = sum(1 for item in items if item[2])
    table_rows = [
        [
            _cell(f"{'✅ ' if done else '▫️ '}{name}"),
            _cell(f"{cur}/{target}" if not done else "открыто", align="right"),
        ]
        for name, _, done, cur, target in items
    ]
    rich = InputRichMessage(
        blocks=[
            InputRichBlockSectionHeading(text=f"🏆 Достижения · {unlocked}/{len(items)}", size=1),
            InputRichBlockTable(
                cells=[[_cell("Цель", header=True), _cell("Статус", align="right", header=True)]] + table_rows,
                is_bordered=True,
                is_striped=True,
                is_compact=True,
            ),
            InputRichBlockDetails(
                summary="Условия",
                blocks=[InputRichBlockPreformatted(text="\n".join(f"{n} — {d}" for n, d, *_ in items), language="text")],
                is_open=False,
            ),
        ]
    )
    fallback = (
        f"🏆 <b>Достижения</b> · {unlocked}/{len(items)}\n\n"
        "<pre>"
        + "\n".join(
            f"{'✓' if done else '·'} {escape(name):<14} {cur}/{target}"
            for name, _, done, cur, target in items
        )
        + "</pre>"
    )
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⚡ Блиц-квиз", callback_data="prog:quiz", style="primary"),
                InlineKeyboardButton(text="↩ Назад", callback_data="prog:home"),
            ]
        ]
    )
    return rich, fallback, markup


def flashcard_view(db, uid, exclude_rowid=0):
    items = db.all_vocab(uid, limit=100)
    if not items:
        return (
            "🃏 <b>Карточки</b>\n\nСначала сохраните хотя бы одно слово в словарь.",
            InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="↩ Назад", callback_data="prog:home")]]),
        )
    pool = [item for item in items if item["rowid"] != exclude_rowid] or items
    card = random.choice(pool)
    level = card["cefr"] if card["cefr"] and card["cefr"] != "unknown" else "—"
    answer_bits = [bit for bit in (card["translation"], card["sense"]) if bit]
    reveal = escape(" — ".join(answer_bits) if answer_bits else "Проверьте себя в словаре")
    text = (
        "🃏 <b>Карточка из словаря</b>\n\n"
        f"<b>{escape(card['display_word'])}</b> · {escape(level)}\n\n"
        f"<tg-spoiler>{reveal}</tg-spoiler>"
    )
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Помню", callback_data=f"prog:mark:1:{card['rowid']}", style="success"),
                InlineKeyboardButton(text="🔁 Повторить", callback_data=f"prog:mark:0:{card['rowid']}", style="danger"),
            ],
            [
                InlineKeyboardButton(text="➡️ Дальше", callback_data=f"prog:flash:{card['rowid']}"),
                InlineKeyboardButton(text="📊 Прогресс", callback_data="prog:home"),
            ],
        ]
    )
    return text, markup


def vocab_quiz_view(db, uid):
    items = db.all_vocab(uid, limit=100)
    if len(items) < 2:
        return None, None
    target = random.choice(items)
    distractors = [i for i in items if i["rowid"] != target["rowid"]]
    random.shuffle(distractors)
    options = [target] + distractors[:3]
    random.shuffle(options)
    hint = target["translation"] or target["sense"] or "—"
    sense = f"\n<i>{escape(target['sense'])}</i>" if target["sense"] and target["sense"] != hint else ""
    text = f"⚡ <b>Блиц-квиз</b>\n\nПодберите слово: <b>{escape(hint)}</b>{sense}"
    buttons = [
        InlineKeyboardButton(
            text=opt["display_word"][:28],
            callback_data=f"vq:{target['rowid']}:{opt['rowid']}",
            style="primary",
        )
        for opt in options
    ]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    rows.append([InlineKeyboardButton(text="📊 Прогресс", callback_data="prog:home")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)

"""Gamified progress dashboard helpers: XP, ranks, streaks, weekly calendar, badges."""

from datetime import date, timedelta

RANKS = (
    (0, "🌱 Новичок"),
    (100, "🔎 Любопытный"),
    (250, "💬 Собеседник"),
    (500, "🧭 Уверенный"),
    (900, "🧠 Знаток нюансов"),
    (1500, "👑 Мастер синонимов"),
    (2500, "💎 Эксперт C2"),
)

WEEKDAYS_RU = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


def progress_bar(current, target, width=8):
    if target <= 0:
        return "▓" * width
    ratio = max(0.0, min(1.0, current / target))
    filled = round(ratio * width)
    return "▓" * filled + "░" * (width - filled)


def best_streak(days):
    parsed = sorted({date.fromisoformat(d) for d in days if _valid_iso(d)})
    if not parsed:
        return 0
    best = 1
    run = 1
    for prev, curr in zip(parsed, parsed[1:]):
        if curr - prev == timedelta(days=1):
            run += 1
            if run > best:
                best = run
        else:
            run = 1
    return best


def _valid_iso(value):
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def week_strip(days, today_iso):
    parsed = {d for d in days if _valid_iso(d)}
    today = date.fromisoformat(today_iso)
    cells = []
    for delta in range(6, -1, -1):
        d = today - timedelta(days=delta)
        mark = "🟩" if d.isoformat() in parsed else "⬜"
        cells.append(f"{WEEKDAYS_RU[d.weekday()]}{mark}")
    return " ".join(cells)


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
    items = [
        ("🌱 Первое слово", "Изучить 1 слово", studied >= 1, min(studied, 1), 1),
        ("🔥 Искра", "Серия 3 дня подряд", best >= 3, min(best, 3), 3),
        ("🏆 Неделя в ритме", "Серия 7 дней подряд", best >= 7, min(best, 7), 7),
        ("💎 Железная привычка", "Серия 30 дней подряд", best >= 30, min(best, 30), 30),
        ("📖 Коллекционер", "Сохранить 10 слов в словарь", saved >= 10, min(saved, 10), 10),
        ("🎯 Меткий глаз", "5+ верных квизов при точности ≥80%", correct >= 5 and acc >= 80.0, min(correct, 5), 5),
        ("⚡ Практик", "Ответить на 20 квизов", answered >= 20, min(answered, 20), 20),
        ("🚀 Сотня", "Изучить 100 слов", studied >= 100, min(studied, 100), 100),
    ]
    return items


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
        "xp": xp,
        "title": title,
        "floor": floor,
        "next_xp": next_xp,
        "next_title": next_title,
    }


def progress_home_view(db, uid, today_iso):
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    m = _collect_metrics(db, uid, today_iso)
    daily_bar = progress_bar(m["today_done"], m["goal"], width=8)
    if m["today_done"] >= m["goal"]:
        daily_hint = "🎉 Цель дня выполнена!"
    else:
        left = m["goal"] - m["today_done"]
        daily_hint = f"До цели дня: ещё {left}"
    if m["next_xp"] is not None:
        xp_bar = progress_bar(m["xp"] - m["floor"], m["next_xp"] - m["floor"], width=8)
        rank_line = f"{m['title']} · <b>{m['xp']} XP</b>\n{xp_bar} до «{m['next_title']}» ({m['next_xp']} XP)"
    else:
        rank_line = f"{m['title']} · <b>{m['xp']} XP</b> (максимальный ранг!)"
    if m["answered"] > 0:
        pct = round(m["correct"] * 100 / m["answered"])
        quiz_line = f"🎯 Квизы: <b>{m['correct']}/{m['answered']}</b> ({pct}%)"
    else:
        quiz_line = "🎯 Квизы: пока нет ответов"
    badges = badges_status(
        studied=m["studied"],
        saved=m["saved"],
        streak=m["streak"],
        best=m["best"],
        answered=m["answered"],
        correct=m["correct"],
    )
    unlocked = sum(1 for b in badges if b[2])
    next_badge = next((b for b in badges if not b[2]), None)
    badge_line = f"🏅 Бейджи: <b>{unlocked}/{len(badges)}</b>"
    if next_badge:
        badge_line += f" · следующий: {next_badge[0]} ({next_badge[3]}/{next_badge[4]})"
    streak_line = (
        f"🔥 Серия: <b>{m['streak']} дн.</b> (рекорд {m['best']})"
        if m["streak"]
        else f"🔥 Серия: 0 дн. (рекорд {m['best']})"
    )
    text = (
        "📈 <b>Ваш прогресс</b>\n"
        f"{rank_line}\n\n"
        f"🎯 Сегодня: {daily_bar} <b>{m['today_done']}/{m['goal']}</b> · {daily_hint}\n"
        f"{streak_line}\n"
        f"{week_strip(m['days'], today_iso)}\n\n"
        f"📚 Изучено слов: <b>{m['studied']}</b> · ⭐ В словаре: <b>{m['saved']}</b>\n"
        f"{quiz_line}\n"
        f"{badge_line}"
    )
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🎯 Блиц-квиз", callback_data="prog:quiz", style="primary"),
                InlineKeyboardButton(text="🃏 Карточка", callback_data="prog:flash:0", style="primary"),
            ],
            [
                InlineKeyboardButton(text="🏅 Бейджи", callback_data="prog:badges"),
                InlineKeyboardButton(text="📖 Словарь", callback_data="vcpage:0"),
            ],
            [
                InlineKeyboardButton(text="🔄 Обновить", callback_data="prog:home"),
            ],
        ]
    )
    return text, markup


def badges_view(db, uid, today_iso):
    from html import escape
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    m = _collect_metrics(db, uid, today_iso)
    items = badges_status(
        studied=m["studied"],
        saved=m["saved"],
        streak=m["streak"],
        best=m["best"],
        answered=m["answered"],
        correct=m["correct"],
    )
    unlocked_lines = []
    locked_lines = []
    for name, desc, done, cur, target in items:
        if done:
            unlocked_lines.append(f"✅ <b>{escape(name)}</b> — {escape(desc)}")
        else:
            locked_lines.append(f"▫️ {escape(name)} ({cur}/{target}) — {escape(desc)}")
    parts = [f"🏅 <b>Ваши бейджи</b> ({len(unlocked_lines)}/{len(items)})"]
    if unlocked_lines:
        parts.append("\n".join(unlocked_lines))
    else:
        parts.append("Пока ни одного — первый откроется после первой карточки!")
    if locked_lines:
        parts.append("<b>Впереди</b>\n<blockquote expandable>" + "\n".join(locked_lines) + "</blockquote>")
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🎯 Блиц-квиз", callback_data="prog:quiz", style="primary"),
                InlineKeyboardButton(text="← Прогресс", callback_data="prog:home"),
            ]
        ]
    )
    return "\n\n".join(parts), markup


def flashcard_view(db, uid, exclude_rowid=0):
    import random
    from html import escape
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    items = db.all_vocab(uid, limit=100)
    if not items:
        return (
            "🃏 <b>Карточки из словаря</b>\nСначала сохраните хотя бы одно слово кнопкой «⭐ В словарь».",
            InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="← Прогресс", callback_data="prog:home")]]),
        )
    pool = [item for item in items if item["rowid"] != exclude_rowid] or items
    card = random.choice(pool)
    level = f"~{card['cefr']}" if card["cefr"] and card["cefr"] != "unknown" else "уровень не указан"
    answer_bits = [bit for bit in (card["translation"], card["sense"]) if bit]
    reveal = escape(" — ".join(answer_bits) if answer_bits else "Проверьте себя в словаре")
    text = (
        "🃏 <b>Вспомните значение</b>\n\n"
        f"<b>{escape(card['display_word'])}</b> · {level}\n\n"
        f"Ответ (нажмите, чтобы открыть): <tg-spoiler>{reveal}</tg-spoiler>"
    )
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Помню", callback_data=f"prog:mark:1:{card['rowid']}", style="success"),
                InlineKeyboardButton(text="🔁 Повторить", callback_data=f"prog:mark:0:{card['rowid']}", style="danger"),
            ],
            [
                InlineKeyboardButton(text="➡️ Другое слово", callback_data=f"prog:flash:{card['rowid']}"),
                InlineKeyboardButton(text="← Прогресс", callback_data="prog:home"),
            ],
        ]
    )
    return text, markup


def vocab_quiz_view(db, uid):
    import random
    from html import escape
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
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
    text = f"🎯 <b>Блиц-квиз из словаря</b>\nКакое слово означает: <b>{escape(hint)}</b>?{sense}"
    buttons = [
        InlineKeyboardButton(
            text=opt["display_word"][:28],
            callback_data=f"vq:{target['rowid']}:{opt['rowid']}",
            style="primary",
        )
        for opt in options
    ]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    rows.append([InlineKeyboardButton(text="← Прогресс", callback_data="prog:home")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)

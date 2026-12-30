"""Native RichMessage admin console with HTML fallbacks (zero secrets exposed)."""

from html import escape
from aiogram.types import (
    CopyTextButton,
    DisabledButton,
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
from .llm import effective_level
from .render import short


def _cell(text, align="left", header=False):
    return RichBlockTableCell(text=str(text), align=align, valign="middle", is_header=header)


def _table(headers, rows):
    cells = [[_cell(h, align="right" if i == len(headers) - 1 else "left", header=True) for i, h in enumerate(headers)]]
    for row in rows:
        cells.append([_cell(v, align="right" if i == len(row) - 1 else "left") for i, v in enumerate(row)])
    return InputRichBlockTable(cells=cells, is_bordered=True, is_striped=True, is_compact=True)


def _key_summary_lines(model):
    key_status = getattr(model, "key_status", None)
    if not callable(key_status):
        return ["Слоты ключей: нет данных"]
    items = key_status()
    if not items:
        return ["Слоты ключей: не настроены"]
    lines = []
    for item in items:
        state = "активен" if item["active"] else "готов"
        model_cds = item.get("model_cooldowns") or {}
        if model_cds:
            cd_txt = ", ".join(f"{short(m, 20)}:{s}с" for m, s in list(model_cds.items())[:2])
            state = f"лимит ({cd_txt})"
        elif item["cooldown_s"] > 0:
            state = f"пауза {item['cooldown_s']}с"
        lines.append(f"#{item['slot']}  {state}")
    return lines


def _bar(fraction: float, width: int = 10) -> str:
    clamped = max(0.0, min(1.0, fraction))
    filled = int(round(clamped * width))
    return "█" * filled + "░" * (width - filled)


def _deepgram_home_label(tts):
    if not tts or not tts.enabled():
        return "не настроен"
    info = tts.summary()
    bal = tts.cached_balances() if callable(getattr(tts, "cached_balances", None)) else None
    if bal and bal.get("total_usd") is not None:
        return f"{info['keys_ready']}/{info['keys_total']} · ${bal['total_usd']:.2f}"
    if info.get("budget_remaining_usd") is not None:
        return f"{info['keys_ready']}/{info['keys_total']} · ~${info['budget_remaining_usd']:.2f}"
    return f"{info['keys_ready']}/{info['keys_total']} · расход ${info['est_usd']:.4f}"


def _mw_home_label(mw):
    if not mw or not mw.enabled():
        return "не настроен"
    info = mw.summary()
    parts = []
    if info.get("dict_enabled"):
        parts.append("Dict")
    if info.get("thes_enabled"):
        parts.append("Thes")
    return f"{'+'.join(parts)} · {info.get('hits', 0)} хитов"


def admin_home_view(db, model, config, lexicon=None, tts=None, mw=None):
    total_users = db.user_count()
    allowed = db.conn.execute("SELECT count(*) FROM users WHERE allowed=1").fetchone()[0]
    pending = db.pending_request_count()
    fb_total, fb_open = db.feedback_counts()
    stats = getattr(model, "stats", {}) or {}
    key_status = model.key_status() if callable(getattr(model, "key_status", None)) else []
    ready_keys = sum(1 for k in key_status if k["cooldown_s"] == 0)
    lex_stats = getattr(lexicon, "stats", {}) or {}
    dg_label = _deepgram_home_label(tts)
    mw_label = _mw_home_label(mw)

    rows = [
        ("👥 Доступ", f"{allowed} из {total_users} активны"),
        ("📨 Заявки", f"{pending} ожидает" if pending else "нет"),
        ("🚨 Ошибки карточек", f"{fb_open} / {fb_total}" if fb_total else "нет"),
        ("🤖 Модель", config.model),
        ("🔑 Ключи Gemini", f"{ready_keys} из {len(key_status) or 1} готовы"),
        ("🔊 Deepgram TTS/STT", dg_label),
        ("📚 Merriam-Webster", mw_label),
    ]
    rich = InputRichMessage(
        blocks=[
            InputRichBlockSectionHeading(text="🛠 Управление", size=1),
            _table(["Раздел", "Состояние"], rows),
            InputRichBlockDetails(
                summary="📡 Телеметрия",
                blocks=[
                    InputRichBlockPreformatted(
                        text=(
                            f"Запросы Gemini : {stats.get('requests', 0)} (кэш {stats.get('cache_hits', 0)})\n"
                            f"HTTP 503       : {stats.get('errors_503', 0)} (перекл. модели {stats.get('failovers_model', 0)})\n"
                            f"Словари/примеры: dict {lex_stats.get('dict_hits', 0)} · dm {lex_stats.get('datamuse_hits', 0)} · tat {lex_stats.get('tatoeba_hits', 0)}\n"
                            f"MW / LT        : mw {lex_stats.get('mw_hits', 0)} · lt {lex_stats.get('lt_checks', 0)}/{lex_stats.get('lt_issues', 0)} · ант. {lex_stats.get('antonym_flags', 0)}"
                        ),
                        language="text",
                    )
                ],
                is_open=False,
            ),
            InputRichBlockFooter(text="Закрытый бот · данные хранятся локально в SQLite"),
        ]
    )
    fallback = (
        "🛠 <b>Управление</b>\n\n"
        "<pre>"
        f"Доступ   : {allowed}/{total_users} активны\n"
        f"Заявки   : {pending}\n"
        f"Ошибки   : {fb_open} открыто (всего {fb_total})\n"
        f"Модель   : {escape(config.model)}\n"
        f"Ключи    : {ready_keys}/{len(key_status) or 1} готовы\n"
        f"Deepgram : {escape(dg_label)}\n"
        f"MW API   : {escape(mw_label)}\n"
        f"Gemini   : req {stats.get('requests', 0)} · cache {stats.get('cache_hits', 0)} · 503 {stats.get('errors_503', 0)}"
        "</pre>"
    )
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📊 Диагностика", callback_data="adm:stats", style="primary"),
                InlineKeyboardButton(text="🩺 Проверить API", callback_data="adm:health", style="primary"),
            ],
            [
                InlineKeyboardButton(text=f"📨 Заявки · {pending}", callback_data="adm:reqs", **({"style": "success"} if pending else {})),
                InlineKeyboardButton(text=f"🚨 Ошибки · {fb_open}", callback_data="adm:fb", **({"style": "danger"} if fb_open else {})),
            ],
            [
                InlineKeyboardButton(text="👥 Пользователи", callback_data="adm:users:0"),
                InlineKeyboardButton(text="🔊 Deepgram", callback_data="adm:dg", style="primary"),
            ],
            [
                InlineKeyboardButton(text="📚 Merriam-Webster", callback_data="adm:mw"),
                InlineKeyboardButton(text="🧹 Кэш и база", callback_data="adm:cache"),
            ],
            [
                InlineKeyboardButton(text="🔄 Обновить", callback_data="adm:home"),
            ],
        ]
    )
    return rich, fallback, markup


def admin_stats_view(db, model, config, lexicon=None, tts=None, mw=None, today_iso=None):
    users = db.users()
    g = db.global_learning_stats(today_iso=today_iso)
    cache = db.cache_summary()
    stats = getattr(model, "stats", {}) or {}
    lex_stats = getattr(lexicon, "stats", {}) or {}
    mw_info = mw.summary() if mw else {}
    last_err = short(stats.get("last_error", "") or "нет", 72)
    last_model = short(stats.get("last_model", "") or config.model, 48)
    slots_text = "\n".join(_key_summary_lines(model))
    quiz_acc = f"{round(g['quiz_correct'] * 100 / g['quiz_answered'])}%" if g["quiz_answered"] else "—"
    pron_line = f"{g['pron_attempts']} (ср. {round(g['pron_avg'])}/100)" if g["pron_attempts"] else "пока нет"

    rich = InputRichMessage(
        blocks=[
            InputRichBlockSectionHeading(text="📊 Диагностика", size=1),
            _table(
                ["Метрика", "Значение"],
                [
                    ("👥 Пользователи", f"{sum(u['allowed'] for u in users)} / {len(users)} (акт. сегодня: {g['active_today']})"),
                    ("📚 Изучено / словарь", f"{g['studied']} / {g['saved']}"),
                    ("🎯 Квизы", f"{g['quiz_correct']}/{g['quiz_answered']} ({quiz_acc})"),
                    ("🎤 Произношение", pron_line),
                    ("📬 Рассылок отправлено", str(g["sent"])),
                    ("🗂 Кэш (карт./слов./аудио)", f"{cache['card_cache']} / {cache['lexical_cache']} / {cache['audio_cache']}"),
                    ("🤖 Последняя модель", last_model),
                    ("📡 Запросы / кэш-хиты", f"{stats.get('requests', 0)} / {stats.get('cache_hits', 0)}"),
                    ("♻️ Повторы 5xx / HTTP 503", f"{stats.get('retries_5xx', 0)} / {stats.get('errors_503', 0)}"),
                    ("⏳ HTTP 429 / 401-403", f"{stats.get('errors_429', 0)} / {stats.get('errors_auth', 0)}"),
                    ("🔀 Перекл. ключа / модели", f"{stats.get('failovers_key', 0)} / {stats.get('failovers_model', 0)}"),
                ],
            ),
            InputRichBlockParagraph(text=f"Последняя ошибка Gemini: {last_err}"),
            InputRichBlockDetails(
                summary="🔑 Слоты ключей Gemini",
                blocks=[InputRichBlockPreformatted(text=slots_text, language="text")],
                is_open=False,
            ),
            InputRichBlockDetails(
                summary="🌐 Внешние словари и API",
                blocks=[
                    InputRichBlockPreformatted(
                        text=(
                            f"FreeDict / DictDev кэш : {lex_stats.get('dict_hits', 0)}\n"
                            f"Datamuse кэш           : {lex_stats.get('datamuse_hits', 0)}\n"
                            f"Tatoeba кэш            : {lex_stats.get('tatoeba_hits', 0)}\n"
                            f"Merriam-Webster        : {mw_info.get('hits', 0)} кэш · {mw_info.get('requests', 0)} запр. · ош. {mw_info.get('errors', 0)}\n"
                            f"LanguageTool           : {lex_stats.get('lt_checks', 0)} проверок · {lex_stats.get('lt_issues', 0)} замечаний\n"
                            f"Флаги антонимов        : {lex_stats.get('antonym_flags', 0)}\n"
                            f"Сетевые пропуски       : {lex_stats.get('errors', 0)}"
                        ),
                        language="text",
                    )
                ],
                is_open=False,
            ),
            InputRichBlockFooter(text="Значения ключей никогда не выводятся · /broadcast для объявлений"),
        ]
    )
    fallback = (
        "📊 <b>Диагностика</b>\n\n"
        "<pre>"
        f"Юзеры     : {sum(u['allowed'] for u in users)}/{len(users)} (сегодня: {g['active_today']})\n"
        f"Изучено   : {g['studied']} · словарь {g['saved']}\n"
        f"Квизы     : {g['quiz_correct']}/{g['quiz_answered']} ({quiz_acc})\n"
        f"Речь      : {pron_line}\n"
        f"Рассылки  : {g['sent']}\n"
        f"Кэш       : карты {cache['card_cache']} · словари {cache['lexical_cache']} · аудио {cache['audio_cache']}\n"
        f"Модель    : {escape(last_model)}\n"
        f"Запросы   : {stats.get('requests', 0)} · кэш {stats.get('cache_hits', 0)}\n"
        f"503/429   : {stats.get('errors_503', 0)} / {stats.get('errors_429', 0)}\n"
        f"Failover  : key {stats.get('failovers_key', 0)} · model {stats.get('failovers_model', 0)}\n"
        f"Ошибка    : {escape(last_err)}"
        "</pre>\n"
        f"<blockquote expandable>{escape(slots_text)}</blockquote>"
    )
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 Обновить", callback_data="adm:stats", style="primary"),
                InlineKeyboardButton(text="↩ Назад", callback_data="adm:home"),
            ]
        ]
    )
    return rich, fallback, markup


def admin_requests_view(db):
    items = db.pending_requests(limit=5)
    total = db.pending_request_count()
    rows = []
    blocks = [InputRichBlockSectionHeading(text="📨 Заявки на доступ", size=1)]
    if not items:
        blocks.append(InputRichBlockParagraph(text="Новых заявок нет."))
        fallback = "📨 <b>Заявки на доступ</b>\n\nНовых заявок нет."
        rows.append([InlineKeyboardButton(text="Новых заявок нет", disabled=DisabledButton())])
    else:
        blocks.append(_table(["Telegram ID", "Статус"], [(str(u["id"]), "ожидает") for u in items]))
        fallback = f"📨 <b>Заявки на доступ</b> ({len(items)} из {total})\n\n" + "\n".join(
            f'<a href="tg://user?id={u["id"]}">Профиль</a> · <code>{u["id"]}</code> — ожидает' for u in items
        )
        for u in items:
            rows.append(
                [
                    InlineKeyboardButton(text=f"✅ Разрешить {u['id']}", callback_data=f"adm:allow:{u['id']}", style="success"),
                    InlineKeyboardButton(text="✖ Отклонить", callback_data=f"adm:revoke:{u['id']}", style="danger"),
                ]
            )
    rows.append(
        [
            InlineKeyboardButton(text="🔄 Обновить", callback_data="adm:reqs", style="primary"),
            InlineKeyboardButton(text="↩ Назад", callback_data="adm:home"),
        ]
    )
    return InputRichMessage(blocks=blocks), fallback, InlineKeyboardMarkup(inline_keyboard=rows)


def admin_users_view(db, offset=0, page_size=6):
    total = db.user_count()
    if total == 0:
        rich = InputRichMessage(blocks=[
            InputRichBlockSectionHeading(text="👥 Пользователи", size=1),
            InputRichBlockParagraph(text="Список пуст."),
        ])
        return rich, "👥 <b>Пользователи</b>\n\nСписок пуст.", InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="↩ Назад", callback_data="adm:home")]]
        )
    offset = max(0, min(offset, ((total - 1) // page_size) * page_size))
    items = db.users_page(limit=page_size, offset=offset)
    table_rows = []
    fb_lines = [f"👥 <b>Пользователи</b> · {offset + 1}–{offset + len(items)} из {total}\n"]
    rows = []
    for u in items:
        seen_count = len(db.seen(u["id"]))
        state = "активен" if u["allowed"] else "закрыт"
        dot = "🟢" if u["allowed"] else "⚪"
        lvl = effective_level(u)
        table_rows.append((str(u["id"]), f"{dot} {state} · {lvl} · {seen_count}"))
        fb_lines.append(f"{dot} <code>{u['id']}</code> · {state} · {lvl} · {seen_count} сл.")
        rows.append(
            [InlineKeyboardButton(text=f"{dot} {u['id']} · {state} · {seen_count}", callback_data=f"adm:u:{u['id']}:{offset}")]
        )
    nav = []
    if offset > 0:
        nav.append(InlineKeyboardButton(text="← Назад", callback_data=f"adm:users:{max(0, offset - page_size)}", style="primary"))
    if offset + page_size < total:
        nav.append(InlineKeyboardButton(text="Вперёд →", callback_data=f"adm:users:{offset + page_size}", style="primary"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="↩ К панели", callback_data="adm:home")])
    rich = InputRichMessage(
        blocks=[
            InputRichBlockSectionHeading(text=f"👥 Пользователи ({total})", size=1),
            _table(["ID", "Статус · уровень · слов"], table_rows),
        ]
    )
    return rich, "\n".join(fb_lines), InlineKeyboardMarkup(inline_keyboard=rows)


def admin_user_detail_view(db, config, target_id, back_offset=0):
    u = db.user(target_id)
    seen = db.seen(target_id)
    saved = db.vocab_count(target_id)
    answered, correct = db.quiz_stats(target_id)
    pron_cnt, pron_avg, pron_best = db.pronunciation_stats(target_id)
    table_rows = [
        ("Доступ", "🟢 разрешён" if u["allowed"] else "🔴 закрыт"),
        ("Рассылка", f"вкл · {u['send_time']}" if u["daily"] else "пауза"),
        ("Часовой пояс", u["timezone"] or "не задан"),
        ("Уровень", f"{effective_level(u)} ({u['levels'] or '—'})"),
        ("Изучено / словарь", f"{len(seen)} / {saved}"),
        ("Квизы", f"{correct}/{answered}"),
        ("Речь", f"{pron_cnt} · ср. {round(pron_avg)}/100 (макс. {pron_best})" if pron_cnt else "—"),
    ]
    rich = InputRichMessage(
        blocks=[
            InputRichBlockSectionHeading(text=f"👤 Пользователь {u['id']}", size=1),
            _table(["Поле", "Значение"], table_rows),
            InputRichBlockFooter(text=f"Темы: {short(u['topics'], 120)}"),
        ]
    )
    fallback = (
        f"👤 <b>Пользователь</b> <a href=\"tg://user?id={u['id']}\">профиль</a> · <code>{u['id']}</code>\n\n"
        "<pre>"
        f"Доступ   : {'разрешён' if u['allowed'] else 'закрыт'}\n"
        f"Рассылка : {'вкл · ' + u['send_time'] if u['daily'] else 'пауза'}\n"
        f"Пояс     : {escape(u['timezone'] or 'не задан')}\n"
        f"Уровень  : {escape(effective_level(u))}\n"
        f"Изучено  : {len(seen)} · словарь {saved}\n"
        f"Квизы    : {correct}/{answered}\n"
        f"Речь     : {pron_cnt} ({round(pron_avg)}/100)"
        "</pre>\n"
        f"Темы: {escape(short(u['topics'], 120))}"
    )
    rows = []
    if target_id in config.admins:
        rows.append([InlineKeyboardButton(text="🛡 Администратор", disabled=DisabledButton())])
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🚫 Отозвать доступ" if u["allowed"] else "✅ Разрешить доступ",
                    callback_data=f"adm:uact:{'revoke' if u['allowed'] else 'allow'}:{target_id}:{back_offset}",
                    style="danger" if u["allowed"] else "success",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="⏸ Пауза рассылки" if u["daily"] else "▶️ Включить рассылку",
                callback_data=f"adm:uact:{'pause' if u['daily'] else 'resume'}:{target_id}:{back_offset}",
                style="primary",
            ),
            InlineKeyboardButton(text="📜 История", callback_data=f"adm:hist:{target_id}:{back_offset}"),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(text="📋 Копировать ID", copy_text=CopyTextButton(text=str(target_id))),
            InlineKeyboardButton(text="↩ К списку", callback_data=f"adm:users:{back_offset}"),
        ]
    )
    return rich, fallback, InlineKeyboardMarkup(inline_keyboard=rows)


def admin_feedback_view(db):
    items = db.list_feedback(limit=5, only_open=True)
    _, fb_open = db.feedback_counts()
    rows = []
    blocks = [InputRichBlockSectionHeading(text="🚨 Ошибки карточек", size=1)]
    if not items:
        blocks.append(InputRichBlockParagraph(text="Открытых жалоб нет."))
        fallback = "🚨 <b>Ошибки карточек</b>\n\nОткрытых жалоб нет."
        rows.append([InlineKeyboardButton(text="Открытых жалоб нет", disabled=DisabledButton())])
    else:
        table_rows = []
        fb_lines = [f"🚨 <b>Открытые жалобы</b> ({len(items)} из {fb_open})\n"]
        for item in items:
            table_rows.append((f"#{item['id']} · {short(item['word'], 20)}", item["status"]))
            note = f" ({escape(short(item['repair_note'], 55))})" if item["repair_note"] else ""
            fb_lines.append(
                f"<b>#{item['id']}</b> [{escape(item['status'])}] · <code>{escape(short(item['word'], 36))}</code>{note}\n"
                f"<i>{escape(short(item['snippet'], 120))}</i>"
            )
            blocks.append(
                InputRichBlockDetails(
                    summary=f"#{item['id']} · {short(item['word'], 24)} [{item['status']}]",
                    blocks=[InputRichBlockParagraph(text=f"{item['sense']}\n{item['snippet'][:240]}" + (f"\nАвто: {item['repair_note']}" if item["repair_note"] else ""))],
                    is_open=False,
                )
            )
            rows.append([InlineKeyboardButton(text=f"✅ Закрыть #{item['id']}", callback_data=f"admfb:{item['id']}:panel", style="success")])
        blocks.insert(1, _table(["Карточка", "Статус"], table_rows))
        fallback = "\n".join(fb_lines)
    rows.append(
        [
            InlineKeyboardButton(text="🔄 Обновить", callback_data="adm:fb", style="primary"),
            InlineKeyboardButton(text="↩ Назад", callback_data="adm:home"),
        ]
    )
    return InputRichMessage(blocks=blocks), fallback, InlineKeyboardMarkup(inline_keyboard=rows)


def _short_voice_name(model: str) -> str:
    parts = (model or "").split("-")
    if len(parts) >= 3 and parts[0] == "aura" and parts[1] == "2":
        return parts[2].title()
    return short(model or "Deepgram", 14)


def admin_deepgram_view(tts, balances=None):
    if not tts or not tts.enabled():
        rich = InputRichMessage(
            blocks=[
                InputRichBlockSectionHeading(text="🔊 Deepgram TTS/STT", size=1),
                InputRichBlockParagraph(
                    text="Ключи не настроены. Отправьте в личку боту /dgkey 1 КЛЮЧ (сообщение удалится сразу, файл data/deepgram_keys.json не попадает в Git и бэкапы) либо укажите DEEPGRAM_API_KEY_1..6 в .env на сервере."
                ),
                InputRichBlockFooter(text="Пока ключей нет, кнопка аудио открывает прямую ссылку словаря."),
            ]
        )
        fallback = (
            "🔊 <b>Deepgram TTS/STT</b>\n\n"
            "Ключи не настроены.\n"
            "Быстро с телефона: <code>/dgkey 1 КЛЮЧ</code> (сообщение удаляется, хранится локально в volume).\n"
            "Либо через <code>.env</code> на сервере: <code>DEEPGRAM_API_KEY_1..6</code>."
        )
        markup = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="↩ Назад", callback_data="adm:home")]]
        )
        return rich, fallback, markup

    info = tts.summary()
    bal_data = balances if balances is not None else tts.cached_balances()
    bal_by_slot = {s["slot"]: s for s in (bal_data or {}).get("slots", [])}
    pace_label = "1.00×" if info["speed"] is None else f"{info['speed']:.2f}×"
    cache_kb = info["cache_bytes"] / 1024.0
    source = info.get("source") or "env"
    has_api_total = bool(bal_data and bal_data.get("total_usd") is not None)
    has_budget_total = info.get("budget_remaining_usd") is not None
    missing_billing = any(
        "billing:read" in (s.get("error") or "") or "прав" in (s.get("error") or "")
        for s in (bal_data or {}).get("slots", [])
    )

    if has_api_total:
        uniq = bal_data.get("unique_projects", 0)
        balance_summary = f"${bal_data['total_usd']:.2f} (API, уник. проектов: {uniq})"
    elif has_budget_total:
        balance_summary = f"~${info['budget_remaining_usd']:.2f} из ${info['budget_total_usd']:.2f} (оценка)"
    elif missing_billing:
        balance_summary = "нет прав billing:read"
    else:
        balance_summary = "не проверен"

    overview_rows = [
        ("🎙 Голос · темп", f"{_short_voice_name(info['model'])} · {pace_label}"),
        ("🔑 Ключи · источник", f"{info['keys_ready']}/{info['keys_total']} готовы · {source}"),
        ("💰 Баланс", balance_summary),
        ("🔊 TTS (Aura-2)", f"{info['requests']} запр. · {info['chars']} зн"),
        ("🎤 STT (Nova-3)", f"{info.get('stt_requests', 0)} голос. · {info.get('stt_seconds', 0.0):.0f} сек"),
        ("💵 Расход TTS+STT", f"${info['est_usd']:.4f}"),
        ("🗂 Кэш аудио", f"{info['cache_count']} шт · {cache_kb:.1f} КБ · {info['cache_hits']} хитов"),
    ]

    table_rows = []
    bar_lines = []
    fb_lines = [
        "🔊 <b>Deepgram TTS/STT</b>\n",
        "<pre>",
        f"Голос   : {escape(info['model'])} · {pace_label}",
        f"Ключи   : {info['keys_ready']}/{info['keys_total']} готовы · {escape(source)}",
        f"Баланс  : {escape(balance_summary)}",
        f"TTS/STT : ${info['est_usd']:.4f} (TTS {info['requests']} / {info['chars']} зн · STT {info.get('stt_requests', 0)} / {info.get('stt_seconds', 0.0):.0f}с)",
        f"Кэш     : {info['cache_count']} шт · {cache_kb:.1f} КБ · {info['cache_hits']} хитов",
        "",
        "Слот  Статус      Баланс              Расход",
    ]
    for s in info["slots"]:
        state = "активен" if s["active"] else "готов"
        if s["cooldown_s"] > 0:
            state = f"пауза {s['cooldown_s']}с"
        b = bal_by_slot.get(s["slot"])
        if b and b.get("balance_usd") is not None:
            bal_text = f"${b['balance_usd']:.2f}"
        elif s.get("est_remaining_usd") is not None and s.get("budget_usd"):
            bal_text = f"~${s['est_remaining_usd']:.2f}"
            frac = s["est_remaining_usd"] / s["budget_usd"] if s["budget_usd"] > 0 else 0.0
            bar_lines.append(f"#{s['slot']}  {_bar(frac)}  ~${s['est_remaining_usd']:.2f} / ${s['budget_usd']:.0f}")
        elif b is None:
            bal_text = "—"
        else:
            bal_text = short(b.get("error") or "нет данных", 18)
        spend_text = f"{s['requests']} · {s['chars']} зн · ${s['est_usd']:.4f}"
        table_rows.append((f"#{s['slot']}", state, bal_text, spend_text))
        fb_lines.append(f"#{s['slot']:<4} {state:<11} {bal_text:<19} {spend_text}")
    if bar_lines:
        fb_lines.append("")
        fb_lines.extend(bar_lines)
    fb_lines.append("</pre>")

    last_err = short(info["last_error"] or "нет", 72)
    details_lines = [
        f"Модель         : {info['model']}",
        f"Переключения   : {info['failovers']} · ошибок: {info['errors']}",
        f"Сброс speed    : {info['speed_fallbacks']}",
        f"Последняя ош.  : {last_err}",
        "",
        "Оценка остатка : /dgkey budget all 200",
        "Точный $ API   : нужен ключ с ролью Admin/Owner",
        "Очистить бюджет: /dgkey budget clear",
    ]
    details_text = "\n".join(details_lines)
    fb_lines.append(f"<blockquote expandable>{escape(details_text)}</blockquote>")

    blocks = [
        InputRichBlockSectionHeading(text="🔊 Deepgram TTS/STT", size=1),
        _table(["Параметр", "Значение"], overview_rows),
        _table(["Слот", "Статус", "Баланс", "Расход"], table_rows),
    ]
    if bar_lines:
        blocks.append(InputRichBlockPreformatted(text="\n".join(bar_lines), language="text"))
    elif missing_billing and not has_api_total:
        blocks.append(
            InputRichBlockParagraph(
                text="Ключи работают для озвучки и STT, но без billing:read Deepgram скрывает остаток $. Для оценки укажите стартовый бюджет: /dgkey budget all 200"
            )
        )
    blocks.append(
        InputRichBlockDetails(
            summary="Настройка и диагностика",
            blocks=[InputRichBlockPreformatted(text=details_text, language="text")],
            is_open=False,
        )
    )
    blocks.append(InputRichBlockFooter(text="Ключи скрыты · Aura-2: $0.030/1000 зн · Nova-3: $0.0043/мин"))

    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🎧 Тест звука", callback_data="adm:dg:test", style="success"),
                InlineKeyboardButton(text="🔄 Обновить баланс", callback_data="adm:dg:refresh", style="primary"),
            ],
            [
                InlineKeyboardButton(text=f"⏱ Темп: {pace_label}", callback_data="adm:dg:speed"),
                InlineKeyboardButton(text=f"🎙 Голос: {_short_voice_name(info['model'])}", callback_data="adm:dg:voice"),
            ],
            [
                InlineKeyboardButton(text="↩ Назад", callback_data="adm:home"),
            ],
        ]
    )
    return InputRichMessage(blocks=blocks), "\n".join(fb_lines), markup


def admin_mw_view(mw, probe_result=None):
    if not mw:
        rich = InputRichMessage(blocks=[
            InputRichBlockSectionHeading(text="📚 Merriam-Webster API", size=1),
            InputRichBlockParagraph(text="Модуль не подключён."),
        ])
        return rich, "📚 <b>Merriam-Webster API</b>\n\nМодуль не подключён.", InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="↩ Назад", callback_data="adm:home")]]
        )
    info = mw.summary()
    probe = probe_result or {}
    dict_state = probe.get("dict") or ("вкл" if info["dict_enabled"] else "выкл")
    thes_state = probe.get("thes") or ("вкл" if info["thes_enabled"] else "выкл")
    rows = [
        ("Collegiate Dictionary", dict_state),
        ("Collegiate Thesaurus", thes_state),
        ("Источник ключей", info["source"]),
        ("Кэш-хиты / запросы", f"{info['hits']} / {info['requests']}"),
        ("Ошибки", str(info["errors"])),
        ("Последняя ошибка", short(info["last_error"] or "нет", 48)),
    ]
    rich = InputRichMessage(
        blocks=[
            InputRichBlockSectionHeading(text="📚 Merriam-Webster API", size=1),
            _table(["Параметр", "Состояние"], rows),
            InputRichBlockDetails(
                summary="Настройка ключей",
                blocks=[InputRichBlockPreformatted(
                    text=(
                        "/mwkey dict КЛЮЧ  — Collegiate Dictionary\n"
                        "/mwkey thes КЛЮЧ  — Collegiate Thesaurus\n"
                        "/mwkey clear      — сбросить локальные ключи"
                    ),
                    language="text",
                )],
                is_open=not info["enabled"],
            ),
            InputRichBlockFooter(text="Некоммерческий тариф: 1 000 запросов/день на каждый ключ"),
        ]
    )
    fallback = (
        "📚 <b>Merriam-Webster API</b>\n\n"
        "<pre>"
        f"Dict     : {escape(dict_state)}\n"
        f"Thes     : {escape(thes_state)}\n"
        f"Источник : {escape(info['source'])}\n"
        f"Хиты/запр: {info['hits']} / {info['requests']}\n"
        f"Ошибки   : {info['errors']}\n"
        f"Последн. : {escape(short(info['last_error'] or 'нет', 48))}"
        "</pre>\n"
        "Команды: <code>/mwkey dict КЛЮЧ</code> · <code>/mwkey thes КЛЮЧ</code>"
    )
    buttons = []
    if info["enabled"]:
        buttons.append([InlineKeyboardButton(text="🩺 Проверить ключи", callback_data="adm:mw:test", style="primary")])
    buttons.append([InlineKeyboardButton(text="↩ Назад", callback_data="adm:home")])
    return rich, fallback, InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_cache_view(db, notice=""):
    c = db.cache_summary()
    audio_kb = c["audio_bytes"] / 1024.0
    rows = [
        ("Кэш карточек Gemini", f"{c['card_cache']} шт"),
        ("Кэш словарей / API", f"{c['lexical_cache']} шт"),
        ("Кэш аудио Deepgram", f"{c['audio_cache']} шт · {audio_kb:.1f} КБ"),
        ("Активные квизы", f"{c['quizzes']} шт"),
        ("Сессии /practice", f"{c['practice_sessions']} шт"),
        ("Попытки произношения", f"{c['pron_rows']} шт"),
    ]
    blocks = [
        InputRichBlockSectionHeading(text="🧹 Кэш и обслуживание", size=1),
        _table(["Хранилище", "Размер"], rows),
    ]
    if notice:
        blocks.append(InputRichBlockParagraph(text=notice))
    blocks.append(InputRichBlockFooter(text="Пользователи, словарь и история при очистке кэша НЕ затрагиваются."))
    fallback = (
        "🧹 <b>Кэш и обслуживание</b>\n\n"
        "<pre>"
        f"Карточки  : {c['card_cache']} шт\n"
        f"Словари   : {c['lexical_cache']} шт\n"
        f"Аудио     : {c['audio_cache']} шт · {audio_kb:.1f} КБ\n"
        f"Квизы     : {c['quizzes']} шт\n"
        f"Практика  : {c['practice_sessions']} шт\n"
        f"Речь      : {c['pron_rows']} шт"
        "</pre>"
        + (f"\n{escape(notice)}" if notice else "")
        + "\n<i>Пользователи, словарь и история не затрагиваются.</i>"
    )
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🗑 Кэш карточек", callback_data="adm:cache:cards", style="danger"),
                InlineKeyboardButton(text="🗑 Кэш словарей", callback_data="adm:cache:lex", style="danger"),
            ],
            [
                InlineKeyboardButton(text="🧹 Удалить устаревшее", callback_data="adm:cache:clean", style="primary"),
                InlineKeyboardButton(text="🔄 Обновить", callback_data="adm:cache"),
            ],
            [
                InlineKeyboardButton(text="↩ Назад", callback_data="adm:home"),
            ],
        ]
    )
    return InputRichMessage(blocks=blocks), fallback, markup

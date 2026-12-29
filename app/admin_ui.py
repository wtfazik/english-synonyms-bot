"""Minimalist native RichMessage admin console with HTML fallbacks (zero secrets exposed)."""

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
        if item["cooldown_s"] > 0:
            state = f"пауза {item['cooldown_s']}с"
        lines.append(f"#{item['slot']}  {state}")
    return lines


def _deepgram_home_label(tts):
    if not tts or not tts.enabled():
        return "не настроен"
    info = tts.summary()
    bal = tts.cached_balances() if callable(getattr(tts, "cached_balances", None)) else None
    if bal and bal.get("total_usd") is not None:
        return f"{info['keys_ready']}/{info['keys_total']} · ${bal['total_usd']:.2f}"
    return f"{info['keys_ready']}/{info['keys_total']} · расход ${info['est_usd']:.4f}"


def admin_home_view(db, model, config, lexicon=None, tts=None):
    total_users = db.user_count()
    allowed = db.conn.execute("SELECT count(*) FROM users WHERE allowed=1").fetchone()[0]
    pending = db.pending_request_count()
    fb_total, fb_open = db.feedback_counts()
    stats = getattr(model, "stats", {}) or {}
    key_status = model.key_status() if callable(getattr(model, "key_status", None)) else []
    ready_keys = sum(1 for k in key_status if k["cooldown_s"] == 0)
    lex_stats = getattr(lexicon, "stats", {}) or {}
    dg_label = _deepgram_home_label(tts)

    rows = [
        ("Доступ", f"{allowed} из {total_users} активны"),
        ("Заявки", f"{pending} ожидает" if pending else "нет"),
        ("Ошибки карточек", f"{fb_open} / {fb_total}" if fb_total else "нет"),
        ("Модель", config.model),
        ("Ключи Gemini", f"{ready_keys} из {len(key_status) or 1} готовы"),
        ("Deepgram TTS", dg_label),
    ]
    rich = InputRichMessage(
        blocks=[
            InputRichBlockSectionHeading(text="Управление", size=1),
            _table(["Раздел", "Состояние"], rows),
            InputRichBlockDetails(
                summary="Телеметрия",
                blocks=[
                    InputRichBlockPreformatted(
                        text=(
                            f"Запросы Gemini : {stats.get('requests', 0)} (кэш {stats.get('cache_hits', 0)})\n"
                            f"HTTP 503       : {stats.get('errors_503', 0)} (перекл. модели {stats.get('failovers_model', 0)})\n"
                            f"Словари/примеры: dict {lex_stats.get('dict_hits', 0)} · dm {lex_stats.get('datamuse_hits', 0)} · tat {lex_stats.get('tatoeba_hits', 0)}\n"
                            f"Флаги антонимов: {lex_stats.get('antonym_flags', 0)} · LT {lex_stats.get('lt_checks', 0)}/{lex_stats.get('lt_issues', 0)}"
                        ),
                        language="text",
                    )
                ],
                is_open=False,
            ),
            InputRichBlockFooter(text="Лимит проекта: до 7 пользователей · данные локально в SQLite"),
        ]
    )
    fallback = (
        "<b>Управление</b>\n\n"
        "<pre>"
        f"Доступ   : {allowed}/{total_users} активны\n"
        f"Заявки   : {pending}\n"
        f"Ошибки   : {fb_open} открыто (всего {fb_total})\n"
        f"Модель   : {escape(config.model)}\n"
        f"Ключи    : {ready_keys}/{len(key_status) or 1} готовы\n"
        f"Deepgram : {escape(dg_label)}\n"
        f"Gemini   : req {stats.get('requests', 0)} · cache {stats.get('cache_hits', 0)} · 503 {stats.get('errors_503', 0)}"
        "</pre>"
    )
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Диагностика", callback_data="adm:stats", style="primary"),
                InlineKeyboardButton(text="Проверить API", callback_data="adm:health", style="primary"),
            ],
            [
                InlineKeyboardButton(text=f"Заявки · {pending}", callback_data="adm:reqs", **({"style": "success"} if pending else {})),
                InlineKeyboardButton(text=f"Ошибки · {fb_open}", callback_data="adm:fb", **({"style": "danger"} if fb_open else {})),
            ],
            [
                InlineKeyboardButton(text="Пользователи", callback_data="adm:users:0"),
                InlineKeyboardButton(text="Deepgram", callback_data="adm:dg", style="primary"),
            ],
            [
                InlineKeyboardButton(text="Обновить", callback_data="adm:home"),
            ],
        ]
    )
    return rich, fallback, markup


def admin_stats_view(db, model, config, lexicon=None, tts=None):
    users = db.users()
    studied = db.conn.execute("SELECT count(*) FROM history").fetchone()[0]
    saved = db.conn.execute("SELECT count(*) FROM vocab").fetchone()[0]
    sent = db.conn.execute("SELECT count(*) FROM deliveries WHERE status='sent'").fetchone()[0]
    cached = db.conn.execute("SELECT count(*) FROM card_cache").fetchone()[0]
    lex_cached = db.conn.execute("SELECT count(*) FROM lexical_cache").fetchone()[0]
    stats = getattr(model, "stats", {}) or {}
    lex_stats = getattr(lexicon, "stats", {}) or {}
    last_err = short(stats.get("last_error", "") or "нет", 72)
    last_model = short(stats.get("last_model", "") or config.model, 48)
    slots_text = "\n".join(_key_summary_lines(model))

    rich = InputRichMessage(
        blocks=[
            InputRichBlockSectionHeading(text="Диагностика", size=1),
            _table(
                ["Метрика", "Значение"],
                [
                    ("Пользователи", f"{sum(u['allowed'] for u in users)} / {len(users)}"),
                    ("Изучено / словарь", f"{studied} / {saved}"),
                    ("Рассылок отправлено", str(sent)),
                    ("Кэш карточек / словарей", f"{cached} / {lex_cached}"),
                    ("Последняя модель", last_model),
                    ("Запросы / кэш-хиты", f"{stats.get('requests', 0)} / {stats.get('cache_hits', 0)}"),
                    ("Повторы 5xx / HTTP 503", f"{stats.get('retries_5xx', 0)} / {stats.get('errors_503', 0)}"),
                    ("HTTP 429 / 401-403", f"{stats.get('errors_429', 0)} / {stats.get('errors_auth', 0)}"),
                    ("Перекл. ключа / модели", f"{stats.get('failovers_key', 0)} / {stats.get('failovers_model', 0)}"),
                ],
            ),
            InputRichBlockParagraph(text=f"Последняя ошибка: {last_err}"),
            InputRichBlockDetails(
                summary="Слоты ключей",
                blocks=[InputRichBlockPreformatted(text=slots_text, language="text")],
                is_open=False,
            ),
            InputRichBlockDetails(
                summary="Внешние словари",
                blocks=[
                    InputRichBlockPreformatted(
                        text=(
                            f"FreeDict / DictDev кэш : {lex_stats.get('dict_hits', 0)}\n"
                            f"Datamuse кэш           : {lex_stats.get('datamuse_hits', 0)}\n"
                            f"Tatoeba кэш            : {lex_stats.get('tatoeba_hits', 0)}\n"
                            f"LanguageTool           : {lex_stats.get('lt_checks', 0)} проверок · {lex_stats.get('lt_issues', 0)} замечаний\n"
                            f"Флаги антонимов        : {lex_stats.get('antonym_flags', 0)}\n"
                            f"Сетевые пропуски       : {lex_stats.get('errors', 0)}"
                        ),
                        language="text",
                    )
                ],
                is_open=False,
            ),
            InputRichBlockFooter(text="Значения ключей никогда не выводятся."),
        ]
    )
    fallback = (
        "<b>Диагностика</b>\n\n"
        "<pre>"
        f"Юзеры     : {sum(u['allowed'] for u in users)}/{len(users)}\n"
        f"Изучено   : {studied} · словарь {saved}\n"
        f"Рассылки  : {sent}\n"
        f"Кэш       : карты {cached} · словари {lex_cached}\n"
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
                InlineKeyboardButton(text="Обновить", callback_data="adm:stats", style="primary"),
                InlineKeyboardButton(text="Назад", callback_data="adm:home"),
            ]
        ]
    )
    return rich, fallback, markup


def admin_requests_view(db):
    items = db.pending_requests(limit=5)
    total = db.pending_request_count()
    rows = []
    blocks = [InputRichBlockSectionHeading(text="Заявки на доступ", size=1)]
    if not items:
        blocks.append(InputRichBlockParagraph(text="Новых заявок нет."))
        fallback = "<b>Заявки на доступ</b>\n\nНовых заявок нет."
        rows.append([InlineKeyboardButton(text="Новых заявок нет", disabled=DisabledButton())])
    else:
        blocks.append(_table(["Telegram ID", "Статус"], [(str(u["id"]), "ожидает") for u in items]))
        fallback = f"<b>Заявки на доступ</b> ({len(items)} из {total})\n\n" + "\n".join(
            f"<code>{u['id']}</code> — ожидает" for u in items
        )
        for u in items:
            rows.append(
                [
                    InlineKeyboardButton(text=f"Разрешить {u['id']}", callback_data=f"adm:allow:{u['id']}", style="success"),
                    InlineKeyboardButton(text="Отклонить", callback_data=f"adm:revoke:{u['id']}", style="danger"),
                ]
            )
    rows.append(
        [
            InlineKeyboardButton(text="Обновить", callback_data="adm:reqs", style="primary"),
            InlineKeyboardButton(text="Назад", callback_data="adm:home"),
        ]
    )
    return InputRichMessage(blocks=blocks), fallback, InlineKeyboardMarkup(inline_keyboard=rows)


def admin_users_view(db, offset=0, page_size=6):
    total = db.user_count()
    if total == 0:
        rich = InputRichMessage(blocks=[
            InputRichBlockSectionHeading(text="Пользователи", size=1),
            InputRichBlockParagraph(text="Список пуст."),
        ])
        return rich, "<b>Пользователи</b>\n\nСписок пуст.", InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Назад", callback_data="adm:home")]]
        )
    offset = max(0, min(offset, ((total - 1) // page_size) * page_size))
    items = db.users_page(limit=page_size, offset=offset)
    table_rows = []
    fb_lines = [f"<b>Пользователи</b> · {offset + 1}–{offset + len(items)} из {total}\n"]
    rows = []
    for u in items:
        seen_count = len(db.seen(u["id"]))
        state = "активен" if u["allowed"] else "закрыт"
        lvl = effective_level(u)
        table_rows.append((str(u["id"]), f"{state} · {lvl} · {seen_count}"))
        fb_lines.append(f"<code>{u['id']}</code> · {state} · {lvl} · {seen_count} сл.")
        rows.append(
            [InlineKeyboardButton(text=f"{u['id']} · {state} · {seen_count}", callback_data=f"adm:u:{u['id']}:{offset}")]
        )
    nav = []
    if offset > 0:
        nav.append(InlineKeyboardButton(text="← Назад", callback_data=f"adm:users:{max(0, offset - page_size)}", style="primary"))
    if offset + page_size < total:
        nav.append(InlineKeyboardButton(text="Вперёд →", callback_data=f"adm:users:{offset + page_size}", style="primary"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="К панели", callback_data="adm:home")])
    rich = InputRichMessage(
        blocks=[
            InputRichBlockSectionHeading(text=f"Пользователи ({total})", size=1),
            _table(["ID", "Статус · уровень · слов"], table_rows),
        ]
    )
    return rich, "\n".join(fb_lines), InlineKeyboardMarkup(inline_keyboard=rows)


def admin_user_detail_view(db, config, target_id, back_offset=0):
    u = db.user(target_id)
    seen = db.seen(target_id)
    saved = db.vocab_count(target_id)
    answered, correct = db.quiz_stats(target_id)
    table_rows = [
        ("Доступ", "разрешён" if u["allowed"] else "закрыт"),
        ("Рассылка", f"вкл · {u['send_time']}" if u["daily"] else "пауза"),
        ("Часовой пояс", u["timezone"] or "не задан"),
        ("Уровень", f"{effective_level(u)} ({u['levels'] or '—'})"),
        ("Изучено / словарь", f"{len(seen)} / {saved}"),
        ("Квизы", f"{correct}/{answered}"),
    ]
    rich = InputRichMessage(
        blocks=[
            InputRichBlockSectionHeading(text=f"Пользователь {u['id']}", size=1),
            _table(["Поле", "Значение"], table_rows),
            InputRichBlockFooter(text=f"Темы: {short(u['topics'], 120)}"),
        ]
    )
    fallback = (
        f"<b>Пользователь</b> <code>{u['id']}</code>\n\n"
        "<pre>"
        f"Доступ   : {'разрешён' if u['allowed'] else 'закрыт'}\n"
        f"Рассылка : {'вкл · ' + u['send_time'] if u['daily'] else 'пауза'}\n"
        f"Пояс     : {escape(u['timezone'] or 'не задан')}\n"
        f"Уровень  : {escape(effective_level(u))}\n"
        f"Изучено  : {len(seen)} · словарь {saved}\n"
        f"Квизы    : {correct}/{answered}"
        "</pre>\n"
        f"Темы: {escape(short(u['topics'], 120))}"
    )
    rows = []
    if target_id in config.admins:
        rows.append([InlineKeyboardButton(text="Администратор", disabled=DisabledButton())])
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Отозвать доступ" if u["allowed"] else "Разрешить доступ",
                    callback_data=f"adm:uact:{'revoke' if u['allowed'] else 'allow'}:{target_id}:{back_offset}",
                    style="danger" if u["allowed"] else "success",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="Пауза рассылки" if u["daily"] else "Включить рассылку",
                callback_data=f"adm:uact:{'pause' if u['daily'] else 'resume'}:{target_id}:{back_offset}",
                style="primary",
            ),
            InlineKeyboardButton(text="История", callback_data=f"adm:hist:{target_id}:{back_offset}"),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(text="Копировать ID", copy_text=CopyTextButton(text=str(target_id))),
            InlineKeyboardButton(text="К списку", callback_data=f"adm:users:{back_offset}"),
        ]
    )
    return rich, fallback, InlineKeyboardMarkup(inline_keyboard=rows)


def admin_feedback_view(db):
    items = db.list_feedback(limit=5, only_open=True)
    _, fb_open = db.feedback_counts()
    rows = []
    blocks = [InputRichBlockSectionHeading(text="Ошибки карточек", size=1)]
    if not items:
        blocks.append(InputRichBlockParagraph(text="Открытых жалоб нет."))
        fallback = "<b>Ошибки карточек</b>\n\nОткрытых жалоб нет."
        rows.append([InlineKeyboardButton(text="Открытых жалоб нет", disabled=DisabledButton())])
    else:
        table_rows = []
        fb_lines = [f"<b>Открытые жалобы</b> ({len(items)} из {fb_open})\n"]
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
            rows.append([InlineKeyboardButton(text=f"Закрыть #{item['id']}", callback_data=f"admfb:{item['id']}:panel", style="success")])
        blocks.insert(1, _table(["Карточка", "Статус"], table_rows))
        fallback = "\n".join(fb_lines)
    rows.append(
        [
            InlineKeyboardButton(text="Обновить", callback_data="adm:fb", style="primary"),
            InlineKeyboardButton(text="Назад", callback_data="adm:home"),
        ]
    )
    return InputRichMessage(blocks=blocks), fallback, InlineKeyboardMarkup(inline_keyboard=rows)


def admin_deepgram_view(tts, balances=None):
    if not tts or not tts.enabled():
        rich = InputRichMessage(
            blocks=[
                InputRichBlockSectionHeading(text="Deepgram TTS", size=1),
                InputRichBlockParagraph(
                    text="Ключи не настроены. Отправьте в личку боту /dgkey 1 КЛЮЧ (сообщение удалится сразу, файл data/deepgram_keys.json не попадает в Git и бэкапы) либо укажите DEEPGRAM_API_KEY_1..6 в .env на сервере."
                ),
                InputRichBlockFooter(text="Пока ключей нет, кнопка аудио открывает прямую ссылку словаря."),
            ]
        )
        fallback = (
            "<b>Deepgram TTS</b>\n\n"
            "Ключи не настроены.\n"
            "Быстро с телефона: <code>/dgkey 1 КЛЮЧ</code> (сообщение удаляется, хранится локально в volume).\n"
            "Либо через <code>.env</code> на сервере: <code>DEEPGRAM_API_KEY_1..6</code>."
        )
        markup = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Назад", callback_data="adm:home")]]
        )
        return rich, fallback, markup

    info = tts.summary()
    bal_data = balances if balances is not None else tts.cached_balances()
    bal_by_slot = {s["slot"]: s for s in (bal_data or {}).get("slots", [])}
    table_rows = []
    fb_lines = ["<b>Deepgram TTS</b>\n"]
    if bal_data and bal_data.get("total_usd") is not None:
        uniq = bal_data.get("unique_projects", 0)
        summary_line = (
            f"Баланс (уник. проектов: {uniq}): ${bal_data['total_usd']:.2f} · "
            f"Лок. расход: ${info['est_usd']:.4f}"
        )
    else:
        summary_line = (
            f"Баланс API: не получен · Лок. расход: ${info['est_usd']:.4f} ({info['chars']} зн.)"
        )
    fb_lines.append(escape(summary_line))
    fb_lines.append("<pre>")
    fb_lines.append("Слот  Статус      Баланс              Расход")
    for s in info["slots"]:
        state = "активен" if s["active"] else "готов"
        if s["cooldown_s"] > 0:
            state = f"пауза {s['cooldown_s']}с"
        b = bal_by_slot.get(s["slot"])
        if b is None:
            bal_text = "—"
        elif b.get("balance_usd") is not None:
            bal_text = f"${b['balance_usd']:.2f}"
        else:
            bal_text = short(b.get("error") or "нет данных", 18)
        spend_text = f"{s['requests']} · {s['chars']} зн · ${s['est_usd']:.4f}"
        table_rows.append((f"#{s['slot']}", state, bal_text, spend_text))
        fb_lines.append(f"#{s['slot']:<4} {state:<11} {bal_text:<19} {spend_text}")
    fb_lines.append("</pre>")

    pace_label = "1.0 (обычная)" if info["speed"] is None else f"{info['speed']:.2f}"
    cache_kb = info["cache_bytes"] / 1024.0
    last_err = short(info["last_error"] or "нет", 72)
    source = info.get("source") or "env"
    details_text = (
        f"Источник       : {source}\n"
        f"Модель         : {info['model']}\n"
        f"Темп / замедл. : {pace_label} / 0.80\n"
        f"Кэш аудио      : {info['cache_count']} шт ({cache_kb:.1f} КБ)\n"
        f"Запросы / кэш  : {info['requests']} / {info['cache_hits']} попаданий\n"
        f"Переключения   : {info['failovers']} · ошибок: {info['errors']}\n"
        f"Сброс speed    : {info['speed_fallbacks']}\n"
        f"Последняя ош.  : {last_err}"
    )
    fb_lines.append(f"<blockquote expandable>{escape(details_text)}</blockquote>")
    rich = InputRichMessage(
        blocks=[
            InputRichBlockSectionHeading(text="Deepgram TTS", size=1),
            InputRichBlockParagraph(text=summary_line),
            _table(["Слот", "Статус", "Баланс", "Расход"], table_rows),
            InputRichBlockDetails(
                summary="Кэш и параметры",
                blocks=[InputRichBlockPreformatted(text=details_text, language="text")],
                is_open=False,
            ),
            InputRichBlockFooter(text="Ключи скрыты · оценка Aura-2: $0.030 / 1000 зн."),
        ]
    )
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Обновить баланс", callback_data="adm:dg:refresh", style="primary"),
                InlineKeyboardButton(text="Назад", callback_data="adm:home"),
            ]
        ]
    )
    return rich, "\n".join(fb_lines), markup

"""End-to-end role-based tests (Admin & Regular User) plus API/failover hardening checks."""

import asyncio
import json
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import httpx
from aiogram import Bot
from aiogram.types import Audio, CallbackQuery, Chat, Message, Update, User, Voice

from app.bot import BOT_DESCRIPTION, BOT_SHORT_DESCRIPTION, build_dispatcher
from app.config import Config
from app.db import DB
from app.lexicon import Lexicon, frequency_label
from app.llm import Gemini
from app.mw import MerriamWebster, _clean_mw_text
from app.schema import parse_result
from app.tts import DeepgramTTS

CFG_FULL = Config(
    "123456:FAKE_TOKEN_FOR_TESTS",
    frozenset({1}),
    "",
    "gemini-primary",
    True,
    ":memory:",
    0,
    5,
    ("fake_gem_1", "fake_gem_2"),
    ("gemini-fallback",),
    ("fake_dg_key_1234567890",),
    "aura-2-athena-en",
    0.80,
    "fake_mw_dict_123456",
    "fake_mw_thes_123456",
)

CARD_MULTI = json.dumps({
    "type": "card",
    "source": "hot",
    "sense": "высокая температура",
    "part_of_speech": "прилагательное",
    "words": [
        {
            "en": "warm",
            "translation": "тёплый",
            "cefr": "A1",
            "context": "приятное тепло",
            "example": {"en": "The soup is warm today.", "ru": "Суп сегодня тёплый."},
        },
        {
            "en": "boiling",
            "translation": "кипящий",
            "cefr": "B2",
            "context": "очень горячий",
            "example": {"en": "The water is boiling now.", "ru": "Вода сейчас кипит."},
        },
    ],
    "tip": "Смотрите на интенсивность.",
    "warning": "Уровень приблизительный.",
})


class FullTestBot(Bot):
    def __init__(self):
        super().__init__(CFG_FULL.token)
        self.sent = []

    async def download(self, file, destination=None, timeout=30, chunk_size=65536, seek=True):
        destination.write(b"OggSFAKEOPUS")
        if seek:
            destination.seek(0)
        return destination

    async def __call__(self, method, request_timeout=None):
        self.sent.append(method)
        name = type(method).__name__
        if name in ("SetMessageReaction", "AnswerCallbackQuery", "SendMessageDraft", "SendChatAction", "DeleteMessage"):
            return True
        if name == "SendAudio":
            return Message(
                message_id=200 + len(self.sent),
                date=datetime.now(timezone.utc),
                chat=Chat(id=getattr(method, "chat_id", 1), type="private"),
                audio=Audio(file_id=f"fid_{len(self.sent)}", file_unique_id=f"u{len(self.sent)}", duration=1),
            )
        return Message(
            message_id=200 + len(self.sent),
            date=datetime.now(timezone.utc),
            chat=Chat(id=getattr(method, "chat_id", 1), type="private"),
            text=getattr(method, "text", "") or "rich",
            reply_markup=getattr(method, "reply_markup", None),
        )


def _blob(method) -> str:
    txt = getattr(method, "text", "") or ""
    if txt:
        return txt
    rm = getattr(method, "rich_message", None)
    return rm.model_dump_json() if rm is not None else ""


class RoleE2ETests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = DB(":memory:", [1])
        self.db.update(1, levels="A1,A2,B1,B2,C1,C2", timezone="Asia/Tashkent")
        self.bot = FullTestBot()
        self.model = AsyncMock()
        self.model.card.return_value = parse_result(CARD_MULTI)
        self.model.models.return_value = ["gemini-primary", "gemini-fallback"]
        self.model.fallback_models = lambda: ("gemini-fallback",)
        self.model.key_status = lambda: [{"slot": 1, "active": True, "cooldown_s": 0, "model_cooldowns": {}}]
        self.model.stats = {"requests": 3, "cache_hits": 1, "errors_503": 0, "failovers_model": 0, "last_model": "gemini-primary"}

        def lex_handler(request: httpx.Request):
            host = request.url.host
            if host == "freedictionaryapi.com":
                return httpx.Response(200, json={"entries": [{"language": {"code": "en"}, "pronunciations": [{"type": "ipa", "text": "/hɒt/"}]}]})
            if host == "api.dictionaryapi.dev":
                return httpx.Response(200, json=[{"word": "hot", "phonetics": [{"text": "/hɑːt/"}], "meanings": []}])
            if host == "api.datamuse.com":
                if "rel_ant=" in str(request.url):
                    return httpx.Response(200, json=[{"word": "cold"}])
                if "sp=" in str(request.url):
                    return httpx.Response(200, json=[{"word": "hot", "tags": ["f:92.5"]}])
                return httpx.Response(200, json=[{"word": "warm", "tags": ["f:45.2"]}])
            if host == "api.languagetool.org":
                if "rate429" in request.content.decode("utf-8", errors="ignore"):
                    return httpx.Response(429, json={})
                if "err500" in request.content.decode("utf-8", errors="ignore"):
                    return httpx.Response(500, json={})
                return httpx.Response(200, json={"matches": []})
            return httpx.Response(404)

        def mw_handler(request: httpx.Request):
            if "/collegiate/json/" in request.url.path:
                return httpx.Response(200, json=[{"fl": "adjective", "hwi": {"prs": [{"mw": "ˈhät"}]}, "shortdef": ["{bc}having a {it}high{/it} temperature"]}])
            if "/thesaurus/json/" in request.url.path:
                return httpx.Response(200, json=[{"meta": {"syns": [["warm", "heated"]], "ants": [["cold"]]}, "shortdef": ["high heat"]}])
            return httpx.Response(404)

        def dg_handler(request: httpx.Request):
            if request.url.path == "/v1/speak":
                return httpx.Response(200, content=b"ID3MP3", headers={"content-type": "audio/mpeg"})
            if request.url.path == "/v1/listen":
                return httpx.Response(200, json={
                    "metadata": {"duration": 1.5},
                    "results": {"channels": [{"alternatives": [{
                        "transcript": "warm",
                        "confidence": 0.96,
                        "words": [{"word": "warm", "confidence": 0.96, "start": 0.1, "end": 0.5}],
                    }]}]},
                })
            return httpx.Response(200, json={"projects": []})

        self.lex_client = httpx.AsyncClient(transport=httpx.MockTransport(lex_handler))
        self.mw_client = httpx.AsyncClient(base_url="https://www.dictionaryapi.com/api/v3/references/", transport=httpx.MockTransport(mw_handler))
        self.dg_client = httpx.AsyncClient(base_url="https://api.deepgram.com/v1/", transport=httpx.MockTransport(dg_handler))
        self.mw = MerriamWebster(CFG_FULL, self.db, client=self.mw_client)
        self.lexicon = Lexicon(self.db, client=self.lex_client, mw=self.mw)
        self.tts = DeepgramTTS(CFG_FULL, self.db, client=self.dg_client)
        self.dp = build_dispatcher(self.db, self.model, CFG_FULL, lexicon=self.lexicon, tts=self.tts, mw=self.mw)
        self.upd = 0

    async def asyncTearDown(self):
        await self.bot.session.close()
        await self.lex_client.aclose()
        await self.mw_client.aclose()
        await self.dg_client.aclose()
        self.db.conn.close()

    async def send_text(self, uid: int, text: str):
        self.upd += 1
        await self.dp.feed_update(self.bot, Update(
            update_id=self.upd,
            message=Message(
                message_id=self.upd,
                date=datetime.now(timezone.utc),
                chat=Chat(id=uid, type="private"),
                from_user=User(id=uid, is_bot=False, first_name="U" if uid != 1 else "Admin"),
                text=text,
            ),
        ))

    async def press(self, uid: int, data: str):
        self.upd += 1
        await self.dp.feed_update(self.bot, Update(
            update_id=self.upd,
            callback_query=CallbackQuery(
                id=f"cb_{self.upd}",
                from_user=User(id=uid, is_bot=False, first_name="U" if uid != 1 else "Admin"),
                chat_instance="ci",
                message=Message(message_id=self.upd, date=datetime.now(timezone.utc), chat=Chat(id=uid, type="private"), text="x"),
                data=data,
            ),
        ))

    async def send_voice(self, uid: int, duration: int = 2):
        self.upd += 1
        await self.dp.feed_update(self.bot, Update(
            update_id=self.upd,
            message=Message(
                message_id=self.upd,
                date=datetime.now(timezone.utc),
                chat=Chat(id=uid, type="private"),
                from_user=User(id=uid, is_bot=False, first_name="U"),
                voice=Voice(file_id="vf", file_unique_id="vu", duration=duration, mime_type="audio/ogg", file_size=1024),
            ),
        ))

    async def test_prestart_copy_has_no_group_cap(self):
        self.assertNotIn("7", BOT_DESCRIPTION)
        self.assertNotIn("5–7", BOT_DESCRIPTION)
        self.assertNotIn("небольшой групп", BOT_DESCRIPTION)
        self.assertIn("заявк", BOT_DESCRIPTION.casefold())
        self.assertTrue(len(BOT_SHORT_DESCRIPTION) > 20)

    async def test_full_regular_user_journey(self):
        # 1. Pre-approval /start has no 7-user cap, user cannot access admin or tools.
        await self.send_text(2, "/start")
        s_msg = [m for m in self.bot.sent if type(m).__name__ == "SendMessage" and m.chat_id == 2][-1]
        self.assertIn("Закрытый доступ", s_msg.text)
        self.assertNotIn("7 человек", s_msg.text)
        await self.send_text(2, "/admin")
        await self.send_text(2, "/broadcast hello")
        self.assertTrue(any("только администратору" in _blob(m) for m in self.bot.sent if getattr(m, "chat_id", None) == 2))

        # 2. Request -> admin approves via /allow (rich APPROVED_WELCOME + level picker!).
        await self.press(2, "request")
        await self.send_text(1, "/allow 2")
        welcome = [m for m in self.bot.sent if type(m).__name__ == "SendMessage" and m.chat_id == 2][-1]
        self.assertIn("Доступ открыт", welcome.text)
        self.assertIsNotNone(welcome.reply_markup)
        await self.press(2, "lv:A1")
        await self.press(2, "lv:B2")
        self.assertEqual(self.db.user(2)["levels"], "A1,B2")

        # 3. Case-insensitive settings commands.
        await self.send_text(2, "/translation SHORT")
        await self.send_text(2, "/daily OFF")
        self.assertEqual(self.db.user(2)["translation"], "short")
        self.assertEqual(self.db.user(2)["daily"], 0)

        # 4. Card lookup keeps typing draft animation, full-width quiz row, no copy_text, visible 🎤 Произнести!
        await self.send_text(2, "hot")
        self.assertTrue(any(type(m).__name__ == "SendMessageDraft" and m.chat_id == 2 for m in self.bot.sent))
        card_msg = [m for m in self.bot.sent if type(m).__name__ == "SendMessage" and m.chat_id == 2 and "Главное значение" in _blob(m)][-1]
        rows = card_msg.reply_markup.inline_keyboard
        self.assertEqual(len(rows[0]), 1)
        self.assertIn("Проверить себя", rows[0][0].text)
        all_btns = [b for r in rows for b in r]
        self.assertFalse(any(b.copy_text is not None for b in all_btns))
        self.assertTrue(any("Произнести" in b.text for b in all_btns))
        self.assertTrue(any("Аудио" in b.text for b in all_btns))

        # 5. Answering in-card quiz records activity streak and XP.
        await self.press(2, rows[0][0].callback_data)
        q_msg = [m for m in self.bot.sent if getattr(m, "chat_id", None) == 2 and "Вспомните слово" in _blob(m)][-1]
        await self.press(2, q_msg.reply_markup.inline_keyboard[0][0].callback_data)
        self.assertEqual(self.db.quiz_stats(2)[0], 1)
        self.assertGreaterEqual(len(self.db.activity_days(2)), 1)

        # 6. Interactive /help works and hides Admin section from regular users.
        await self.send_text(2, "/help")
        help_msg = [m for m in self.bot.sent if type(m).__name__ == "SendMessage" and m.chat_id == 2 and "Справка и возможности" in _blob(m)][-1]
        help_btns = [b for r in help_msg.reply_markup.inline_keyboard for b in r]
        self.assertFalse(any(b.callback_data == "help:admin" for b in help_btns))
        await self.press(2, "help:audio")
        self.assertTrue(any("1–20 сек" in _blob(m) for m in self.bot.sent if type(m).__name__ == "EditMessageText" and m.chat_id == 2))
        # Direct attempt to open admin help section falls back safely.
        await self.press(2, "help:admin")
        last_edit = [m for m in self.bot.sent if type(m).__name__ == "EditMessageText" and m.chat_id == 2][-1]
        self.assertNotIn("/mwkey", _blob(last_edit))

        # 7. /define runs concurrently, cleans MW tags, adds frequency & audio/practice buttons.
        await self.send_text(2, "/define hot")
        def_msg = [m for m in self.bot.sent if type(m).__name__ == "SendMessage" and m.chat_id == 2 and "having a high temperature" in _blob(m)][-1]
        self.assertNotIn("{bc}", def_msg.text)
        self.assertNotIn("{it}", def_msg.text)
        self.assertIn("частотное", def_msg.text)
        self.assertTrue(any("Произнести" in b.text for r in def_msg.reply_markup.inline_keyboard for b in r))

        # 8. /check reports accurate statuses.
        await self.send_text(2, "/check This sentence is fine.")
        self.assertIn("Ошибок и замечаний не найдено", _blob([m for m in self.bot.sent if getattr(m, "chat_id", None) == 2][-1]))
        await self.send_text(2, "/check привет мир")
        self.assertIn("латинице", _blob([m for m in self.bot.sent if getattr(m, "chat_id", None) == 2][-1]))
        await self.send_text(2, "/check " + "word " * 120)
        self.assertIn("500 символов", _blob([m for m in self.bot.sent if getattr(m, "chat_id", None) == 2][-1]))
        await self.send_text(2, "/check rate429 test")
        self.assertIn("Лимит проверок", _blob([m for m in self.bot.sent if getattr(m, "chat_id", None) == 2][-1]))
        await self.send_text(2, "/check err500 test")
        self.assertIn("временно недоступен", _blob([m for m in self.bot.sent if getattr(m, "chat_id", None) == 2][-1]))

        # 9. /practice copy aligns to 1-20s and scores voice message.
        await self.send_text(2, "/practice warm")
        prac_prompt = [m for m in self.bot.sent if getattr(m, "chat_id", None) == 2 and "Тренировка произношения" in _blob(m)][-1]
        self.assertIn("1–20 сек", prac_prompt.text)
        await self.send_voice(2, duration=2)
        score_msg = [m for m in self.bot.sent if getattr(m, "chat_id", None) == 2 and "Оценка произношения" in _blob(m)][-1]
        self.assertIn("/100", score_msg.text)

    async def test_non_admin_never_sees_admin_key_commands_when_unconfigured(self):
        dp_no_ext = build_dispatcher(self.db, self.model, replace(CFG_FULL, deepgram_keys=(), mw_dict_key="", mw_thes_key=""), lexicon=self.lexicon)
        self.db.update(2, allowed=1, levels="B1")
        self.upd += 1
        await dp_no_ext.feed_update(self.bot, Update(
            update_id=self.upd,
            message=Message(message_id=self.upd, date=datetime.now(timezone.utc), chat=Chat(id=2, type="private"), from_user=User(id=2, is_bot=False, first_name="U"), text="/say hello"),
        ))
        self.upd += 1
        await dp_no_ext.feed_update(self.bot, Update(
            update_id=self.upd,
            message=Message(message_id=self.upd, date=datetime.now(timezone.utc), chat=Chat(id=2, type="private"), from_user=User(id=2, is_bot=False, first_name="U"), text="/practice hello"),
        ))
        user_texts = [_blob(m) for m in self.bot.sent if getattr(m, "chat_id", None) == 2]
        self.assertFalse(any("/dgkey" in t or "/mwkey" in t for t in user_texts))

    async def test_full_admin_journey_and_broadcast_and_cache(self):
        self.db.update(2, allowed=1, levels="B1")
        self.db.update(3, allowed=0, requested=10)
        self.db.add_vocab(2, "warm", "тёплый", "тепло", "A1")
        self.db.save_cached_card("k1", CARD_MULTI)
        self.db.save_lexical_cache("lk1", {"x": 1})

        # Admin /help includes 🛠 Админ tab.
        await self.send_text(1, "/help")
        help_msg = [m for m in self.bot.sent if type(m).__name__ == "SendMessage" and m.chat_id == 1][-1]
        self.assertTrue(any(b.callback_data == "help:admin" for r in help_msg.reply_markup.inline_keyboard for b in r))
        await self.press(1, "help:admin")
        self.assertTrue(any("/broadcast" in _blob(m) for m in self.bot.sent if type(m).__name__ == "EditMessageText"))

        # Expanded /admin tabs: MW, Cache, Health, Stats, Deepgram, Users, Requests.
        await self.send_text(1, "/admin")
        home = [m for m in self.bot.sent if getattr(m, "chat_id", None) == 1 and "Управление" in _blob(m)][-1]
        self.assertNotIn("7 пользователей", _blob(home))
        self.assertTrue(any(b.callback_data == "adm:mw" for r in home.reply_markup.inline_keyboard for b in r))
        self.assertTrue(any(b.callback_data == "adm:cache" for r in home.reply_markup.inline_keyboard for b in r))

        await self.press(1, "adm:mw:test")
        self.assertTrue(any("Merriam-Webster" in _blob(m) and "работает" in _blob(m) for m in self.bot.sent if type(m).__name__ == "EditMessageText"))

        await self.press(1, "adm:health")
        health_edit = [m for m in self.bot.sent if type(m).__name__ == "EditMessageText" and "Проверка API и базы" in _blob(m)][-1]
        self.assertIn("Gemini", _blob(health_edit))
        self.assertIn("Deepgram", _blob(health_edit))
        self.assertIn("Merriam-Webster", _blob(health_edit))
        self.assertIn("SQLite", _blob(health_edit))

        await self.press(1, "adm:cache:cards")
        await self.press(1, "adm:cache:lex")
        self.assertEqual(self.db.cache_summary()["card_cache"], 0)
        self.assertEqual(self.db.cache_summary()["lexical_cache"], 0)
        # User data and vocab strictly untouched by cache clearing!
        self.assertEqual(self.db.vocab_count(2), 1)
        self.assertEqual(self.db.user(2)["allowed"], 1)

        await self.press(1, "adm:stats")
        await self.press(1, "adm:dg")
        dg_edit = [m for m in self.bot.sent if type(m).__name__ == "EditMessageText" and "Deepgram TTS/STT" in _blob(m)][-1]
        self.assertIn("TTS", _blob(dg_edit))
        self.assertIn("STT", _blob(dg_edit))

        # Broadcast reaches allowed user 2, skips disallowed user 3.
        await self.send_text(1, "/broadcast Привет, вышло обновление!")
        self.assertTrue(any("вышло обновление" in _blob(m) for m in self.bot.sent if getattr(m, "chat_id", None) == 2))
        self.assertFalse(any("вышло обновление" in _blob(m) for m in self.bot.sent if getattr(m, "chat_id", None) == 3))
        self.assertIn("доставлено", _blob([m for m in self.bot.sent if getattr(m, "chat_id", None) == 1][-1]))

    async def test_global_error_handler_catches_unexpected_exception(self):
        self.model.card.side_effect = RuntimeError("boom secret detail")
        await self.send_text(1, "hot")
        err_reply = [m for m in self.bot.sent if type(m).__name__ == "SendMessage" and m.chat_id == 1][-1]
        self.assertIn("временная ошибка", err_reply.text)
        self.assertNotIn("secret detail", err_reply.text)


class ApiHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def test_gemini_429_is_per_model_and_concurrency_not_blocked(self):
        cfg = replace(CFG_FULL, external=True, keys=("k1", "k2"), model="m-primary", fallback_models=("m-fallback",))
        model = Gemini(cfg)
        used = []
        started = 0
        both_in_flight = asyncio.Event()

        async def handler(request: httpx.Request):
            nonlocal started
            path = request.url.path
            key = request.headers["x-goog-api-key"]
            used.append((key, path.split("/")[-1].split(":")[0]))
            if "m-primary" in path:
                if "conc" in request.content.decode("utf-8"):
                    started += 1
                    if started >= 2:
                        both_in_flight.set()
                    await asyncio.wait_for(both_in_flight.wait(), timeout=1.0)
                    return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": CARD_MULTI}]}}]})
                # Both keys hit 429 on primary only; fallback should still accept k1!
                return httpx.Response(429, json={"error": {"details": [{"violations": [{"quotaId": "PerMinutePerProjectPerModel"}]}]}})
            return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": CARD_MULTI}]}}]})

        await model.client.aclose()
        model.client = httpx.AsyncClient(base_url="https://example.test/", transport=httpx.MockTransport(handler))
        try:
            # Verify concurrent calls are NOT blocked by a global lock.
            r1, r2 = await asyncio.gather(
                model.card("conc1", {"level": "B1", "topics": ""}),
                model.card("conc2", {"level": "B1", "topics": ""}),
            )
            self.assertEqual(r1.source, "hot")
            self.assertEqual(r2.source, "hot")
            # Now simulate 429 on m-primary for k1, verifying key_model_until does NOT block k1 on m-fallback.
            model.key_model_until[(0, "m-primary")] = float("inf")
            self.assertEqual(model._key_cooldown_for(0, "m-fallback"), 0.0)
            self.assertGreater(model._key_cooldown_for(0, "m-primary"), 0.0)
        finally:
            await model.client.aclose()

    async def test_lexicon_partial_outage_does_not_freeze_empty_cache(self):
        db = DB(":memory:", [1])

        def handler(request: httpx.Request):
            host = request.url.host
            if host == "freedictionaryapi.com":
                return httpx.Response(503)
            if host == "api.dictionaryapi.dev":
                return httpx.Response(404)
            if host == "api.datamuse.com":
                if "rel_ant=" in str(request.url):
                    return httpx.Response(503)
                return httpx.Response(200, json=[{"word": "warm", "tags": ["f:25.0"]}])
            if host == "api.tatoeba.org":
                # Nested translations list-of-lists variant
                return httpx.Response(200, json={"data": [{
                    "text": "The coffee is hot today.",
                    "translations": [[{"lang": "rus", "text": "Кофе сегодня горячий.", "is_direct": True}]],
                }]})
            return httpx.Response(404)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        lex = Lexicon(db, client=client)
        try:
            res_dict = await lex.dictionary("hot")
            self.assertEqual(res_dict, {})
            self.assertIsNone(db.get_lexical_cache("dict:hot"))
            dm = await lex.datamuse("hot")
            self.assertEqual(dm["synonyms"], ["warm"])
            pairs = await lex.tatoeba_examples("hot", limit=2)
            self.assertEqual(pairs[0][0], "The coffee is hot today.")
            self.assertEqual(_clean_mw_text("{bc}a {sx|warm||} {it}feeling{/it}"), "a warm feeling")
            self.assertEqual(frequency_label(45.0), "частотное")
            self.assertEqual(frequency_label(5.0), "обычная частота")
            self.assertEqual(frequency_label(0.2), "редкое")
        finally:
            await client.aclose()
            db.conn.close()

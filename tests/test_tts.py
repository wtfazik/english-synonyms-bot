import json
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import httpx
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Audio, CallbackQuery, Chat, Message, Update, User

from app.admin_ui import admin_deepgram_view
from app.bot import build_dispatcher
from app.config import Config, load_config
from app.db import DB
from app.schema import parse_result
from app.tts import DeepgramTTS, TTSError

FAKE_KEYS = ("dg_fake_slot1_secret", "dg_fake_slot2_secret", "dg_fake_slot3_secret")
CFG_NO_TTS = Config("123456:FAKE_TOKEN_FOR_TESTS", frozenset({1}), "", "", False, ":memory:", 0, 5)
CFG_TTS = Config(
    "123456:FAKE_TOKEN_FOR_TESTS",
    frozenset({1}),
    "",
    "gemini-test",
    False,
    ":memory:",
    0,
    5,
    (),
    (),
    FAKE_KEYS,
    "aura-2-athena-en",
    0.80,
)
CARD_JSON = json.dumps({
    "type": "card",
    "source": "цель",
    "sense": "то, к чему стремятся",
    "part_of_speech": "существительное",
    "words": [
        {
            "en": "goal",
            "translation": "цель",
            "cefr": "A2",
            "context": "общая цель",
            "example": {"en": "My goal is simple.", "ru": "Моя цель проста."},
        },
        {
            "en": "objective",
            "translation": "задача, цель",
            "cefr": "B2",
            "context": "конкретная рабочая цель",
            "example": {"en": "Our objective is growth.", "ru": "Наша цель — рост."},
        },
    ],
    "tip": "Выбирайте по контексту.",
    "warning": "Уровень приблизительный.",
})


class AudioRecordingBot(Bot):
    def __init__(self, fail_file_id=False):
        super().__init__(CFG_TTS.token)
        self.sent = []
        self.fail_file_id = fail_file_id

    async def __call__(self, method, request_timeout=None):
        self.sent.append(method)
        name = type(method).__name__
        if name in ("SetMessageReaction", "AnswerCallbackQuery", "SendMessageDraft", "SendChatAction", "DeleteMessage"):
            return True
        if name == "SendAudio":
            if isinstance(method.audio, str) and self.fail_file_id:
                raise TelegramBadRequest(method=method, message="wrong file identifier")
            return Message(
                message_id=100 + len(self.sent),
                date=datetime.now(timezone.utc),
                chat=Chat(id=getattr(method, "chat_id", 1), type="private"),
                audio=Audio(file_id=f"tg_file_{len(self.sent)}", file_unique_id=f"u{len(self.sent)}", duration=1),
            )
        return Message(
            message_id=100 + len(self.sent),
            date=datetime.now(timezone.utc),
            chat=Chat(id=getattr(method, "chat_id", 1), type="private"),
            text=getattr(method, "text", "") or "rich",
        )


def _auth_token(request: httpx.Request) -> str:
    return request.headers.get("authorization", "").removeprefix("Token ").strip()


class DeepgramConfigTests(unittest.TestCase):
    def test_load_config_deepgram_rotation_and_speed_snap(self):
        env = {
            "TELEGRAM_BOT_TOKEN": "123:FAKE",
            "ADMIN_IDS": "1",
            "DEEPGRAM_API_KEY_1": "dg_k1",
            "DEEPGRAM_API_KEY_2": "dg_k2",
            "DEEPGRAM_API_KEY_3": "dg_k3",
            "DEEPGRAM_ACTIVE_KEY_INDEX": "2",
            "DEEPGRAM_MODEL": "aura-2-thalia-en",
            "DEEPGRAM_SPEED": "0.93",
        }
        with patch.dict(os.environ, env, clear=True), patch("app.config.load_dotenv"):
            cfg = load_config()
        self.assertEqual(cfg.deepgram_keys, ("dg_k2", "dg_k3", "dg_k1"))
        self.assertEqual(cfg.deepgram_model, "aura-2-thalia-en")
        self.assertEqual(cfg.deepgram_speed, 0.95)

    def test_load_config_default_speed_is_080_and_normal_maps_none(self):
        env = {"TELEGRAM_BOT_TOKEN": "123:FAKE", "ADMIN_IDS": "1"}
        with patch.dict(os.environ, env, clear=True), patch("app.config.load_dotenv"):
            self.assertEqual(load_config().deepgram_speed, 0.80)
        with patch.dict(os.environ, {**env, "DEEPGRAM_SPEED": "default"}, clear=True), patch("app.config.load_dotenv"):
            self.assertIsNone(load_config().deepgram_speed)

    def test_load_config_rejects_invalid_speed(self):
        env = {
            "TELEGRAM_BOT_TOKEN": "123:FAKE",
            "ADMIN_IDS": "1",
            "DEEPGRAM_SPEED": "2.5",
        }
        with patch.dict(os.environ, env, clear=True), patch("app.config.load_dotenv"):
            with self.assertRaises(ValueError):
                load_config()


class DeepgramTTSTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = DB(":memory:", [1])
        self.db.update(1, levels="A1,A2,B1,B2,C1,C2", allowed=1)

    async def asyncTearDown(self):
        self.db.conn.close()

    async def test_multi_key_failover_and_zero_secrets(self):
        calls = []

        def handler(request: httpx.Request):
            tok = _auth_token(request)
            calls.append((tok, request.url.path))
            if tok == FAKE_KEYS[0]:
                return httpx.Response(402, json={"err_msg": "Insufficient credits"})
            if tok == FAKE_KEYS[1]:
                return httpx.Response(429, headers={"retry-after": "30"}, json={"err_msg": "Rate limit"})
            return httpx.Response(200, content=b"ID3MP3DATA", headers={"content-type": "audio/mpeg"})

        client = httpx.AsyncClient(base_url="https://api.deepgram.com/v1/", transport=httpx.MockTransport(handler))
        tts = DeepgramTTS(CFG_TTS, self.db, client=client)
        try:
            res = await tts.synthesize("goal")
            self.assertEqual(res.audio_bytes, b"ID3MP3DATA")
            self.assertEqual(res.slot, 3)
            self.assertFalse(res.cached)
            self.assertEqual(len(calls), 3)

            # Second call hits SQLite cache with zero extra HTTP requests.
            cached = await tts.synthesize("goal")
            self.assertTrue(cached.cached)
            self.assertEqual(len(calls), 3)

            summary = tts.summary()
            self.assertEqual(summary["requests"], 1)
            self.assertEqual(summary["cache_hits"], 1)
            self.assertEqual(summary["chars"], 4)
            self.assertEqual(summary["failovers"], 2)
            self.assertGreater(summary["est_usd"], 0.0)
            dump = json.dumps(summary)
            for secret in FAKE_KEYS:
                self.assertNotIn(secret, dump)
        finally:
            await client.aclose()

    async def test_speed_not_supported_retries_without_speed(self):
        speeds_seen = []

        def handler(request: httpx.Request):
            speeds_seen.append(request.url.params.get("speed"))
            if request.url.params.get("speed"):
                return httpx.Response(400, json={"err_code": "SPEED_NOT_SUPPORTED"})
            return httpx.Response(200, content=b"ID3OK", headers={"content-type": "audio/mpeg"})

        client = httpx.AsyncClient(base_url="https://api.deepgram.com/v1/", transport=httpx.MockTransport(handler))
        tts = DeepgramTTS(CFG_TTS, self.db, client=client)
        try:
            res = await tts.synthesize("objective", slow=True)
            self.assertEqual(speeds_seen, ["0.80", None])
            self.assertIsNone(res.speed)
            self.assertEqual(tts.stats["speed_fallbacks"], 1)
        finally:
            await client.aclose()

    async def test_balances_deduplicates_shared_project_and_handles_403(self):
        balance_hits = []

        def handler(request: httpx.Request):
            tok = _auth_token(request)
            path = request.url.path
            balance_hits.append((tok, path))
            if path == "/v1/projects":
                if tok in (FAKE_KEYS[0], FAKE_KEYS[1]):
                    return httpx.Response(200, json={"projects": [{"project_id": "proj-shared-1", "name": "Shared"}]})
                return httpx.Response(200, json={"projects": [{"project_id": "proj-other-2", "name": "Restricted"}]})
            if path == "/v1/projects/proj-shared-1/balances":
                return httpx.Response(200, json={"balances": [{"balance_id": "bal-1", "amount": 200.0, "units": "USD"}]})
            if path == "/v1/projects/proj-other-2/balances":
                return httpx.Response(403, json={"err_msg": "Insufficient permissions"})
            return httpx.Response(404)

        client = httpx.AsyncClient(base_url="https://api.deepgram.com/v1/", transport=httpx.MockTransport(handler))
        tts = DeepgramTTS(CFG_TTS, self.db, client=client)
        try:
            bal = await tts.balances()
            # Shared project counted once ($200, NOT $400), and slot 3 handles 403 gracefully.
            self.assertEqual(bal["total_usd"], 200.0)
            self.assertEqual(bal["unique_projects"], 1)
            self.assertEqual(bal["slots"][2]["error"], "нет прав billing:read")
            dump = json.dumps(bal)
            for secret in FAKE_KEYS:
                self.assertNotIn(secret, dump)

            # Cached call makes zero extra requests.
            before = len(balance_hits)
            await tts.balances(force=False)
            self.assertEqual(len(balance_hits), before)
            await tts.balances(force=True)
            self.assertGreater(len(balance_hits), before)
        finally:
            await client.aclose()

    async def test_all_keys_failing_raises_safe_tts_error(self):
        def handler(request: httpx.Request):
            return httpx.Response(503, json={"err_msg": "Unavailable"})

        client = httpx.AsyncClient(base_url="https://api.deepgram.com/v1/", transport=httpx.MockTransport(handler))
        tts = DeepgramTTS(CFG_TTS, self.db, client=client)
        try:
            with self.assertRaises(TTSError) as ctx:
                await tts.synthesize("goal")
            for secret in FAKE_KEYS:
                self.assertNotIn(secret, str(ctx.exception))
        finally:
            await client.aclose()

    async def test_bot_deepgram_audio_slow_replay_file_id_reuse_and_admin_panel(self):
        speak_speeds = []

        def handler(request: httpx.Request):
            if request.url.path == "/v1/speak":
                speak_speeds.append(request.url.params.get("speed"))
                return httpx.Response(200, content=b"ID3AUDIO", headers={"content-type": "audio/mpeg"})
            if request.url.path == "/v1/projects":
                return httpx.Response(200, json={"projects": [{"project_id": "p1", "name": "Main"}]})
            if request.url.path == "/v1/projects/p1/balances":
                return httpx.Response(200, json={"balances": [{"balance_id": "b1", "amount": 199.5, "units": "USD"}]})
            return httpx.Response(404)

        client = httpx.AsyncClient(base_url="https://api.deepgram.com/v1/", transport=httpx.MockTransport(handler))
        tts = DeepgramTTS(CFG_TTS, self.db, client=client)
        bot = AudioRecordingBot()
        model = AsyncMock()
        model.card.return_value = parse_result(CARD_JSON)
        model.stats = {}
        model.key_status = lambda: [{"slot": 1, "active": True, "cooldown_s": 0}]
        dp = build_dispatcher(self.db, model, CFG_TTS, tts=tts)

        async def send(text, uid=1):
            await dp.feed_update(bot, Update(
                update_id=1,
                message=Message(
                    message_id=1,
                    date=datetime.now(timezone.utc),
                    chat=Chat(id=uid, type="private"),
                    from_user=User(id=uid, is_bot=False, first_name="Test"),
                    text=text,
                ),
            ))

        async def press(data, uid=1):
            await dp.feed_update(bot, Update(
                update_id=2,
                callback_query=CallbackQuery(
                    id="cb",
                    from_user=User(id=uid, is_bot=False, first_name="Test"),
                    chat_instance="ci",
                    message=Message(message_id=5, date=datetime.now(timezone.utc), chat=Chat(id=uid, type="private"), text="x"),
                    data=data,
                ),
            ))

        try:
            await send("цель")
            card = [m for m in bot.sent if type(m).__name__ == "SendMessage" and "Главное значение" in m.text][-1]
            buttons = [b for row in card.reply_markup.inline_keyboard for b in row]
            aud_btn = next(b for b in buttons if "Аудио" in b.text)
            self.assertTrue(aud_btn.callback_data.startswith("aud:"))

            await press(aud_btn.callback_data)
            first_audio = [m for m in bot.sent if type(m).__name__ == "SendAudio"][-1]
            aud_buttons = [b for row in first_audio.reply_markup.inline_keyboard for b in row]
            normal_btn = next(b for b in aud_buttons if "1.0×" in b.text)
            ex_btn = next(b for b in aud_buttons if "Пример" in b.text)
            other_word_btn = next(b for b in aud_buttons if b.text == "objective")
            self.assertEqual(speak_speeds, ["0.80"])

            # Second tap reuses cached telegram_file_id (str), zero extra HTTP call.
            await press(aud_btn.callback_data)
            second_audio = [m for m in bot.sent if type(m).__name__ == "SendAudio"][-1]
            self.assertIsInstance(second_audio.audio, str)
            self.assertEqual(len(speak_speeds), 1)

            # Tapping 1.0x button calls Deepgram with no speed param (native 1.0x).
            await press(normal_btn.callback_data)
            self.assertEqual(speak_speeds, ["0.80", None])

            # Tapping example and second word buttons synthesize them cleanly.
            await press(ex_btn.callback_data)
            ex_audio = [m for m in bot.sent if type(m).__name__ == "SendAudio"][-1]
            self.assertEqual(ex_audio.title, "My goal is simple.")
            await press(other_word_btn.callback_data)
            word2_audio = [m for m in bot.sent if type(m).__name__ == "SendAudio"][-1]
            self.assertEqual(word2_audio.title, "objective")

            # Custom /say sentence works with toggle button underneath.
            await send("/say Could you repeat that slowly?")
            say_audio = [m for m in bot.sent if type(m).__name__ == "SendAudio"][-1]
            self.assertEqual(say_audio.title, "Could you repeat that slowly?")
            self.assertIn("1.0×", say_audio.reply_markup.inline_keyboard[0][0].text)

            # Non-admin blocked from adm:dg.
            self.db.update(2, allowed=1)
            await press("adm:dg", uid=2)
            self.assertTrue(any(
                type(m).__name__ == "AnswerCallbackQuery" and "администратору" in (m.text or "")
                for m in bot.sent
            ))

            # Admin opens /admin -> Deepgram panel, cycles voice & speed, runs test audio; no secret keys leaked.
            await press("adm:dg:refresh", uid=1)
            edit = [m for m in bot.sent if type(m).__name__ == "EditMessageText"][-1]
            payload = edit.rich_message.model_dump_json() if edit.rich_message else edit.text
            self.assertIn("199.50", payload)
            self.assertIn("aura-2-athena-en", payload)
            for secret in FAKE_KEYS:
                self.assertNotIn(secret, payload)

            await press("adm:dg:voice", uid=1)
            self.assertEqual(tts.model, "aura-2-thalia-en")
            await press("adm:dg:speed", uid=1)
            self.assertEqual(tts.speed, 0.90)
            before_audio = sum(1 for m in bot.sent if type(m).__name__ == "SendAudio")
            await press("adm:dg:test", uid=1)
            self.assertEqual(sum(1 for m in bot.sent if type(m).__name__ == "SendAudio"), before_audio + 1)
        finally:
            await bot.session.close()
            await client.aclose()

    async def test_legacy_aud_callback_without_deepgram_links_without_403_download(self):
        self.db.save_card_action(
            "legacy1",
            1,
            "hot",
            "жаркий",
            "hot",
            "горячий",
            "A1",
            "snippet",
            audio_url="https://api.dictionaryapi.dev/media/pronunciations/en/hot-us.mp3",
            example_word="hot",
        )
        bot = AudioRecordingBot()
        model = AsyncMock()
        dp = build_dispatcher(self.db, model, CFG_NO_TTS, tts=None)
        try:
            await dp.feed_update(bot, Update(
                update_id=3,
                callback_query=CallbackQuery(
                    id="cb",
                    from_user=User(id=1, is_bot=False, first_name="Test"),
                    chat_instance="ci",
                    message=Message(message_id=5, date=datetime.now(timezone.utc), chat=Chat(id=1, type="private"), text="x"),
                    data="aud:legacy1",
                ),
            ))
            msg = [m for m in bot.sent if type(m).__name__ == "SendMessage"][-1]
            self.assertIn("Deepgram", msg.text)
            self.assertNotIn("403", msg.text)
            self.assertTrue(msg.reply_markup.inline_keyboard[0][0].url.endswith("hot-us.mp3"))
        finally:
            await bot.session.close()

    def test_admin_deepgram_view_unconfigured(self):
        rich, fb, _ = admin_deepgram_view(None)
        self.assertIn("DEEPGRAM_API_KEY_1..6", fb)
        self.assertIn("/dgkey", fb)
        self.assertIn("DEEPGRAM_API_KEY_1..6", rich.model_dump_json())

    async def test_runtime_store_persistence_and_dgkey_command(self):
        import stat
        import tempfile
        from pathlib import Path

        rt_key1 = "dg_fake_runtime_slot1_abcdef123456"
        rt_key3 = "dg_fake_runtime_slot3_abcdef123456"

        def handler(request: httpx.Request):
            if request.url.path == "/v1/projects":
                return httpx.Response(200, json={"projects": [{"project_id": "pr1", "name": "Main"}]})
            if request.url.path == "/v1/projects/pr1/balances":
                tok = _auth_token(request)
                amt = 180.0 if tok == rt_key1 else 199.0
                return httpx.Response(200, json={"balances": [{"balance_id": tok[:8], "amount": amt, "units": "USD"}]})
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "deepgram_keys.json"
            client = httpx.AsyncClient(base_url="https://api.deepgram.com/v1/", transport=httpx.MockTransport(handler))
            tts = DeepgramTTS(CFG_NO_TTS, self.db, client=client, store_path=store)
            bot = AudioRecordingBot()
            model = AsyncMock()
            dp = build_dispatcher(self.db, model, CFG_NO_TTS, tts=tts)

            async def send(text, uid=1, msg_id=10):
                await dp.feed_update(bot, Update(
                    update_id=msg_id,
                    message=Message(
                        message_id=msg_id,
                        date=datetime.now(timezone.utc),
                        chat=Chat(id=uid, type="private"),
                        from_user=User(id=uid, is_bot=False, first_name="Test"),
                        text=text,
                    ),
                ))

            try:
                # Non-admin blocked from /dgkey.
                self.db.update(2, allowed=1)
                await send(f"/dgkey 1 {rt_key1}", uid=2, msg_id=1)
                self.assertFalse(tts.enabled())

                # Admin sets slot 1; message deleted, file chmod 0600, balance fetched, key not echoed.
                await send(f"/dgkey 1 {rt_key1}", uid=1, msg_id=2)
                self.assertTrue(any(type(m).__name__ == "DeleteMessage" and m.message_id == 2 for m in bot.sent))
                self.assertTrue(tts.enabled())
                self.assertEqual(tts.key_source(), "runtime")
                if os.name == "posix":
                    mode = stat.S_IMODE(store.stat().st_mode)
                    self.assertEqual(mode, 0o600)
                reply1 = [m for m in bot.sent if type(m).__name__ == "SendMessage"][-1].text
                self.assertIn("180.00", reply1)
                self.assertNotIn(rt_key1, reply1)

                # Adding slot 3 out-of-order still reads its own balance correctly.
                await send(f"/dgkey 3 {rt_key3}", uid=1, msg_id=3)
                reply3 = [m for m in bot.sent if type(m).__name__ == "SendMessage"][-1].text
                self.assertIn("199.00", reply3)
                self.assertNotIn(rt_key3, reply3)

                # Model & speed update + budget persistence across fresh DeepgramTTS instance.
                await send("/dgkey model aura-2-thalia-en", uid=1, msg_id=4)
                await send("/dgkey speed 0.93", uid=1, msg_id=5)
                await send("/dgkey budget all 200", uid=1, msg_id=6)
                reloaded = DeepgramTTS(CFG_NO_TTS, self.db, client=client, store_path=store)
                self.assertEqual(reloaded.keys, (rt_key1, rt_key3))
                self.assertEqual(reloaded.model, "aura-2-thalia-en")
                self.assertEqual(reloaded.speed, 0.95)
                self.assertEqual(reloaded.summary()["budget_total_usd"], 400.0)

                # Verify budget bars render cleanly when billing:read is unavailable.
                no_billing = {"updated_at": 1.0, "slots": [{"slot": 1, "balance_usd": None, "project_name": "", "error": "нет прав billing:read"}], "total_usd": None, "unique_projects": 0, "known_slots": 0}
                rich, fb, _ = admin_deepgram_view(reloaded, no_billing)
                self.assertIn("█", fb)
                self.assertIn("~$200.00", fb)
                self.assertIn("оценка", rich.model_dump_json())

                # Delete one slot and clear all.
                await send("/dgkey del 1", uid=1, msg_id=7)
                self.assertEqual(tts.keys, (rt_key3,))
                await send("/dgkey budget clear", uid=1, msg_id=8)
                self.assertIsNone(tts.summary()["budget_total_usd"])
                await send("/dgkey clear", uid=1, msg_id=9)
                self.assertFalse(tts.enabled())
                self.assertFalse(store.exists())
            finally:
                await bot.session.close()
                await client.aclose()

    async def test_access_notifications_and_descriptions(self):
        from app.bot import BOT_DESCRIPTION, BOT_SHORT_DESCRIPTION

        self.assertLessEqual(len(BOT_SHORT_DESCRIPTION), 120)
        self.assertLessEqual(len(BOT_DESCRIPTION), 512)

        bot = AudioRecordingBot()
        model = AsyncMock()
        dp = build_dispatcher(self.db, model, CFG_NO_TTS, tts=None)
        applicant = User(id=42, is_bot=False, first_name="Ali", last_name="Karimov", username="ali_dev")
        try:
            # Unauthorized /start shows clear invite message + request & copy ID buttons.
            await dp.feed_update(bot, Update(
                update_id=1,
                message=Message(
                    message_id=1,
                    date=datetime.now(timezone.utc),
                    chat=Chat(id=42, type="private"),
                    from_user=applicant,
                    text="/start",
                ),
            ))
            start_msg = [m for m in bot.sent if type(m).__name__ == "SendMessage" and m.chat_id == 42][-1]
            self.assertIn("Закрытый доступ", start_msg.text)
            self.assertNotIn("7 человек", start_msg.text)
            start_btns = [b for row in start_msg.reply_markup.inline_keyboard for b in row]
            self.assertTrue(any(b.callback_data == "request" for b in start_btns))
            self.assertTrue(any(b.copy_text and b.copy_text.text == "42" for b in start_btns))

            # Applicant sends request -> admin receives clickable name, @username, ID, inline approve/reject.
            await dp.feed_update(bot, Update(
                update_id=2,
                callback_query=CallbackQuery(
                    id="cb_req",
                    from_user=applicant,
                    chat_instance="ci",
                    message=Message(message_id=2, date=datetime.now(timezone.utc), chat=Chat(id=42, type="private"), text="x"),
                    data="request",
                ),
            ))
            admin_notice = [m for m in bot.sent if type(m).__name__ == "SendMessage" and m.chat_id == 1][-1]
            self.assertIn("Ali Karimov", admin_notice.text)
            self.assertIn("@ali_dev", admin_notice.text)
            self.assertIn("tg://user?id=42", admin_notice.text)
            admin_btns = [b for row in admin_notice.reply_markup.inline_keyboard for b in row]
            self.assertTrue(any(b.callback_data == "adm:allow:42" for b in admin_btns))
            self.assertTrue(any(b.callback_data == "adm:revoke:42" for b in admin_btns))
            user_ack = [m for m in bot.sent if type(m).__name__ == "SendMessage" and m.chat_id == 42][-1]
            self.assertIn("Заявка отправлена", user_ack.text)

            # Admin approves -> user receives onboarding welcome WITH level picker keyboard.
            await dp.feed_update(bot, Update(
                update_id=3,
                callback_query=CallbackQuery(
                    id="cb_ok",
                    from_user=User(id=1, is_bot=False, first_name="Admin"),
                    chat_instance="ci",
                    message=Message(message_id=3, date=datetime.now(timezone.utc), chat=Chat(id=1, type="private"), text="req"),
                    data="adm:allow:42",
                ),
            ))
            self.assertTrue(self.db.user(42)["allowed"])
            welcome = [m for m in bot.sent if type(m).__name__ == "SendMessage" and m.chat_id == 42][-1]
            self.assertIn("Доступ открыт", welcome.text)
            self.assertIn("/say", welcome.text)
            self.assertIsNotNone(welcome.reply_markup)
            self.assertTrue(any(b.callback_data == "lv:B1" for row in welcome.reply_markup.inline_keyboard for b in row))
        finally:
            await bot.session.close()

    async def test_register_telegram_never_blocks_startup(self):
        from aiogram.exceptions import TelegramRetryAfter
        from aiogram.methods import SetMyDescription
        from app.bot import register_telegram

        method = SetMyDescription(description="x")

        async def bad_req(**_kwargs):
            raise TelegramBadRequest(method=method, message="description rejected")

        async def long_wait(**_kwargs):
            raise TelegramRetryAfter(method=method, message="flood", retry_after=120)

        self.assertIsNone(await register_telegram(bad_req, description="x"))
        self.assertIsNone(await register_telegram(long_wait, description="x"))

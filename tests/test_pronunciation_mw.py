import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
from aiogram import Bot
from aiogram.types import Audio, CallbackQuery, Chat, Message, Update, User, Voice

from app.bot import build_dispatcher
from app.config import Config, load_config
from app.db import DB
from app.lexicon import Lexicon
from app.mw import MerriamWebster
from app.progress import progress_home_view
from app.pronunciation import phonetic_key, score_pronunciation
from app.schema import parse_result
from app.tts import DeepgramTTS

CFG_DG = Config(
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
    ("dg_fake_a_secret", "dg_fake_b_secret"),
    "aura-2-athena-en",
    0.80,
)
CARD_JSON = json.dumps({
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
            "example": {"en": "The soup is warm.", "ru": "Суп тёплый."},
        },
        {
            "en": "freezing",
            "translation": "ледяной",
            "cefr": "B1",
            "context": "неверный антоним",
            "example": {"en": "It is freezing outside.", "ru": "На улице мороз."},
        },
    ],
    "tip": "Смотрите на температуру.",
    "warning": "Уровень приблизительный.",
})


class VoiceRecordingBot(Bot):
    def __init__(self, voice_bytes=b"OggSFAKEOPUSDATA"):
        super().__init__(CFG_DG.token)
        self.sent = []
        self.voice_bytes = voice_bytes

    async def download(self, file, destination=None, timeout=30, chunk_size=65536, seek=True):
        destination.write(self.voice_bytes)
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
                message_id=100 + len(self.sent),
                date=datetime.now(timezone.utc),
                chat=Chat(id=getattr(method, "chat_id", 1), type="private"),
                audio=Audio(file_id=f"tg_aud_{len(self.sent)}", file_unique_id=f"u{len(self.sent)}", duration=1),
            )
        return Message(
            message_id=100 + len(self.sent),
            date=datetime.now(timezone.utc),
            chat=Chat(id=getattr(method, "chat_id", 1), type="private"),
            text=getattr(method, "text", "") or "rich",
        )


class PronunciationScorerTests(unittest.TestCase):
    def test_exact_word_high_confidence_scores_high(self):
        rep = score_pronunciation("key", [{"word": "key", "confidence": 0.98, "start": 0.0, "end": 0.4}])
        self.assertGreaterEqual(rep["score"], 95)
        self.assertEqual(rep["grade"], "Отлично")
        self.assertEqual(rep["words"][0]["status"], "ok")

    def test_low_confidence_word_flags_unclear_with_tip(self):
        rep = score_pronunciation("objective", [{"word": "objective", "confidence": 0.58, "start": 0.0, "end": 0.6}])
        self.assertEqual(rep["words"][0]["status"], "unclear")
        self.assertLess(rep["score"], 85)
        self.assertTrue(any("неуверенно" in t for t in rep["tips"]))

    def test_misheard_word_gives_partial_credit_and_sound_hint(self):
        rep = score_pronunciation("key", [{"word": "tea", "confidence": 0.90, "start": 0.0, "end": 0.3}])
        self.assertLess(rep["score"], 65)
        self.assertEqual(rep["words"][0]["heard"], "tea")
        self.assertTrue(any("первый звук" in t for t in rep["tips"]))
        self.assertEqual(phonetic_key("key"), phonetic_key("kee"))

    def test_contraction_matching_and_pace_feedback(self):
        words = [
            {"word": "don't", "confidence": 0.95, "start": 0.0, "end": 0.4},
            {"word": "give", "confidence": 0.96, "start": 0.5, "end": 0.8},
            {"word": "up", "confidence": 0.97, "start": 0.9, "end": 1.1},
        ]
        rep = score_pronunciation("Do not give up.", words, transcript="Don't give up.", duration_s=1.2)
        self.assertGreaterEqual(rep["score"], 90)
        self.assertIsNotNone(rep["wpm"])
        self.assertTrue(rep["pace_note"])

    def test_empty_transcript_scores_zero(self):
        rep = score_pronunciation("achieve", [], transcript="")
        self.assertEqual(rep["score"], 0)
        self.assertTrue(any("не распознана" in t for t in rep["tips"]))


class DeepgramSTTAndMWTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = DB(":memory:", [1])
        self.db.update(1, levels="A1,A2,B1,B2,C1,C2", allowed=1)

    async def asyncTearDown(self):
        self.db.conn.close()

    async def test_stt_no_keyterm_bias_failover_and_voice_scoring_flow(self):
        listen_params = []

        def dg_handler(request: httpx.Request):
            if request.url.path == "/v1/speak":
                return httpx.Response(200, content=b"ID3MP3", headers={"content-type": "audio/mpeg"})
            if request.url.path == "/v1/listen":
                tok = request.headers.get("authorization", "").removeprefix("Token ").strip()
                listen_params.append(dict(request.url.params))
                if tok == "dg_fake_a_secret":
                    return httpx.Response(402, json={"err_msg": "No credits"})
                return httpx.Response(200, json={
                    "metadata": {"duration": 2.0},
                    "results": {"channels": [{"alternatives": [{
                        "transcript": "key",
                        "confidence": 0.94,
                        "words": [{"word": "key", "confidence": 0.94, "start": 0.1, "end": 0.5}],
                    }]}]},
                })
            return httpx.Response(404)

        client = httpx.AsyncClient(base_url="https://api.deepgram.com/v1/", transport=httpx.MockTransport(dg_handler))
        tts = DeepgramTTS(CFG_DG, self.db, client=client)
        bot = VoiceRecordingBot()
        model = AsyncMock()
        dp = build_dispatcher(self.db, model, CFG_DG, tts=tts)

        async def send_text(text, msg_id=1):
            await dp.feed_update(bot, Update(
                update_id=msg_id,
                message=Message(
                    message_id=msg_id,
                    date=datetime.now(timezone.utc),
                    chat=Chat(id=1, type="private"),
                    from_user=User(id=1, is_bot=False, first_name="Test"),
                    text=text,
                ),
            ))

        async def send_voice(duration=2, msg_id=2):
            await dp.feed_update(bot, Update(
                update_id=msg_id,
                message=Message(
                    message_id=msg_id,
                    date=datetime.now(timezone.utc),
                    chat=Chat(id=1, type="private"),
                    from_user=User(id=1, is_bot=False, first_name="Test"),
                    voice=Voice(file_id="vf1", file_unique_id="vu1", duration=duration, mime_type="audio/ogg", file_size=2048),
                ),
            ))

        try:
            # Start practice for "key" and send voice note -> scored report + no keyterm bias.
            await send_text("/practice key", msg_id=1)
            self.assertIsNotNone(self.db.get_practice_target(1))
            await send_voice(duration=2, msg_id=2)
            score_msg = [m for m in bot.sent if type(m).__name__ == "SendMessage"][-1].text
            self.assertIn("Оценка произношения", score_msg)
            self.assertIn("/100", score_msg)
            self.assertIn("Deepgram Nova-3", score_msg)
            for params in listen_params:
                self.assertNotIn("keyterm", params)
                self.assertNotIn("keywords", params)
                self.assertEqual(params.get("model"), "nova-3")

            summary = tts.summary()
            self.assertEqual(summary["stt_requests"], 1)
            self.assertEqual(summary["stt_seconds"], 2.0)
            self.assertGreater(summary["est_usd"], 0.0)
            # /progress displays speech score metric after attempt.
            rich, fb, _ = progress_home_view(self.db, 1, datetime.now(timezone.utc).date().isoformat())
            self.assertIn("Речь", fb)
            self.assertIn("Речь (ср.)", rich.model_dump_json())

            # Too-long voice message rejected cleanly.
            await send_voice(duration=30, msg_id=3)
            self.assertIn("20 секунд", [m for m in bot.sent if type(m).__name__ == "SendMessage"][-1].text)
            # Free-form voice check without active session.
            self.db.clear_practice_target(1)
            await send_voice(duration=2, msg_id=4)
            free_msg = [m for m in bot.sent if type(m).__name__ == "SendMessage"][-1]
            self.assertIn("Распознано", free_msg.text)
            # Tapping the "Повторить" (prac:) button re-activates a practice session for that phrase.
            prac_data = free_msg.reply_markup.inline_keyboard[0][1].callback_data
            self.assertTrue(prac_data.startswith("prac:"))
            await dp.feed_update(bot, Update(
                update_id=5,
                callback_query=CallbackQuery(
                    id="cb_prac_1",
                    from_user=User(id=1, is_bot=False, first_name="Test"),
                    chat_instance="ci1",
                    data=prac_data,
                    message=Message(
                        message_id=5,
                        date=datetime.now(timezone.utc),
                        chat=Chat(id=1, type="private"),
                        text="old",
                    ),
                ),
            ))
            self.assertEqual(self.db.get_practice_target(1)["target_text"], "key")
        finally:
            await bot.session.close()
            await client.aclose()

    async def test_merriam_webster_client_mwkey_define_and_antonym_flag(self):
        calls = []

        def mw_handler(request: httpx.Request):
            calls.append(request.url.path)
            if "/collegiate/json/" in request.url.path:
                if request.url.params.get("key") == "mw_bad_key_123456":
                    return httpx.Response(200, text="Invalid API key. Not subscribed.")
                return httpx.Response(200, json=[{
                    "fl": "adjective",
                    "hwi": {"prs": [{"mw": "ˈhät"}]},
                    "shortdef": ["having a high temperature"],
                }])
            if "/thesaurus/json/" in request.url.path:
                return httpx.Response(200, json=[{
                    "meta": {"syns": [["warm", "heated"]], "ants": [["freezing", "cold"]]},
                    "shortdef": ["having a high degree of heat"],
                }])
            return httpx.Response(404)

        def lex_handler(request: httpx.Request):
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmp:
            mw_store = Path(tmp) / "mw_keys.json"
            mw_client = httpx.AsyncClient(base_url="https://www.dictionaryapi.com/api/v3/references/", transport=httpx.MockTransport(mw_handler))
            lex_client = httpx.AsyncClient(transport=httpx.MockTransport(lex_handler))
            mw = MerriamWebster(CFG_DG, self.db, client=mw_client, store_path=mw_store)
            lexicon = Lexicon(self.db, client=lex_client, mw=mw)
            bot = VoiceRecordingBot()
            model = AsyncMock()
            dp = build_dispatcher(self.db, model, CFG_DG, lexicon=lexicon, mw=mw)

            async def send(text, uid=1, msg_id=1):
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
                dk = "mw_fake_dict_key_123456"
                tk = "mw_fake_thes_key_123456"
                # Non-admin blocked from /mwkey.
                self.db.update(2, allowed=1)
                await send(f"/mwkey dict {dk}", uid=2, msg_id=1)
                self.assertFalse(mw.enabled())

                # Admin adds both keys; messages deleted, chmod 0600 on POSIX, secrets not echoed.
                await send(f"/mwkey dict {dk}", uid=1, msg_id=2)
                await send(f"/mwkey thes {tk}", uid=1, msg_id=3)
                self.assertTrue(any(type(m).__name__ == "DeleteMessage" and m.message_id == 2 for m in bot.sent))
                self.assertTrue(any(type(m).__name__ == "DeleteMessage" and m.message_id == 3 for m in bot.sent))
                if os.name == "posix":
                    self.assertEqual(stat.S_IMODE(mw_store.stat().st_mode), 0o600)
                for m in bot.sent:
                    if type(m).__name__ == "SendMessage":
                        self.assertNotIn(dk, m.text)
                        self.assertNotIn(tk, m.text)

                # /define returns MW definition + synonyms + antonyms + attribution and caches.
                await send("/define hot", uid=1, msg_id=4)
                def_msg = [m for m in bot.sent if type(m).__name__ == "SendMessage"][-1].text
                self.assertIn("having a high temperature", def_msg)
                self.assertIn("warm", def_msg)
                self.assertIn("freezing", def_msg)
                self.assertIn("Merriam-Webster", def_msg)
                before = len(calls)
                await mw.lookup("hot")
                self.assertEqual(len(calls), before)

                # Lexicon.enrich_card flags MW antonym "freezing".
                card = parse_result(CARD_JSON)
                info = await lexicon.enrich_card(card, ("A1", "B1"))
                self.assertTrue(any("freezing" in n and "антоним" in n for n in info["notes"]))
                self.assertGreaterEqual(lexicon.stats["mw_hits"], 1)

                # Plain-text invalid key response fails soft without crashing.
                mw.set_runtime_key("dict", "mw_bad_key_123456")
                res_bad = await mw.lookup("newword")
                self.assertEqual(res_bad["defs"], ["having a high degree of heat"])
                await send("/mwkey clear", uid=1, msg_id=5)
                self.assertFalse(mw.enabled())
                self.assertFalse(mw_store.exists())
            finally:
                await bot.session.close()
                await mw_client.aclose()
                await lex_client.aclose()

    def test_load_config_mw_env_vars(self):
        env = {
            "TELEGRAM_BOT_TOKEN": "123:FAKE",
            "ADMIN_IDS": "1",
            "MERRIAM_WEBSTER_DICT_KEY": "dk_123",
            "MERRIAM_WEBSTER_THES_KEY": "tk_456",
        }
        from unittest.mock import patch
        with patch.dict(os.environ, env, clear=True), patch("app.config.load_dotenv"):
            cfg = load_config()
        self.assertEqual(cfg.mw_dict_key, "dk_123")
        self.assertEqual(cfg.mw_thes_key, "tk_456")

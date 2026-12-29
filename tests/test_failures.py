import json
import unittest
from datetime import datetime,timezone
from unittest.mock import AsyncMock
from dataclasses import replace
import httpx
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage
from app.db import DB
from app.llm import Gemini,ModelError
from app.schema import parse_result
from app.scheduler import deliver
from test_bot import CFG,DATA,RecordingBot

class FailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_ambiguous_network_send_never_repeats(self):
        db=DB(":memory:",[1])
        db.update(1,timezone="UTC",send_time="00:00",word_count=1,levels="B1")
        bot=RecordingBot()
        bot.send_message=AsyncMock(side_effect=TelegramNetworkError(method=SendMessage(chat_id=1,text="x"),message="timeout"))
        model=AsyncMock()
        model.candidates.return_value=["цель"]
        model.card.return_value=parse_result(json.dumps(DATA))
        day=datetime.now(timezone.utc).date().isoformat()
        await deliver(bot,db,model,db.user(1),day)
        await deliver(bot,db,model,db.user(1),day)
        bot.send_message.assert_awaited_once()
        status=db.conn.execute("SELECT status FROM deliveries").fetchone()[0]
        self.assertEqual(status,"uncertain")
        await bot.session.close()
        db.conn.close()
    async def test_429_is_not_retried_with_other_key(self):
        model=Gemini(replace(CFG,external=True,key="test",model="test-model"))
        calls=[]
        def handler(request):
            calls.append(request)
            return httpx.Response(429,json={"error":{"message":"private detail"}})
        await model.client.aclose()
        model.client=httpx.AsyncClient(base_url="https://example.test/",transport=httpx.MockTransport(handler))
        with self.assertRaises(ModelError) as error:
            await model.card("цель",{"level":"B1","topics":""})
        self.assertEqual(len(calls),1)
        self.assertNotIn("private detail",str(error.exception))
        await model.client.aclose()
    async def test_429_fails_over_to_next_key_without_sleep(self):
        model=Gemini(replace(CFG,external=True,key="one",keys=("one","two"),model="test-model"))
        used=[]
        def handler(request):
            key=request.headers["x-goog-api-key"]
            used.append(key)
            if key=="one":
                return httpx.Response(429,json={"error":{"details":[
                    {"violations":[{"quotaId":"GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]},
                    {"retryDelay":"60s"}]}})
            return httpx.Response(200,json={"candidates":[{"finishReason":"STOP",
                "content":{"parts":[{"text":json.dumps(DATA,ensure_ascii=False)}]}}]})
        await model.client.aclose()
        model.client=httpx.AsyncClient(base_url="https://example.test/",transport=httpx.MockTransport(handler))
        try:
            result=await model.card("цель",{"level":"B1","topics":""})
            self.assertEqual(result.words[0].en,"goal")
            self.assertEqual(used,["one","two"])
            await model.card("цель",{"level":"B1","topics":""})
            self.assertEqual(used,["one","two","two"])
        finally:
            await model.client.aclose()
    async def test_all_keys_limited_stops_without_repeated_calls(self):
        model=Gemini(replace(CFG,external=True,key="one",keys=("one","two"),model="test-model"))
        used=[]
        def handler(request):
            used.append(request.headers["x-goog-api-key"])
            return httpx.Response(429,json={"error":{"details":[
                {"violations":[{"quotaId":"GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}})
        await model.client.aclose()
        model.client=httpx.AsyncClient(base_url="https://example.test/",transport=httpx.MockTransport(handler))
        try:
            with self.assertRaises(ModelError):
                await model.card("цель",{"level":"B1","topics":""})
            with self.assertRaises(ModelError):
                await model.card("цель",{"level":"B1","topics":""})
            self.assertEqual(used,["one","two"])
        finally:
            await model.client.aclose()
    async def test_503_recovers_after_retry(self):
        model=Gemini(replace(CFG,external=True,key="test",model="test-model"))
        calls=[]
        def handler(request):
            calls.append(request)
            if len(calls)==1:
                return httpx.Response(503,json={"error":{"message":"temporarily unavailable"}})
            return httpx.Response(200,json={"candidates":[{"finishReason":"STOP",
                "content":{"parts":[{"text":json.dumps(DATA,ensure_ascii=False)}]}}]})
        await model.client.aclose()
        model.client=httpx.AsyncClient(base_url="https://example.test/",transport=httpx.MockTransport(handler))
        try:
            result=await model.card("цель",{"level":"B1","topics":""})
            self.assertEqual(result.words[0].en,"goal")
            self.assertEqual(len(calls),2)
        finally:
            await model.client.aclose()
    async def test_daily_quota_message(self):
        model=Gemini(replace(CFG,external=True,key="test",model="test-model"))
        try:
            response=httpx.Response(429,json={"error":{"details":[
                {"violations":[{"quotaId":"GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},
                {"retryDelay":"3600s"}]}})
            with self.assertRaises(ModelError) as error:
                model.status(response)
            self.assertIn("Дневной лимит",str(error.exception))
        finally:
            await model.client.aclose()
    async def test_minute_quota_message(self):
        model=Gemini(replace(CFG,external=True,key="test",model="test-model"))
        try:
            response=httpx.Response(429,json={"error":{"details":[
                {"violations":[{"quotaId":"GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]},
                {"retryDelay":"22.5s"}]}})
            with self.assertRaises(ModelError) as error:
                model.status(response)
            self.assertIn("Минутный лимит",str(error.exception))
            self.assertIn("22",str(error.exception))
        finally:
            await model.client.aclose()
    async def test_truncated_generation_not_accepted(self):
        model=Gemini(replace(CFG,external=True,key="test",model="test-model"))
        await model.client.aclose()
        model.client=httpx.AsyncClient(base_url="https://example.test/",
            transport=httpx.MockTransport(lambda request:httpx.Response(200,json={
                "candidates":[{"finishReason":"MAX_TOKENS","content":{"parts":[{"text":"{}"}]}}]})))
        with self.assertRaises(ModelError):
            await model.card("цель",{"level":"B1","topics":""})
        await model.client.aclose()
    async def test_models_fails_over_to_next_key(self):
        model=Gemini(replace(CFG,external=True,key="one",keys=("one","two"),model="test-model"))
        used=[]
        def handler(request):
            key=request.headers["x-goog-api-key"]
            used.append(key)
            if key=="one":
                return httpx.Response(401,json={"error":{"message":"invalid key"}})
            return httpx.Response(200,json={"models":[
                {"name":"models/test-model","supportedGenerationMethods":["generateContent"]}]})
        await model.client.aclose()
        model.client=httpx.AsyncClient(base_url="https://example.test/",transport=httpx.MockTransport(handler))
        try:
            names=await model.models()
            self.assertEqual(names,["test-model"])
            self.assertEqual(used,["one","two"])
        finally:
            await model.client.aclose()


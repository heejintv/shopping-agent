"""A2A 2라운드 재검증 테스트.

QA-02: 캐시는 임시 파일에 쓴 뒤 교체(원자적 저장)하고, 깨진 캐시 파일은 무시한다
       (/cached는 404, /search·/search/stream은 새로 검색해서 캐시를 다시 만든다).
SEC-03: 검색·상담 실패 로그 5곳은 claude_errors.mask를 거쳐 키·토큰이 ***로만 남는다.
Supabase·검색 엔진은 가짜로 바꾼다.

실행: python -m unittest discover -s tests -v
"""

import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # noqa: E401,E702  tests/ (안전장치 찾기)
import _no_external  # noqa: E402,F401  실제 Gemini·Claude·Supabase 호출 차단: 다른 import보다 먼저

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="pickit-test-"))

import app as server  # noqa: E402
import auth  # noqa: E402
import chat  # noqa: E402
import members  # noqa: E402
import react_graph  # noqa: E402
from gemini import EngineError  # noqa: E402

server.ASYNC_LOG = False
GOOD = {"Authorization": "Bearer good-token"}
USER = {"id": "11111111-2222-3333-4444-555555555555", "email": "user@example.com"}
PRODUCTS = [{"brand": "A", "model": "M1", "price": 10000}]

# 가짜 키 (실제 키 아님). 로그에 이 원문이 남으면 안 됨
FAKE_ANT = "sk-ant-" + "Fake0123456789abcdef"
FAKE_GOOGLE = "AIza" + "F" * 35
FAKE_BEARER = "fake.bearer-token_123"
LEAKY = f"upstream failed key={FAKE_ANT} Authorization: Bearer {FAKE_BEARER}"
LEAKY_CAUSE = f"proxy said {FAKE_GOOGLE}"


class Base(unittest.TestCase):
    def setUp(self):
        self.cache = Path(tempfile.mkdtemp(prefix="pickit-cache-"))
        self.addCleanup(shutil.rmtree, self.cache, True)
        for p in (mock.patch.object(server, "CACHE_DIR", self.cache),
                  mock.patch.object(auth, "fetch_user", side_effect=lambda t: USER if t == "good-token" else
                                    (_ for _ in ()).throw(auth.AuthError("로그인이 만료됐어요."))),
                  mock.patch.object(members, "get_role", side_effect=lambda uid, fresh=False: "user"),
                  mock.patch.object(members, "count_today", return_value=0),
                  mock.patch.object(members, "log_usage"),
                  mock.patch.object(server, "is_local_request", return_value=False),
                  mock.patch.object(server.stats, "record_request")):
            p.start()
        self.addCleanup(mock.patch.stopall)
        self.client = server.app.test_client()


# ---------- QA-02 ----------

class BrokenCacheTest(Base):
    def broken(self, q):
        path = server.cache_path(q, "")
        path.write_text("{", encoding="utf-8")   # 저장 중 잘린 JSON
        return path

    def fake_perform(self, calls):
        def run(q, c, path, engine, *args, **kw):
            calls.append(q)
            data = {"query": q, "condition": None, "products": PRODUCTS, "searched_at": server.now_kst()}
            server.write_json_atomic(path, data)
            return dict(data)
        return run

    def test_cached_broken_is_404(self):
        self.broken("무선 청소기")
        res = self.client.get("/cached", query_string={"q": "무선 청소기"})
        self.assertEqual(res.status_code, 404, res.get_json())

    def test_search_broken_searches_again(self):
        path = self.broken("무선 청소기")
        calls = []
        with mock.patch.object(server, "perform_search", side_effect=self.fake_perform(calls)):
            res = self.client.get("/search", query_string={"q": "무선 청소기"}, headers=GOOD)
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertFalse(res.get_json().get("cached"))
        self.assertEqual(calls, ["무선 청소기"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["query"], "무선 청소기")   # 캐시 복구

    def test_stream_broken_searches_again(self):
        path = self.broken("무선 청소기")
        calls = []
        with mock.patch.object(server, "perform_search", side_effect=self.fake_perform(calls)):
            body = self.client.get("/search/stream", query_string={"q": "무선 청소기"},
                                   headers=GOOD).get_data(as_text=True)
        self.assertIn("event: result", body)
        self.assertNotIn("event: error", body)
        self.assertEqual(calls, ["무선 청소기"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["query"], "무선 청소기")


class AtomicWriteTest(Base):
    def test_failed_write_keeps_original(self):
        """쓰다가 실패해도(직렬화 오류 등) 원래 파일은 잘리지 않고 임시 파일도 남지 않음."""
        path = self.cache / "a.json"
        server.write_json_atomic(path, {"query": "원본"})
        with self.assertRaises(TypeError):
            server.write_json_atomic(path, {"query": "새것", "bad": object()})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"query": "원본"})
        self.assertEqual([p.name for p in self.cache.iterdir()], ["a.json"])

    def test_uses_replace(self):
        path = self.cache / "b.json"
        with mock.patch.object(server.os, "replace", wraps=os.replace) as rep:
            server.write_json_atomic(path, {"query": "x"})
        rep.assert_called_once()
        self.assertEqual(Path(rep.call_args[0][1]), path)

    def test_perform_search_and_touch_recent_use_atomic(self):
        path = self.cache / "c.json"
        with mock.patch.object(server, "run_search", return_value={"products": list(PRODUCTS)}), \
             mock.patch.object(server, "verify_links", return_value=[]), \
             mock.patch.object(server, "retry_links", return_value=None), \
             mock.patch.object(server, "write_json_atomic", wraps=server.write_json_atomic) as w:
            server.perform_search("무선 마우스", "", path, "gemini")
            server.touch_recent(path, {})
        self.assertEqual(w.call_count, 2)


# ---------- SEC-03 ----------

class LogMaskTest(Base):
    def assert_masked(self, logs):
        text = "\n".join(logs.output)
        for raw in (FAKE_ANT, FAKE_GOOGLE, FAKE_BEARER):
            self.assertNotIn(raw, text)
        self.assertIn("***", text)

    def leaky_error(self):
        e = EngineError(LEAKY, code=502)
        e.__cause__ = RuntimeError(LEAKY_CAUSE)
        return e

    def test_search(self):
        with mock.patch.object(server, "perform_search", side_effect=self.leaky_error()), \
             self.assertLogs(server.app.logger, "WARNING") as logs:
            self.client.get("/search", query_string={"q": "무선 마우스"}, headers=GOOD)
        self.assert_masked(logs)

    def test_search_stream(self):
        with mock.patch.object(server, "perform_search", side_effect=self.leaky_error()), \
             self.assertLogs(server.app.logger, "WARNING") as logs:
            self.client.get("/search/stream", query_string={"q": "무선 마우스"}, headers=GOOD).get_data()
        self.assert_masked(logs)

    def test_chat(self):
        body = {"question": "가성비 하나만", "results": {"query": "무선 마우스", "products": PRODUCTS}}
        with mock.patch.object(chat, "answer", side_effect=self.leaky_error()), \
             self.assertLogs(server.app.logger, "WARNING") as logs:
            self.client.post("/chat", json=body, headers=GOOD)
        self.assert_masked(logs)

    def test_chat_action_step(self):
        body = {"sentence": "에어팟 찜해줘", "results": {"query": "에어팟", "products": PRODUCTS}, "favorites": []}
        with mock.patch.object(react_graph, "run", side_effect=self.leaky_error()), \
             self.assertLogs(server.app.logger, "WARNING") as logs:
            self.client.post("/chat/action/step", json=body, headers=GOOD)
        self.assert_masked(logs)

    def test_500_handler(self):
        err = mock.Mock(original_exception=RuntimeError(LEAKY + " " + LEAKY_CAUSE))
        with server.app.test_request_context("/x"), self.assertLogs(server.app.logger, "ERROR") as logs:
            server.server_error(err)
        self.assert_masked(logs)


if __name__ == "__main__":
    unittest.main()

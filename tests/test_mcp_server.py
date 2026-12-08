"""개발용 MCP 서버(mcp_server.py) 도구 테스트. Supabase·Render는 가짜 (네트워크 없음).

- 6개 도구 등록·읽기 전용 표시, Supabase는 GET(조회)만
- Supabase 키가 도구 결과에 절대 안 나옴 (오류일 때도)
- 이메일·user_id 가림, 검색어·명령 앞 30자, 최대 건수 제한
- 보고서 요약·실행 기록·내 찜·서버 상태
- Render 로그 검색: GET만, Render 키·서비스 ID가 결과에 안 나옴, 로그 속 키·이메일 가림
- 호출 로그(logs/mcp_calls.log): MCP 경유 호출만 한 줄씩, 키·인자·결과 내용 없음
- tools/mcp_client_test.py: 결과 요약·로그 줄 세기

실행: python -m unittest discover -s tests -v
"""

import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # noqa: E401,E702  tests/ (안전장치 찾기)
import _no_external  # noqa: E402,F401  실제 Gemini·Claude·Supabase 호출 차단: 다른 import보다 먼저

import asyncio
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import mcp_server
    sys.path.insert(0, str(ROOT / "tools"))
    import mcp_client_test
except ImportError:   # mcp 패키지가 없으면 건너뜀
    mcp_server = mcp_client_test = None

SECRET = "sb_secret_TEST_DO_NOT_LEAK_123"
RENDER_KEY = "rnd_TESTrenderKEYdoNOTleak99"
SERVICE_ID = "srv-testservice123"
OWNER_ID = "tea-testowner456"
UID = "11111111-2222-3333-4444-555555555555"


class FakeResp(io.BytesIO):
    def __init__(self, data, status=200):
        super().__init__(json.dumps(data).encode("utf-8"))
        self.status = status
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


@unittest.skipUnless(mcp_server, "mcp 패키지 없음")
class McpServerTest(unittest.TestCase):
    def setUp(self):
        self.db = {}            # 테이블 → 행 목록 (또는 HTTP 오류 코드)
        self.web = {}           # 경로(/health) → 응답
        self.reqs = []          # (method, url, headers)
        env = {"SUPABASE_URL": "https://fake.supabase.co", "SUPABASE_SERVICE_KEY": SECRET,
               "PICKIT_MY_USER_ID": "", "PICKIT_RENDER_URL": "", "GEMINI_DAILY_LIMIT": "0",
               "RENDER_API_KEY": RENDER_KEY, "RENDER_SERVICE_ID": SERVICE_ID}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch("urllib.request.urlopen", self.urlopen)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(mcp_server.daily_report, "load_events", lambda s, e: [])
        p.start()
        self.addCleanup(p.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.call_log = Path(tmp.name) / "logs" / "mcp_calls.log"   # 진짜 logs/에는 쓰지 않음
        p = mock.patch.object(mcp_server, "CALL_LOG", self.call_log)
        p.start()
        self.addCleanup(p.stop)

    def urlopen(self, req, timeout=None):
        url = req.full_url
        self.reqs.append((req.get_method(), url, dict(req.headers)))
        u = urllib.parse.urlsplit(url)
        if u.path.startswith("/rest/v1/"):
            data = self.db.get(u.path.removeprefix("/rest/v1/"), [])
        else:
            data = self.web.get(u.path, {"ok": True})
        if isinstance(data, int):
            raise urllib.error.HTTPError(url, data, "err", {}, io.BytesIO(SECRET.encode()))
        return FakeResp(data)

    def params(self, table):
        """마지막으로 table을 읽은 요청의 쿼리."""
        url = [u for _, u, _ in self.reqs if f"/rest/v1/{table}?" in u][-1]
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))

    def call_all(self):
        return [mcp_server.get_usage_stats("2026-11-19"), mcp_server.list_recent_logs(), mcp_server.get_latest_report(),
                mcp_server.list_report_runs(), mcp_server.list_my_recent_favorites(), mcp_server.get_server_health()]

    # ---------- 공통 규칙 ----------

    def test_tools_registered_read_only(self):
        tools = asyncio.run(mcp_server.mcp.list_tools())
        self.assertEqual({t.name for t in tools}, {"get_usage_stats", "list_recent_logs", "get_latest_report",
                                                   "list_report_runs", "list_my_recent_favorites", "get_server_health",
                                                   "search_render_logs"})
        for t in tools:
            self.assertTrue(t.annotations.readOnlyHint, t.name)
            self.assertFalse(t.annotations.destructiveHint, t.name)

    def test_supabase_select_only(self):
        self.db["profiles"] = [{"id": UID}]
        self.call_all()
        sb = [(m, u) for m, u, _ in self.reqs if "/rest/v1/" in u]
        self.assertTrue(sb)
        self.assertEqual({m for m, _ in sb}, {"GET"})
        src = (ROOT / "mcp_server.py").read_text(encoding="utf-8")
        for word in ('"POST"', '"PATCH"', '"DELETE"', '"PUT"', "save_report", "approve_report", "log_run", "log_usage",
                     "update_outcome", "gemini", "report_crew", "subprocess"):
            self.assertNotIn(word, src)

    def test_secret_never_in_results(self):
        self.db["profiles"] = [{"id": UID}]
        ok = json.dumps(self.call_all(), ensure_ascii=False)
        for t in ("usage_logs", "reports", "report_runs", "profiles", "favorites"):
            self.db[t] = 500
        bad = json.dumps(self.call_all(), ensure_ascii=False)
        self.assertNotIn(SECRET, ok + bad)
        self.assertNotIn("SUPABASE_SERVICE_KEY", ok + bad)
        self.assertIn("Supabase", bad)   # 짧은 오류 문구만
        self.assertTrue(any(SECRET in h.get("Apikey", "") for _, u, h in self.reqs if "/rest/v1/" in u))   # 키는 헤더에만

    # ---------- 도구별 ----------

    def test_usage_stats(self):
        at = "2026-11-19T10:00:00+09:00"
        self.db["usage_logs"] = [
            {"created_at": at, "user_id": UID, "action": "search", "status": "ok", "query": "에어팟", "duration_ms": 2000},
            {"created_at": at, "user_id": UID, "action": "search", "status": "ok", "query": "에어팟", "duration_ms": 4000},
            {"created_at": at, "user_id": UID, "action": "search", "status": "error", "query": "키보드", "error_kind": "timeout"},
            {"created_at": at, "user_id": UID, "action": "search", "status": "cached", "query": "에어팟"},
            {"created_at": at, "user_id": UID, "action": "chat", "status": "ok", "query": "[실행] 제일 싼 거 찜해줘"},
            {"created_at": "2026-11-20T10:00:00+09:00", "user_id": UID, "action": "search", "status": "ok", "duration_ms": 1},
        ]
        r = mcp_server.get_usage_stats("2026-11-19")
        self.assertTrue(r["ok"])
        self.assertEqual((r["date"], r["searches"], r["search_ok"], r["search_failed"], r["commands"]), ("2026-11-19", 4, 2, 1, 1))
        self.assertEqual(r["avg_search_sec"], 3.0)
        self.assertAlmostEqual(r["fail_rate_pct"], 33.3, places=0)
        self.assertEqual(r["fail_kinds"]["시간 초과"], 1)
        self.assertIn("검색 실패율", " ".join(r["anomalies"]))
        self.assertNotIn("email", self.params("usage_logs")["select"])   # 이메일은 읽지 않음
        self.assertFalse(mcp_server.get_usage_stats("2026/11/19")["ok"])
        self.assertFalse(mcp_server.get_usage_stats("2999-01-01")["ok"])

    def test_recent_logs_masked_and_limited(self):
        long_q = "[실행] 내 메일 me@example.com 으로 " + "가" * 50
        self.db["usage_logs"] = [{"id": 1, "created_at": "t", "user_id": UID, "email": "me@example.com",
                                  "action": "chat", "status": "ok", "query": long_q},
                                 {"id": 2, "created_at": "t", "user_id": UID, "action": "search", "status": "ok", "query": "에어팟"}]
        r = mcp_server.list_recent_logs(limit=100, action="chat", status="ok")
        q = self.params("usage_logs")
        self.assertEqual((q["limit"], q["action"], q["status"]), ("50", "eq.chat", "eq.ok"))
        self.assertNotIn("email", q["select"])
        a, b = r["logs"]
        self.assertEqual(a["kind"], "⚡")
        self.assertLessEqual(len(a["text"]), 30)
        self.assertTrue(a["text"].startswith("내 메일 [이메일]"))
        self.assertEqual(a["user"], b["user"])
        self.assertTrue(a["user"].startswith("사용자#"))
        out = json.dumps(r, ensure_ascii=False)
        self.assertNotIn(UID, out)
        self.assertNotIn("example.com", out)
        n = len(self.reqs)
        self.assertFalse(mcp_server.list_recent_logs(action="delete")["ok"])
        self.assertFalse(mcp_server.list_recent_logs(status="x")["ok"])
        self.assertEqual(len(self.reqs), n)   # 잘못된 값은 조회도 안 함
        mcp_server.list_recent_logs(limit=0)
        self.assertEqual(self.params("usage_logs")["limit"], "1")

    def test_recent_logs_date_range_and_offset(self):
        self.db["usage_logs"] = [{"id": i, "created_at": "t", "action": "search", "status": "ok"} for i in range(50)]
        r = mcp_server.list_recent_logs(limit=50, start="2026-11-07", end="2026-12-06", offset=50)
        q = self.params("usage_logs")
        self.assertEqual(q["and"], "(created_at.gte.2026-11-07T00:00:00+09:00,created_at.lt.2026-12-07T00:00:00+09:00)")
        self.assertEqual((q["offset"], q["limit"], q["order"]), ("50", "50", "created_at.desc,id.desc"))
        self.assertEqual((r["count"], r["offset"], r["next_offset"]), (50, 50, 100))   # 꽉 참 → 다음 페이지
        self.db["usage_logs"] = self.db["usage_logs"][:3]
        r = mcp_server.list_recent_logs(limit=50, start="2026-12-01", offset=100)
        q = self.params("usage_logs")
        self.assertEqual(q["and"], "(created_at.gte.2026-12-01T00:00:00+09:00)")
        self.assertEqual(r["next_offset"], None)   # 끝
        mcp_server.list_recent_logs(end="2026-12-06", offset=-5)
        q = self.params("usage_logs")
        self.assertEqual(q["and"], "(created_at.lt.2026-12-07T00:00:00+09:00)")
        self.assertNotIn("offset", q)   # 음수는 0으로
        mcp_server.list_recent_logs()
        self.assertNotIn("and", self.params("usage_logs"))   # 범위 없으면 제한 없음

    def test_recent_logs_bad_range(self):
        n = len(self.reqs)
        for kw in ({"start": "2026/11/07"}, {"end": "2026-02-30"}, {"start": "2026-12-06", "end": "2026-11-07"},
                   {"start": "2026-11-07),or=(id.gt.0"}):
            r = mcp_server.list_recent_logs(**kw)
            self.assertFalse(r["ok"], kw)
        self.assertEqual(len(self.reqs), n)   # 잘못된 범위면 부르지 않음

    def test_latest_report(self):
        self.assertIsNone(mcp_server.get_latest_report()["report"])
        metrics = [{"id": "search.total", "label": "검색 요청 수", "value": 12, "unit": "회"},
                   {"id": "action.total", "label": "⚡ 명령 수", "value": 3, "unit": "회"}]
        self.db["reports"] = [{"date": "2026-11-19", "status": "draft", "source": "auto", "created_at": "t", "report": {
            "aggregates": {"metrics": metrics, "cards": ["search.total", "action.total", "search.avg_sec"],
                           "anomalies": [{"triggered": True, "text": "검색 실패율 20%"}, {"triggered": None, "text": None}]},
            "draft": {"anomalies": ["실패 늘어남"]}, "verdict": "ok"}}]
        r = mcp_server.get_latest_report()["report"]
        self.assertEqual((r["date"], r["status"]), ("2026-11-19", "draft"))
        self.assertEqual(r["cards"], [{"label": "검색 요청 수", "value": 12, "unit": "회"}, {"label": "⚡ 명령 수", "value": 3, "unit": "회"}])
        self.assertEqual(r["anomalies"], ["검색 실패율 20%"])
        self.assertEqual(r["draft_anomalies"], ["실패 늘어남"])
        q = self.params("reports")
        self.assertEqual((q["order"], q["limit"]), ("created_at.desc", "1"))

    def test_report_runs(self):
        self.db["report_runs"] = [{"at": "t", "source": "auto", "status": "failed", "reason": "gemini", "report_date": "2026-11-19",
                                   "detail": [{}, {}]},
                                  {"at": "t", "source": "manual", "status": "ok", "reason": None, "report_date": "2026-11-18"}]
        r = mcp_server.list_report_runs(limit=999)
        self.assertEqual(self.params("report_runs")["limit"], "50")
        self.assertIn("practice", self.params("report_runs")["or"])
        self.assertEqual([(x["status"], x["reason"], x["mismatches"]) for x in r["runs"]],
                         [("실패", "Gemini 오류", 2), ("성공", None, None)])

    def test_my_favorites_only(self):
        self.db["profiles"] = [{"id": UID}]
        self.db["favorites"] = [{"item": {"brand": "로지텍", "model": "K295", "price": 39000, "currency": "KRW"}, "created_at": "t"}]
        r = mcp_server.list_my_recent_favorites(limit=5)
        self.assertEqual(r["favorites"], [{"name": "로지텍 K295", "price": 39000, "currency": "KRW", "saved_at": "t"}])
        q = self.params("favorites")
        self.assertEqual((q["user_id"], q["limit"]), (f"eq.{UID}", "5"))
        self.assertEqual(self.params("profiles")["role"], "eq.admin")
        self.assertNotIn(UID, json.dumps(r))
        # 관리자가 여러 명이면 PICKIT_MY_USER_ID 없이는 읽지 않음
        self.db["profiles"] = [{"id": UID}, {"id": "other"}]
        self.reqs.clear()
        r = mcp_server.list_my_recent_favorites()
        self.assertFalse(r["ok"])
        self.assertIn("PICKIT_MY_USER_ID", r["error"])
        self.assertFalse(any("/favorites?" in u for _, u, _ in self.reqs))
        with mock.patch.dict(os.environ, {"PICKIT_MY_USER_ID": "mine"}):
            mcp_server.list_my_recent_favorites()
        self.assertEqual(self.params("favorites")["user_id"], "eq.mine")

    def test_server_health(self):
        self.web["/health"] = {"ok": True, "daily_limit": 5}
        self.web["/stats"] = {"today": {"total": 7}}
        r = mcp_server.get_server_health()
        self.assertTrue(r["url"].startswith("https://") and "onrender.com" in r["url"])   # config.js RENDER_URL
        self.assertEqual(r["health"]["data"], {"ok": True, "daily_limit": 5})
        self.assertEqual(r["stats"]["data"]["today"]["total"], 7)
        self.assertFalse(any("/rest/v1/" in u for _, u, _ in self.reqs))   # Supabase는 안 부름
        self.web["/stats"] = 503
        self.assertEqual(mcp_server.get_server_health()["stats"], {"ok": False, "status": 503, "error": "HTTP 503"})

    # ---------- Render 로그 ----------

    def render_setup(self, logs):
        self.web[f"/v1/services/{SERVICE_ID}"] = {"id": SERVICE_ID, "ownerId": OWNER_ID, "name": "pickit"}
        self.web["/v1/logs"] = {"hasMore": True, "logs": logs}

    def test_render_logs_search(self):
        self.render_setup([
            {"id": "1", "timestamp": "2026-12-07T01:00:00Z", "message": "Gemini error: User location is not supported",
             "labels": [{"name": "level", "value": "error"}, {"name": "type", "value": "app"}]},
            {"id": "2", "timestamp": "2026-12-07T00:59:00Z", "message": "ok", "labels": []},
        ])
        r = mcp_server.search_render_logs("location", minutes=99999, limit=999)
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["minutes"], r["count"], r["has_more"]), (1440, 2, True))
        self.assertEqual(r["logs"][0], {"at": "2026-12-07T01:00:00Z", "level": "error", "type": "app",
                                        "message": "Gemini error: User location is not supported"})
        self.assertIsNone(r["logs"][1]["level"])
        url = [u for _, u, _ in self.reqs if "/v1/logs?" in u][-1]
        self.assertTrue(url.startswith("https://api.render.com/v1/logs?"))
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        self.assertEqual((q["ownerId"], q["resource"], q["text"], q["limit"], q["direction"]),
                         (OWNER_ID, SERVICE_ID, "location", "100", "backward"))
        mcp_server.search_render_logs("", minutes=0, limit=0)
        url = [u for _, u, _ in self.reqs if "/v1/logs?" in u][-1]
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        self.assertNotIn("text", q)
        self.assertEqual(q["limit"], "1")

    def test_render_logs_get_only_and_no_secrets(self):
        self.render_setup([{"timestamp": "t", "labels": [], "message":
            f"key={RENDER_KEY} svc {SERVICE_ID} Authorization: Bearer abc.def-123 sk-ant-oat01-XYZ123 "
            "AIzaSyA1234567890abcdefghijklmnopqrstuv me@example.com 010-1234-5678 "
            "https://x.example/cb?token=SECRETQ&a=1 " + "가" * 600}])
        r = mcp_server.search_render_logs("x")
        out = json.dumps(r, ensure_ascii=False)
        for bad in (RENDER_KEY, SERVICE_ID, OWNER_ID, "abc.def-123", "sk-ant-oat01", "AIzaSy", "me@example.com",
                    "1234-5678", "SECRETQ", "RENDER_API_KEY"):
            self.assertNotIn(bad, out)
        msg = r["logs"][0]["message"]
        self.assertIn("[이메일]", msg)
        self.assertIn("https://x.example/cb?***", msg)
        self.assertLessEqual(len(msg), 500)
        render = [(m, u, h) for m, u, h in self.reqs if "api.render.com" in u]
        self.assertEqual({m for m, _, _ in render}, {"GET"})
        self.assertEqual({urllib.parse.urlsplit(u).path for _, u, _ in render},
                         {f"/v1/services/{SERVICE_ID}", "/v1/logs"})
        self.assertTrue(all(h.get("Authorization") == f"Bearer {RENDER_KEY}" for _, _, h in render))
        self.assertFalse(any(RENDER_KEY in str(h) for _, u, h in self.reqs if "api.render.com" not in u))
        src = (ROOT / "mcp_server.py").read_text(encoding="utf-8")
        for word in ("/deploys", "/restart", "/suspend", "/resume", "/env-vars", "/scale", "/jobs"):
            self.assertNotIn(word, src)

    def test_render_logs_errors(self):
        self.render_setup([])
        self.web["/v1/logs"] = 401
        r = mcp_server.search_render_logs("x")
        self.assertEqual(r, {"ok": False, "error": "Render API 오류 HTTP 401 (API 키 확인)"})
        self.web[f"/v1/services/{SERVICE_ID}"] = 404
        self.assertIn("서비스 ID", mcp_server.search_render_logs("x")["error"])
        with mock.patch.dict(os.environ, {"RENDER_API_KEY": "", "RENDER_SERVICE_ID": ""}):
            n = len(self.reqs)
            r = mcp_server.search_render_logs("x")
            self.assertFalse(r["ok"])
            self.assertIn("RENDER_API_KEY, RENDER_SERVICE_ID", r["error"])
            self.assertEqual(len(self.reqs), n)   # 키가 없으면 부르지 않음

    # ---------- 호출 로그 ----------

    def mcp_call(self, name, args=None):
        """MCP 요청(tools/call)과 같은 경로로 부름."""
        return asyncio.run(mcp_server.mcp.call_tool(name, args or {}))

    def log_lines(self):
        return self.call_log.read_text(encoding="utf-8").splitlines() if self.call_log.exists() else []

    def test_call_log_one_line_per_mcp_call(self):
        self.db["report_runs"] = [{"id": i, "at": "2026-12-07T08:37:00+09:00", "source": "auto", "status": "ok"}
                                  for i in range(3)]
        self.db["reports"] = [{"date": "2026-12-06", "status": "draft", "report": {}}]
        self.mcp_call("list_report_runs", {"limit": 3})
        self.mcp_call("get_latest_report")
        lines = self.log_lines()
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d KST \| list_report_runs \| 결과 3건 \| MCP 경유$")
        self.assertRegex(lines[1], r"\| get_latest_report \| 결과 1건 \| MCP 경유$")

    def test_call_log_no_secrets_args_or_content(self):
        self.db["usage_logs"] = [{"created_at": "2026-12-07T10:00:00+09:00", "user_id": UID, "action": "search",
                                  "status": "ok", "query": "hong@example.com 에어팟"}]
        self.mcp_call("list_recent_logs", {"limit": 5})
        self.mcp_call("search_render_logs", {"keyword": "비밀검색어"})   # 가짜 Render 응답엔 ownerId가 없어 오류
        for t in ("usage_logs", "reports"):
            self.db[t] = 500
        self.mcp_call("list_recent_logs")
        self.mcp_call("get_latest_report")
        text = self.call_log.read_text(encoding="utf-8")
        self.assertEqual(len(text.splitlines()), 4)
        for leak in (SECRET, RENDER_KEY, SERVICE_ID, UID, "hong@example.com", "에어팟", "비밀검색어", "limit", "Supabase"):
            self.assertNotIn(leak, text)
        self.assertIn("| list_recent_logs | 결과 1건 |", text)
        self.assertEqual(text.count("결과 0건(오류)"), 3)

    def test_call_log_only_via_mcp(self):
        mcp_server.list_report_runs()   # 파이썬에서 직접 부르면 기록 안 함
        self.assertEqual(self.log_lines(), [])
        with self.assertRaises(Exception):
            self.mcp_call("no_such_tool_" + SECRET)
        self.assertEqual(self.log_lines()[-1].split(" | ")[1:], ["알 수 없는 도구", "결과 0건(오류)", "MCP 경유"])

    def test_call_log_write_failure_ignored(self):
        with mock.patch.object(mcp_server, "CALL_LOG", Path(self.call_log.parent / "x\0bad")):
            self.mcp_call("get_latest_report")   # 기록 실패해도 결과는 정상

    def test_mcp_result_unchanged(self):
        self.db["report_runs"] = [{"id": 1, "at": "a", "source": "manual", "status": "ok"}]
        direct = mcp_server.list_report_runs(3)
        out = self.mcp_call("list_report_runs", {"limit": 3})
        self.assertEqual(json.loads(out[0].text), direct)   # MCP로 받은 결과가 함수 결과와 같음

    # ---------- tools/mcp_client_test.py ----------

    def test_client_helpers(self):
        c = mcp_client_test
        self.assertEqual(c.count_lines(self.call_log), 0)
        self.call_log.parent.mkdir(parents=True)
        self.call_log.write_text("a\nb\n", encoding="utf-8")
        self.assertEqual(c.count_lines(self.call_log), 2)
        self.assertIn("저장된 보고서 없음", c.summarize_report({"ok": True, "report": None}))
        rep = {"ok": True, "report": {"date": "2026-12-06", "status": "draft", "source": "auto", "anomalies": ["x"],
                                      "cards": [{"label": "검색", "value": 5, "unit": "건"}]}}
        self.assertEqual(c.summarize_report(rep), "2026-12-06 · draft · auto · 이상 징후 1건\n    검색 5건")
        runs = {"ok": True, "count": 1, "runs": [{"at": "t", "source": "auto", "report_date": "d", "status": "성공"}]}
        self.assertEqual(c.summarize_runs(runs), "1건\n    t · auto · d · 성공")
        self.assertEqual(c.summarize_runs({"ok": False, "error": "e"}), "실패: e")

    def test_client_reads_structured_result(self):
        from mcp.types import CallToolResult, TextContent
        res = CallToolResult(content=[TextContent(type="text", text='{"ok": true, "count": 0}')],
                             structuredContent={"ok": True, "count": 2})
        self.assertEqual(mcp_client_test.result_dict(res), {"ok": True, "count": 2})
        res = CallToolResult(content=[TextContent(type="text", text='{"ok": true, "count": 0}')])
        self.assertEqual(mcp_client_test.result_dict(res), {"ok": True, "count": 0})
        res = CallToolResult(content=[TextContent(type="text", text="boom")], isError=True)
        self.assertFalse(mcp_client_test.result_dict(res)["ok"])

    def test_mcp_json_registered(self):
        cfg = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["pickit"]
        self.assertEqual((cfg["command"], cfg["args"]), (".venv/bin/python", ["mcp_server.py"]))
        self.assertNotIn("env", cfg)   # 키는 .mcp.json이 아니라 서버가 .env에서 직접 읽음


if __name__ == "__main__":
    unittest.main()

"""최근 검색이 Render 재시작 뒤에도 남는지: 검색 결과 캐시를 Supabase search_cache 표에 저장·읽기.

원인(재현): Render 무료 서버는 재시작·재배포 때 cache/ 파일이 지워지고 demo/(11/17·11/18)만 다시 채워짐
→ 파일만 쓰면 그 뒤 검색이 최근 검색에서 사라짐.
수정: /search·/history·/history/<file>·/cached가 DB를 먼저 쓰고, DB가 실패할 때만 파일로.
DB는 가짜(메모리), Supabase·검색 엔진도 가짜. 사용자 이메일·user_id는 표에 들어가지 않아야 함.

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
import cache_db  # noqa: E402
import members  # noqa: E402

server.ASYNC_LOG = False
GOOD = {"Authorization": "Bearer good-token"}
USER = {"id": "11111111-2222-3333-4444-555555555555", "email": "student@example.com"}
PRODUCTS = [{"brand": "A", "model": "M1", "price": 10000}]
MIGRATION = ROOT / "supabase" / "migrations" / "20261210_search_cache.sql"


class FakeDB:
    """search_cache 표 흉내 (cache_db.put/get/touch/recent와 같은 모양)."""

    def __init__(self):
        self.rows = {}

    def put(self, key, data):
        self.rows[key] = json.loads(json.dumps(cache_db.row_of(key, data)))   # DB처럼 JSON으로 한 번 거침

    def get(self, key):
        r = self.rows.get(key)
        return {**r["result"], "recent_at": r["recent_at"]} if r else None

    def touch(self, key, recent_at):
        if key in self.rows:
            self.rows[key]["recent_at"] = recent_at

    def insert_missing(self, rows):
        for r in rows:
            self.rows.setdefault(r["key"], json.loads(json.dumps(r)))   # 이미 있으면 건너뜀

    def recent(self, limit=30):
        rows = [r for r in self.rows.values() if r["product_count"] > 0 or r["condition"]]
        rows.sort(key=lambda r: server.parse_time(r["recent_at"]).timestamp(), reverse=True)
        return [{k: r[k] for k in ("key", "query", "condition", "searched_at", "recent_at", "product_count")}
                for r in rows[:limit]]


class Base(unittest.TestCase):
    db_on = True

    def setUp(self):
        self.cache = Path(tempfile.mkdtemp(prefix="pickit-cache-"))
        self.addCleanup(shutil.rmtree, self.cache, True)
        self.db = FakeDB()
        self.engine_calls = 0

        def fake_run_search(*a, **kw):
            self.engine_calls += 1
            return {"products": [dict(p) for p in PRODUCTS]}
        for p in (mock.patch.object(server, "CACHE_DIR", self.cache),
                  mock.patch.object(server, "SEARCH_CACHE_DB", self.db_on),
                  mock.patch.object(cache_db, "put", side_effect=self.db.put),
                  mock.patch.object(cache_db, "get", side_effect=self.db.get),
                  mock.patch.object(cache_db, "touch", side_effect=self.db.touch),
                  mock.patch.object(cache_db, "recent", side_effect=self.db.recent),
                  mock.patch.object(cache_db, "insert_missing", side_effect=self.db.insert_missing),
                  mock.patch.object(server, "run_search", side_effect=fake_run_search),
                  mock.patch.object(server, "verify_links", return_value=[]),
                  mock.patch.object(server, "retry_links", return_value=None),   # 실제 Gemini를 부르지 않게
                  mock.patch.object(server, "search_engine", return_value="gemini"),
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

    def search(self, q):
        res = self.client.get("/search", query_string={"q": q}, headers=GOOD)
        self.assertEqual(res.status_code, 200, res.get_json())
        return res.get_json()

    def restart(self):
        """Render 재시작·재배포: cache/ 폴더가 비워짐."""
        shutil.rmtree(self.cache)
        self.cache.mkdir()

    def history_queries(self):
        return [m["query"] for m in self.client.get("/history").get_json()]


class CauseFileOnlyTest(Base):
    """원인 재현: DB 없이 파일만 쓰면 재시작 뒤 최근 검색에서 사라짐."""
    db_on = False

    def test_files_only_lost_after_restart(self):
        self.search("27인치 모니터")
        self.assertIn("27인치 모니터", self.history_queries())
        self.restart()
        self.assertNotIn("27인치 모니터", self.history_queries())

    def test_db_off_by_default_outside_render(self):
        """내 PC·테스트에서는 실제 Supabase에 쓰지 않음 (Render에서만 기본으로 켬)."""
        if os.environ.get("RENDER", "").lower() != "true" and os.environ.get("SEARCH_CACHE_DB") != "1":
            mock.patch.stopall()
            self.assertFalse(server.SEARCH_CACHE_DB)


class SurvivesRestartTest(Base):
    def test_history_after_restart(self):
        self.search("27인치 모니터")
        self.restart()
        items = self.client.get("/history").get_json()
        self.assertEqual([m["query"] for m in items], ["27인치 모니터"])
        self.assertEqual(items[0]["count"], 1)
        self.assertTrue(items[0]["recent_at"].endswith("+09:00"))
        res = self.client.get(f"/history/{items[0]['file']}")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["query"], "27인치 모니터")

    def test_cached_link_after_restart(self):
        self.search("키보드")
        self.restart()
        res = self.client.get("/cached", query_string={"q": "키보드"})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json()["cached"])

    def test_search_again_uses_db_and_moves_to_front(self):
        self.search("키보드")
        self.search("마스크")
        self.restart()
        again = self.search("키보드")
        self.assertTrue(again["cached"])
        self.assertEqual(self.engine_calls, 2)   # 재시작 뒤에도 새로 검색하지 않음 (횟수 차감 없음)
        self.assertEqual(self.history_queries(), ["키보드", "마스크"])

    def test_file_kept_as_backup(self):
        self.search("커피포트")
        self.assertTrue(server.cache_path("커피포트").exists())


DEMO_COUNT = sum(1 for f in (ROOT / "demo").glob("*.json") if f.name != "index.json")


class DemoSeedTest(Base):
    """search_cache가 비어 있어도 demo/ 결과가 최근 검색에 나옴. 한 번만, 이미 있는 줄은 덮어쓰지 않음."""

    def test_empty_db_gets_demo(self):
        self.assertEqual(DEMO_COUNT, 7)
        self.assertEqual(server.seed_db_from_demo(), 7)
        items = self.client.get("/history").get_json()
        self.assertEqual(len(items), 7)
        self.assertTrue(all(m["searched_at"].endswith("+09:00") for m in items))
        self.assertEqual(self.client.get(f"/history/{items[0]['file']}").status_code, 200)

    def test_twice_is_same(self):
        server.seed_db_from_demo()
        before = json.dumps(self.db.rows, sort_keys=True)
        server.seed_db_from_demo()
        self.assertEqual(json.dumps(self.db.rows, sort_keys=True), before)

    def test_existing_row_not_overwritten(self):
        """demo와 같은 검색어를 다시 검색해서 생긴 최신 기록은 그대로."""
        key = server.cache_path("맥북").stem
        server.seed_db_from_demo()
        self.db.rows[key]["recent_at"] = "2026-12-08T10:00:00+09:00"
        server.seed_db_from_demo()
        self.assertEqual(self.db.rows[key]["recent_at"], "2026-12-08T10:00:00+09:00")
        self.assertEqual(self.history_queries()[0], "맥북")

    def test_new_search_comes_first(self):
        server.seed_db_from_demo()
        self.search("27인치 모니터")
        self.assertEqual(self.history_queries()[0], "27인치 모니터")

    def test_db_failure_is_quiet(self):
        with mock.patch.object(cache_db, "insert_missing", side_effect=members.MemberError("Supabase search_cache 404", 404)):
            self.assertEqual(server.seed_db_from_demo(), 0)

    def test_start_only_when_db_on(self):
        with mock.patch.object(server.threading, "Thread") as th:
            with mock.patch.object(server, "SEARCH_CACHE_DB", False):
                self.assertFalse(server.start_demo_seed())
            th.assert_not_called()
            self.assertTrue(server.start_demo_seed())
            th.assert_called_once()
            self.assertIs(th.call_args.kwargs["target"], server.seed_db_from_demo)


class NoUserInfoTest(Base):
    def test_row_has_no_user_fields(self):
        self.search("에어팟")
        (row,) = self.db.rows.values()
        self.assertEqual(set(row), {"key", "query", "condition", "result", "product_count", "searched_at", "recent_at"})
        text = json.dumps(row, ensure_ascii=False)
        self.assertNotIn(USER["email"], text)
        self.assertNotIn(USER["id"], text)
        self.assertNotIn("user_id", text)
        self.assertNotIn("email", text)


class DbFailureFallbackTest(Base):
    """DB가 실패하면(표 없음·연결 실패) 파일 캐시로 그대로 동작."""

    def setUp(self):
        super().setUp()
        boom = members.MemberError("Supabase search_cache 404", 404)
        for name in ("put", "get", "touch", "recent"):
            mock.patch.object(cache_db, name, side_effect=boom).start()

    def test_search_history_cached_from_files(self):
        self.search("무드등")
        self.assertEqual(self.history_queries(), ["무드등"])
        self.assertEqual(self.client.get("/cached", query_string={"q": "무드등"}).status_code, 200)
        self.assertTrue(self.search("무드등")["cached"])
        self.assertEqual(self.engine_calls, 1)


class RequestShapeTest(unittest.TestCase):
    """cache_db가 Supabase REST에 보내는 요청 모양."""

    def setUp(self):
        self.calls = []

        def fake_request(method, path, params=None, body=None, extra=None):
            self.calls.append((method, path, params, body, extra))
            return {}, json.dumps(self.reply).encode()
        self.reply = []
        mock.patch.object(members, "_request", side_effect=fake_request).start()
        self.addCleanup(mock.patch.stopall)

    def test_put_upserts(self):
        cache_db.put("a" * 32, {"query": "q", "condition": None, "products": PRODUCTS,
                                "searched_at": "2026-12-08T10:00:00+09:00"})
        method, path, params, body, extra = self.calls[0]
        self.assertEqual((method, path, params), ("POST", "search_cache", {"on_conflict": "key"}))
        self.assertIn("merge-duplicates", extra["Prefer"])
        self.assertEqual(body["recent_at"], "2026-12-08T10:00:00+09:00")
        self.assertEqual(body["product_count"], 1)

    def test_insert_missing_one_request_ignore_duplicates(self):
        rows = server.demo_rows()
        cache_db.insert_missing(rows)
        self.assertEqual(len(self.calls), 1)
        method, path, params, body, extra = self.calls[0]
        self.assertEqual((method, path, params), ("POST", "search_cache", {"on_conflict": "key"}))
        self.assertIn("ignore-duplicates", extra["Prefer"])
        self.assertEqual(len(body), 7)
        for r in body:
            self.assertEqual(set(r), {"key", "query", "condition", "result", "product_count", "searched_at", "recent_at"})
            self.assertEqual(r["recent_at"], r["searched_at"])

    def test_get_and_recent(self):
        self.reply = [{"result": {"query": "q", "products": []}, "recent_at": "2026-12-08T01:00:00+00:00"}]
        self.assertEqual(cache_db.get("b" * 32)["recent_at"], "2026-12-08T01:00:00+00:00")
        self.assertEqual(self.calls[0][2]["key"], "eq." + "b" * 32)
        self.reply = []
        self.assertIsNone(cache_db.get("c" * 32))
        cache_db.recent()
        params = self.calls[-1][2]
        self.assertEqual(params["order"], "recent_at.desc")
        self.assertEqual(params["limit"], "30")
        self.assertNotIn("result", params["select"])   # 목록에는 결과 JSON을 받지 않음


class MigrationTest(unittest.TestCase):
    def test_rls_and_no_user_columns(self):
        sql = MIGRATION.read_text(encoding="utf-8")
        code = "\n".join(line.split("--")[0] for line in sql.splitlines()).lower()   # 주석 빼고
        self.assertIn("create table if not exists public.search_cache", code)
        self.assertIn("enable row level security", code)
        self.assertIn("revoke all on public.search_cache from anon, authenticated", code)
        self.assertNotIn("create policy", code)   # 정책 없음 = 화면에서는 못 읽음, 서버(SERVICE 키)만
        self.assertNotIn("user_id", code)
        self.assertNotIn("email", code)


if __name__ == "__main__":
    unittest.main()

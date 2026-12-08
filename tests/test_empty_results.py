"""검색 결과 0개 처리 ("패딩 / 10만원 이하" 12/08: AI 검색 81.8초 → 링크 확인 0.0초, 상품 0개).

원인: 프롬프트의 "직접 열어 확인한 주소만"을 AI가 상품 전체에 적용해, 페이지를 못 열자 상품을 모두 뺌
      ("상품 페이지를 직접 열어 확인하지 못해서 가격과 평점을 검증한 상품이 없어요" = AI가 쓴 notes).
- 프롬프트: 페이지를 못 열어도 상품을 빼지 말고 검색 결과 가격으로 조건 판단
- 0개면 search_cache·파일 캐시에 저장하지 않고, 검색 횟수도 차감하지 않음 (usage_logs status "empty")
- 이미 저장된 0개 결과는 최근 검색·공유 링크에서 안 보임 (조건이 있어도) + 지우는 마이그레이션
- 사용자 문구: "조건에 맞는 상품을 못 찾았어요. 조건을 조금 넓혀 보세요"

실행: python -m unittest discover -s tests -v
"""

import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # noqa: E401,E702  tests/ (안전장치 찾기)
import _no_external  # noqa: E402,F401  실제 Gemini·Claude·Supabase 호출 차단: 다른 import보다 먼저

import json  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest import mock  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="pickit-test-"))

import app as server  # noqa: E402
import auth  # noqa: E402
import cache_db  # noqa: E402
import members  # noqa: E402

server.ASYNC_LOG = False
REAL_RECENT = cache_db.recent   # setUp에서 가짜로 바꾸기 전 진짜 함수
GOOD = {"Authorization": "Bearer good-token"}
USER = {"id": "11111111-2222-3333-4444-555555555555", "email": "user@example.com"}
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
EMPTY_COND = "조건에 맞는 상품을 못 찾았어요. 조건을 조금 넓혀 보세요"
PADDING = {"products": [], "value_pick": None, "quality_pick": None,
           "notes": "상품 페이지를 직접 열어 확인하지 못해서 가격과 평점을 검증한 상품이 없어요."}
THREE = {"products": [{"brand": f"B{i}", "model": f"P{i}", "price": 89000 + i, "url": f"https://prod.danawa.com/info/?pcode={i}",
                       "fit": "높음", "fit_reason": "10만원 이하예요"} for i in range(3)],
         "value_pick": None, "quality_pick": None, "notes": None}


class Base(unittest.TestCase):
    def setUp(self):
        self.cache = Path(tempfile.mkdtemp(prefix="pickit-cache-"))
        self.addCleanup(shutil.rmtree, self.cache, True)
        self.logs = []
        self.engine_out = PADDING
        for p in (mock.patch.object(server, "CACHE_DIR", self.cache),
                  mock.patch.object(server, "SEARCH_CACHE_DB", True),
                  mock.patch.object(cache_db, "get", return_value=None),
                  mock.patch.object(cache_db, "touch"),
                  mock.patch.object(cache_db, "recent", return_value=[]),
                  mock.patch.object(server, "run_search", side_effect=lambda *a, **kw: json.loads(json.dumps(self.engine_out))),
                  mock.patch.object(server, "verify_links", return_value=[]),
                  mock.patch.object(server, "retry_links", return_value=None),
                  mock.patch.object(server, "search_engine", return_value="claude"),
                  mock.patch.object(auth, "fetch_user", side_effect=lambda t: USER if t == "good-token" else
                                    (_ for _ in ()).throw(auth.AuthError("로그인이 만료됐어요."))),
                  mock.patch.object(members, "get_role", side_effect=lambda uid, fresh=False: "user"),
                  mock.patch.object(members, "count_today", return_value=2),   # 오늘 2번 씀 → 이번 것 빼면 남은 2회
                  mock.patch.object(members, "log_usage", side_effect=lambda *a, **kw: self.logs.append(a[3])),
                  mock.patch.object(server, "is_local_request", return_value=False),
                  mock.patch.dict(server.LIMITS, {"search": 5}),
                  mock.patch.object(server.stats, "record_request")):
            p.start()
        self.put = mock.patch.object(cache_db, "put").start()
        self.addCleanup(mock.patch.stopall)
        self.client = server.app.test_client()

    def get_search(self, q="패딩", c="10만원 이하"):
        return self.client.get("/search", query_string={"q": q, "c": c}, headers=GOOD)

    def stream_result(self, q="패딩", c="10만원 이하"):
        body = self.client.get("/search/stream", query_string={"q": q, "c": c}, headers=GOOD).get_data(as_text=True)
        block = body.split("event: result\ndata: ", 1)
        self.assertEqual(len(block), 2, body)
        return json.loads(block[1].split("\n", 1)[0])


class EmptyNotSavedTest(Base):
    def test_search_empty(self):
        res = self.get_search()
        self.assertEqual(res.status_code, 200)
        d = res.get_json()
        self.assertEqual(d["products"], [])
        self.assertEqual(d["notes"], EMPTY_COND)                  # AI의 개발자식 문구 대신 사용자 문구
        self.assertTrue(d["empty"])
        self.assertEqual(d["remaining"], 3)                       # 이번 검색은 차감 안 함 (5 - 2)
        self.assertEqual(self.logs, ["empty"])                    # count_today는 status=ok만 셈
        self.assertFalse(server.cache_path("패딩", "10만원 이하").exists())
        self.put.assert_not_called()

    def test_stream_empty(self):
        d = self.stream_result()
        self.assertEqual((d["products"], d["notes"], d["remaining"]), ([], EMPTY_COND, 3))
        self.assertEqual(self.logs, ["empty"])
        self.assertFalse(server.cache_path("패딩", "10만원 이하").exists())
        self.put.assert_not_called()

    def test_no_condition_note(self):
        d = self.get_search(q="패딩", c="").get_json()
        self.assertEqual(d["notes"], server.EMPTY_NOTE)
        self.assertIn("검색어", server.EMPTY_NOTE)

    def test_found_products_saved_and_counted(self):
        """페이지 검증이 막혀도(링크 확인 불가) 상품은 그대로 보여 주고 저장·차감."""
        self.engine_out = THREE

        def blocked(products, on_progress=None):
            for p in products:
                p.update(url_verified=False, url_status="unverifiable")
            return []
        with mock.patch.object(server, "verify_links", side_effect=blocked):
            d = self.get_search().get_json()
        self.assertEqual(len(d["products"]), 3)
        self.assertEqual(d["remaining"], 2)
        self.assertEqual(self.logs, ["ok"])
        self.assertTrue(server.cache_path("패딩", "10만원 이하").exists())
        self.put.assert_called_once()


class OldEmptyHiddenTest(Base):
    def save_file(self, q, c, products):
        data = {"query": q, "condition": c or None, "products": products, "searched_at": "2026-12-08T10:30:42+09:00",
                "notes": PADDING["notes"]}
        path = server.cache_path(q, c)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def test_file_history_hides_empty_with_condition(self):
        self.save_file("패딩", "10만원 이하", [])
        self.save_file("키보드", "", THREE["products"])
        with mock.patch.object(server, "SEARCH_CACHE_DB", False):
            self.assertEqual([m["query"] for m in self.client.get("/history").get_json()], ["키보드"])

    def test_db_history_asks_only_nonempty(self):
        calls = []
        with mock.patch.object(members, "_request", side_effect=lambda *a, **kw: calls.append(a) or ({}, b"[]")):
            REAL_RECENT()
        params = calls[-1][2]
        self.assertEqual(params.get("product_count"), "gt.0")   # 조건이 있어도 0개는 목록에 안 나옴
        self.assertNotIn("or", params)

    def test_old_empty_cache_is_not_a_hit(self):
        """저장된 0개 결과: 공유 링크는 404, 다시 검색하면 새로 검색 (0개를 그대로 돌려주지 않음)."""
        self.save_file("패딩", "10만원 이하", [])
        with mock.patch.object(server, "SEARCH_CACHE_DB", False):
            self.assertEqual(self.client.get("/cached", query_string={"q": "패딩", "c": "10만원 이하"}).status_code, 404)
            self.engine_out = THREE
            d = self.get_search().get_json()
        self.assertFalse(d["cached"])
        self.assertEqual(len(d["products"]), 3)

    def test_db_empty_row_is_not_a_hit(self):
        with mock.patch.object(cache_db, "get", return_value={"query": "패딩", "condition": "10만원 이하", "products": []}):
            self.assertIsNone(server.read_cache(server.cache_path("패딩", "10만원 이하")))

    def test_migration_deletes_empty_rows(self):
        sql = (ROOT / "supabase" / "migrations" / "20261211_search_cache_drop_empty.sql").read_text(encoding="utf-8").lower()
        self.assertIn("delete from public.search_cache where product_count = 0", sql)


class PromptTest(unittest.TestCase):
    def test_keep_products_when_pages_blocked(self):
        self.assertIn("상품 페이지를 열지 못해도 상품을 빼지 마", server.PROMPT)
        self.assertIn("검색 결과에 보이는 가격으로 판단", server.CONDITION_PROMPT)


class PageTest(unittest.TestCase):
    def test_user_message(self):
        self.assertIn(EMPTY_COND, HTML)
        self.assertNotIn('"검색 결과가 없어요."', HTML)

    def test_empty_not_shown_as_failure(self):
        self.assertIn("class EmptyResult extends Error", HTML)
        self.assertRegex(HTML, r"err instanceof EmptyResult[^\n]*showError\(err\.message")


if __name__ == "__main__":
    unittest.main()

"""내 PC(로컬) 서버 검색도 Supabase search_cache에 저장 (SEARCH_CACHE_DB=1일 때만) + 더 나은 결과만 덮어쓰기.

- 켜는 조건: Render이거나 SEARCH_CACHE_DB=1. 기본(내 PC)은 꺼짐
- 테스트는 .env에 SEARCH_CACHE_DB=1이 있어도 꺼짐 (_no_external이 먼저 빈 값으로) → 실제 DB에 절대 안 씀
- 같은 검색어(key)가 이미 DB에 있으면 별점·링크가 같거나 더 많을 때만 덮어씀 (적으면 DB 결과 유지)

실행: python -m unittest discover -s tests -v
"""

import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # noqa: E401,E702  tests/ (안전장치 찾기)
import _no_external  # noqa: E402,F401  실제 Gemini·Claude·Supabase 호출 차단: 다른 import보다 먼저

import os  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest import mock  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="pickit-test-"))

import app as server  # noqa: E402
import cache_db  # noqa: E402
import members  # noqa: E402

server.ASYNC_LOG = False


def result(rated: int, linked: int, total: int = 3) -> dict:
    products = []
    for i in range(total):
        products.append({"brand": "A", "model": f"M{i}", "rating": 4.5 if i < rated else None,
                         "url": f"https://www.11st.co.kr/products/{i}" if i < linked else None})
    return {"query": "무선 마우스", "condition": None, "products": products, "searched_at": "2026-12-08 12:00"}


class SwitchTest(unittest.TestCase):
    def test_tests_never_use_db(self):
        self.assertEqual(os.environ.get("SEARCH_CACHE_DB"), "")   # .env 값이 들어오지 못함
        self.assertFalse(server.SEARCH_CACHE_DB)

    def test_switch(self):
        self.assertTrue(server.cache_db_enabled({"SEARCH_CACHE_DB": "1"}))            # 내 PC + 1
        self.assertFalse(server.cache_db_enabled({}))                                # 내 PC 기본
        self.assertFalse(server.cache_db_enabled({"SEARCH_CACHE_DB": "0"}))
        self.assertTrue(server.cache_db_enabled({"RENDER": "true"}))                 # Render는 그대로 켬


class OverwriteTest(unittest.TestCase):
    def setUp(self):
        self.stored = {}
        self.path = Path(tempfile.mkdtemp(prefix="pickit-cache-")) / "abc123.json"
        for p in (mock.patch.object(server, "SEARCH_CACHE_DB", True),
                  mock.patch.object(cache_db, "get", side_effect=lambda k: self.stored.get(k)),
                  mock.patch.object(cache_db, "put", side_effect=lambda k, d: self.stored.__setitem__(k, d))):
            p.start()
        self.addCleanup(mock.patch.stopall)

    def test_quality(self):
        self.assertEqual(server.cache_quality(result(2, 3)), (5, 2, 3))
        self.assertEqual(server.cache_quality(None), (0, 0, 0))

    def test_new_key_saved(self):
        server.save_cache(self.path, result(0, 0))
        self.assertIn("abc123", self.stored)

    def test_better_or_same_overwrites(self):
        self.stored["abc123"] = result(1, 1)
        server.save_cache(self.path, better := result(3, 2))
        self.assertIs(self.stored["abc123"], better)
        server.save_cache(self.path, same := result(2, 3))     # 합이 같으면 새 결과 (더 최신)
        self.assertIs(self.stored["abc123"], same)

    def test_worse_keeps_db(self):
        self.stored["abc123"] = old = result(3, 3)
        with self.assertLogs(server.app.logger, "INFO") as logs:
            server.save_cache(self.path, result(0, 1))
        self.assertIs(self.stored["abc123"], old)
        self.assertIn("kept better", "\n".join(logs.output))
        self.assertTrue(self.path.exists())                      # 파일 예비는 그대로 저장

    def test_db_read_failure_still_saves(self):
        with mock.patch.object(cache_db, "get", side_effect=members.MemberError("Supabase 500", 500)), \
                self.assertLogs(server.app.logger, "WARNING"):
            server.save_cache(self.path, result(0, 0))
        self.assertIn("abc123", self.stored)


if __name__ == "__main__":
    unittest.main()

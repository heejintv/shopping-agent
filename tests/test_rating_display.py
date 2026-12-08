"""Render에서 쇼핑몰이 서버 접속을 막을 때(다나와 403 등)의 화면 규칙.

원인(12/08 확인): Render IP로 다나와가 매번 403 → 링크는 '확인 불가', 페이지 별점도 못 읽음.
AI가 평점을 비워 두고 단점에 "평점과 리뷰 수를 확인하지 못했어요"를 써 넣음.
- 링크가 있으면 확인 여부와 상관없이 "상품 보기 ↗" 하나로 (미확인 표시 없음), 비교표 위에 회색 안내 한 줄
- "평점 확인 못함" 류 문구는 단점이 아님 → 새 결과·캐시 결과 모두 단점 목록에서 뺌 (서버 polish + 화면 list)
- 평점이 없으면 별점 칸에 회색 "평점 정보 없음"
- 페이지에서 못 읽으면 AI(웹 검색)가 찾은 평점·리뷰 수를 그대로 씀 (프롬프트: 본 값만, 없으면 null)
- Render에서 차단으로 알려진 사이트(기본: 다나와)는 접속을 기다리지 않고 바로 건너뜀

실행: python -m unittest discover -s tests -v
"""

import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # noqa: E401,E702  tests/ (안전장치 찾기)
import _no_external  # noqa: E402,F401  실제 Gemini·Claude·Supabase 호출 차단: 다른 import보다 먼저

import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest import mock  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="pickit-test-"))

import app as server  # noqa: E402
import links  # noqa: E402
import polish  # noqa: E402

server.ASYNC_LOG = False
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
NODE = shutil.which("node")

UNKNOWN = ["평점과 리뷰 수를 확인하지 못했어요", "별점 정보가 없어요", "리뷰 수 미확인", "평점 확인 불가",
           "상품평 정보를 찾지 못했어요", "평점을 알 수 없어요", "별점·리뷰 확인 안 됨"]
REAL_CONS = ["리뷰 12건으로 표본이 적어요", "별점 4.5로 비교 대상 중 가장 낮아요", "리뷰 81건으로 적은 편이에요",
             "소음이 커요", "무게가 무거워요", "평점은 높지만 가격이 비싸요"]
DANAWA = "https://prod.danawa.com/info/?pcode=123"


class PolishConsTest(unittest.TestCase):
    def test_drops_rating_unknown_keeps_real(self):
        data = {"products": [{"cons": UNKNOWN + REAL_CONS}]}
        polish.polish_result(data)
        self.assertEqual(data["products"][0]["cons"], [polish.polite(c) for c in REAL_CONS])

    def test_cached_result_filtered_when_shown(self):
        """캐시에 저장된 기존 결과도 보여줄 때 같은 규칙 (/history/<file>·/cached)."""
        cache = Path(tempfile.mkdtemp(prefix="pickit-cache-"))
        self.addCleanup(shutil.rmtree, cache, True)
        with mock.patch.object(server, "CACHE_DIR", cache), mock.patch.object(server, "SEARCH_CACHE_DB", False):
            path = server.cache_path("소고기")
            path.write_text(json.dumps({"query": "소고기", "searched_at": "2026-12-08T10:24:53+09:00", "products": [
                {"brand": "A", "model": "M", "cons": ["평점과 리뷰 수를 확인하지 못했어요", "소음이 커요"]}]},
                ensure_ascii=False), encoding="utf-8")
            client = server.app.test_client()
            for res in (client.get(f"/history/{path.name}"), client.get("/cached", query_string={"q": "소고기"})):
                self.assertEqual(res.status_code, 200)
                self.assertEqual(res.get_json()["products"][0]["cons"], ["소음이 커요"])


class PromptTest(unittest.TestCase):
    def test_rating_from_search_not_invented(self):
        p = server.PROMPT
        self.assertIn("review_count", p)
        self.assertRegex(p, r"rating[^\n]*(검색 결과|페이지)[^\n]*")
        self.assertIn("못 찾은 사실은 cons에 쓰지 마", p)


class BlockedSiteSkipTest(unittest.TestCase):
    def setUp(self):
        links._blocked_until.clear()
        links._recent.clear()
        self.fetch = mock.patch.object(links, "fetch_page_info",
                                       side_effect=AssertionError("차단 사이트에 접속하면 안 돼요")).start()
        self.addCleanup(mock.patch.stopall)

    def test_render_skips_danawa_without_waiting(self):
        with mock.patch.dict(os.environ, {"RENDER": "true"}):
            os.environ.pop("LINK_SKIP_SITES", None)
            p = {"brand": "A", "model": "M1", "url": DANAWA, "rating": 4.6, "review_count": 120}
            links.verify_links([p])
        self.fetch.assert_not_called()
        self.assertEqual(p["url"], DANAWA)                    # 링크는 남김 → 화면 "상품 보기 ↗"
        self.assertEqual(p["url_status"], "unverifiable")
        self.assertEqual((p["rating"], p["review_count"], p["rating_source"]), (4.6, 120, "ai"))   # AI 값 유지

    def test_env_can_change_list(self):
        with mock.patch.dict(os.environ, {"RENDER": "true", "LINK_SKIP_SITES": ""}):
            self.assertEqual(links.skip_sites(), set())
        with mock.patch.dict(os.environ, {"RENDER": "true", "LINK_SKIP_SITES": "danawa, gmarket"}):
            self.assertEqual(links.skip_sites(), {"danawa", "gmarket"})

    def test_local_pc_checks_normally(self):
        """내 PC(차단 대응 꺼짐)에서는 건너뛰지 않고 실제로 확인 (여기서는 가짜 응답)."""
        self.fetch.side_effect = None
        self.fetch.return_value = ("<title>A M1</title>", "ok")
        with mock.patch.dict(os.environ, {"RENDER": "", "LINK_BLOCK_MODE": ""}):
            p = {"brand": "A", "model": "M1", "url": DANAWA}
            links.verify_links([p])
        self.fetch.assert_called_once()
        self.assertTrue(p["url_verified"])


class PageTest(unittest.TestCase):
    def test_no_unverified_label(self):
        self.assertNotIn("(미확인)", HTML)
        self.assertNotIn("uv-link", HTML)

    def test_same_link_label_card_and_table(self):
        self.assertGreaterEqual(HTML.count("상품 보기 ↗"), 1)
        self.assertNotIn("상품 보기 →", HTML)
        self.assertRegex(HTML, r"const shopLink = ")
        render_table = HTML[HTML.index("function renderTable()"):]
        self.assertIn("shopLink(", render_table[:render_table.index("restoreAiBadge")])

    def test_check_note_above_table(self):
        i_note = HTML.index("가격·평점은 판매처에서 최종 확인해 주세요")
        self.assertLess(i_note, HTML.index('<table id="table">'))
        self.assertRegex(HTML[i_note - 200:i_note], r'class="na[ "]')

    def test_rating_missing_text(self):
        self.assertIn("평점 정보 없음", HTML)
        self.assertNotIn("이번 검색에서는 별점 정보를 확인하지 못했어요", HTML)

    def test_js_and_python_rules_match(self):
        js = re.search(r"const RATING_UNKNOWN = /(.+)/;", HTML)
        self.assertIsNotNone(js)
        self.assertEqual(js.group(1), polish.RATING_UNKNOWN.pattern)

    @unittest.skipUnless(NODE, "node가 없어요")
    def test_js_filter_same_samples(self):
        """화면의 단점 목록(list)도 같은 문구를 뺌: 데모 모드·찜 목록처럼 서버를 거치지 않는 결과용."""
        js = re.search(r"const RATING_UNKNOWN = /.+/;", HTML).group(0)
        code = js + "\nconst s = JSON.parse(process.argv[1]);\nconsole.log(JSON.stringify(s.filter(t => !RATING_UNKNOWN.test(t))));"
        out = subprocess.run([NODE, "-e", code, json.dumps(UNKNOWN + REAL_CONS)], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), REAL_CONS)
        self.assertRegex(HTML, r'cls === "cons"[^\n]*RATING_UNKNOWN')


if __name__ == "__main__":
    unittest.main()

"""화면 규칙 3가지 + 옛 index.html 캐시 방지.

1) 검색어가 바뀌면 지난 검색의 "원하는 조건"은 비움 (새로 쓴 조건·같은 검색어는 유지, 최근 검색 칩은 그 검색의 조건)
2) 별점이 하나도 없으면 별점 칸·별점 안내를 숨김. 하단 메모는 내부 사정(별점·링크 확인 못함) 없이 가격 안내 한 줄
3) 링크가 없으면 "링크 다시 찾는 중" 재검색 없이 바로 "쇼핑몰에서 찾기"
4) GitHub Pages가 index.html을 10분 캐시 → version.json(캐시 없이)과 페이지의 빌드 번호를 비교해 다르면 한 번 새로고침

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
sys.path.insert(0, str(ROOT / "tools"))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="pickit-test-"))

import app as server  # noqa: E402
import asset_version  # noqa: E402

server.ASYNC_LOG = False
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
NODE = shutil.which("node")


def js_const(name: str) -> str:
    m = re.search(r"^const " + name + r" = [^\n]+;\n", HTML, re.M)
    assert m, name
    return m.group(0)


def js_function(name: str) -> str:
    m = re.search(r"^function " + name + r"\(.*?^}\n", HTML, re.S | re.M)
    assert m, name
    return m.group(0)


def body_of(name: str) -> str:
    start = HTML.index(f"function {name}(")
    return HTML[start:HTML.index("\n}\n", start)]


@unittest.skipUnless(NODE, "node가 없어요")
class ConditionResetTest(unittest.TestCase):
    """index.html의 실제 condForQuery를 node로 실행."""

    CASES = [
        # (검색어, 조건 칸, 마지막 결과 {q, c}, 기대 조건 칸)
        ("가습기", "10만원 이하", {"q": "패딩", "c": "10만원 이하"}, ""),               # 검색어 바뀜 → 지난 조건 비움
        ("패딩", "10만원 이하", {"q": "패딩", "c": "10만원 이하"}, "10만원 이하"),      # 같은 검색어 → 유지
        (" 패딩  ", "10만원  이하", {"q": "패딩", "c": "10만원 이하"}, "10만원  이하"),  # 공백·대소문자만 다르면 같은 검색어
        ("가습기", "저소음", {"q": "패딩", "c": "10만원 이하"}, "저소음"),               # 새로 쓴 조건은 유지
        ("가습기", "저소음", None, "저소음"),                                            # 아직 결과 없음
        ("가습기", "", {"q": "패딩", "c": "10만원 이하"}, ""),
    ]

    def test_cases(self):
        code = "\n".join([js_const("cleanCond"), js_const("normQ"), js_function("condForQuery"),
                          "const cases = JSON.parse(process.argv[1]);",
                          "console.log(JSON.stringify(cases.map(([q, c, last]) => condForQuery(q, c, last))));"])
        out = subprocess.run([NODE, "-e", code, json.dumps([c[:3] for c in self.CASES])], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [c[3] for c in self.CASES])


class ConditionWiringTest(unittest.TestCase):
    def test_submit_clears_before_reading(self):
        body = body_of("submitSearch")
        i = body.index("condForQuery(")
        self.assertLess(i, body.index('const c = cleanCond($("c").value)'))

    def test_typing_new_query_clears_too(self):
        self.assertRegex(HTML, r'\$\("q"\)\.addEventListener\("input"[^\n]*condForQuery')

    def test_render_remembers_last(self):
        self.assertIn("lastCond = {", body_of("render"))

    def test_chip_uses_its_condition(self):
        self.assertIn('$("c").value = item.condition || ""', body_of("openSaved"))


class RatingAndMemoTest(unittest.TestCase):
    def test_hide_rating_column_and_note(self):
        body = body_of("render")
        self.assertIn('$("table").classList.toggle("no-rating", !anyRating)', body)
        self.assertIn('$("tableNote").hidden = !anyRating', body)
        self.assertRegex(HTML, r"table\.no-rating \.rating-col \{ display: none")
        self.assertIn('id="tableNote"', HTML)

    def test_memo_one_line_without_internal_notes(self):
        body = body_of("render")
        memo = body[body.index('$("meta").textContent'):]
        memo = memo[:memo.index(";")]
        self.assertIn("가격은 수시로 바뀌니 구매 전 확인하세요", memo)
        self.assertNotIn("notes", memo)          # AI 메모(별점·링크 확인 못함 등)는 하단에 안 씀
        self.assertNotIn("noLinkNote", memo)


class NoLinkRetryTest(unittest.TestCase):
    def test_engine_called_once_and_no_retry_step(self):
        steps, calls = [], []

        def engine(prompt, *a, **kw):
            calls.append(prompt)
            return {"products": [{"brand": "B", "model": f"M{i}", "url": None} for i in range(5)],
                    "value_pick": None, "quality_pick": None, "notes": None}
        d = Path(tempfile.mkdtemp(prefix="pickit-link-"))
        self.addCleanup(shutil.rmtree, d, True)
        with mock.patch.object(server, "call_engine", side_effect=engine), \
             mock.patch.object(server, "verify_links", return_value=[]), \
             mock.patch.object(server.stats, "bump"):
            data = server.perform_search("마우스", "", d / "x.json", "gemini",
                                         step=lambda key, label, *a: steps.append(label))
        self.assertEqual(len(calls), 1)
        self.assertNotIn("링크 다시 찾는 중", steps)
        self.assertEqual(data["link_retry"], 0)
        self.assertEqual(len(data["products"]), 5)      # 링크 없는 상품도 그대로 → 화면 "쇼핑몰에서 찾기"


class PageCacheTest(unittest.TestCase):
    def test_build_marker_and_version_json_match(self):
        m = re.search(r'<meta name="pickit-build" content="([0-9a-f]+)">', HTML)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), asset_version.page_build(HTML))
        self.assertEqual(json.loads((ROOT / "version.json").read_text(encoding="utf-8"))["build"], m.group(1),
                         "index.html이 바뀌었어요. python tools/asset_version.py 를 실행하세요")
        self.assertEqual(asset_version.main(["--check"]), 0)

    def test_build_changes_with_content(self):
        self.assertNotEqual(asset_version.page_build(HTML), asset_version.page_build(HTML + "<!-- x -->"))
        self.assertEqual(asset_version.page_build(HTML), asset_version.page_build(asset_version.apply(HTML)))

    def test_reload_script(self):
        head = HTML[:HTML.index("</head>")]
        self.assertIn('fetch("version.json", { cache: "no-store" })', head)
        self.assertIn('cache: "reload"', head)
        self.assertIn("sessionStorage", head)             # 한 번만 (무한 새로고침 방지)


if __name__ == "__main__":
    unittest.main()

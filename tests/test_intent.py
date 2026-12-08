"""챗봇 입력 키워드 판단(intent.js의 isActionCommand) 테스트. node로 실제 JS 함수를 불러서 확인한다.
행동 명령이면 ⚡(/chat/action), 질문이면 상담(/chat). node가 없으면 건너뜀.

실행: python -m unittest discover -s tests -v
"""

import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # noqa: E401,E702  tests/ (안전장치 찾기)
import _no_external  # noqa: E402,F401  실제 Gemini·Claude·Supabase 호출 차단: 다른 import보다 먼저

import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

ACTIONS = [
    "저소음 키보드 찜해줘", "에어팟 검색해서 제일 싼 거 찜해줘", "이거 저장해 줘", "장바구니에 담아줘",
    "로지텍 K295 빼줘", "찜에서 삭제", "그거 지워", "무선 마우스 검색해줘", "블루투스 이어폰 찾아줘",
    "찜 목록 보여줘", "목록 열어줘", "첫 번째 거 찜",
    "버즈 비교해줘", "버즈 프로 vs 버즈 FE", "버즈vs에어팟", "둘 중 뭐가 나아?", "찜한 것 중 뭐가 나아",   # 비교는 물음표가 있어도 ⚡
    "핑크 필통 알림 걸어줘", "필통 알림 꺼줘", "에어팟 알림 등록해줘", "관심 키워드 보여줘",   # 핫딜 알림
]
QUESTIONS = [
    "이 키보드 어때?", "찜할 만해?", "찜할 만해", "이거 저장할까", "이 키보드 어때",
    "가성비 하나만 골라줘", "자취생한테 뭐가 좋아?", "삼성 빼고 추천해줘", "선물용으로 추천해줘", "", "   ", "canvas 가방 어때?",
    "검색해 볼까?", "어느 게 더 조용해", "알림 걸 수 있어?",
]


@unittest.skipUnless(NODE, "node가 없어요")
class IntentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        script = ("const {isActionCommand} = require(process.argv[1]);"
                  "const xs = JSON.parse(process.argv[2]);"
                  "console.log(JSON.stringify(xs.map(isActionCommand)));")
        texts = ACTIONS + QUESTIONS
        out = subprocess.run([NODE, "-e", script, str(ROOT / "intent.js"), json.dumps(texts)],
                             capture_output=True, text=True, timeout=30, check=True).stdout
        cls.result = dict(zip(texts, json.loads(out)))

    def test_actions_go_to_action(self):
        for t in ACTIONS:
            self.assertTrue(self.result[t], f"행동 명령인데 상담으로 감: {t!r}")

    def test_questions_go_to_chat(self):
        for t in QUESTIONS:
            self.assertFalse(self.result[t], f"질문인데 ⚡로 감: {t!r}")


JOSA = [   # (단어, 조사 쌍, 기대값)
    ("로지텍 K295", "을/를", "로지텍 K295를"), ("로지텍 M196", "을/를", "로지텍 M196을"),
    ("에어팟 프로 2", "을/를", "에어팟 프로 2를"), ("키보드", "을/를", "키보드를"), ("애플 에어팟", "을/를", "애플 에어팟을"),
    ("“로지텍 Pebble”", "을/를", "“로지텍 Pebble”를"), ("“저소음 키보드”", "은/는", "“저소음 키보드”는"),
    ("마우스", "은/는", "마우스는"), ("이어폰", "은/는", "이어폰은"), ("갤럭시 버즈", "이/가", "갤럭시 버즈가"),
    ("Galaxy M", "을/를", "Galaxy M을"), ("Pixel", "을/를", "Pixel을"), ("서울", "으로/로", "서울로"), ("집", "으로/로", "집으로"),
    ("소니 WH-1000", "을/를", "소니 WH-1000을"), ("K7", "을/를", "K7을"),
]


@unittest.skipUnless(NODE, "node가 없어요")
class JosaTest(unittest.TestCase):
    def test_josa(self):
        script = ("const {josa} = require(process.argv[1]);"
                  "console.log(JSON.stringify(JSON.parse(process.argv[2]).map(([w, p]) => josa(w, p))));")
        out = subprocess.run([NODE, "-e", script, str(ROOT / "intent.js"), json.dumps([[w, p] for w, p, _ in JOSA])],
                             capture_output=True, text=True, timeout=30, check=True).stdout
        for (w, p, want), got in zip(JOSA, json.loads(out)):
            self.assertEqual(got, want, (w, p))

    def test_no_placeholder_josa_in_page(self):
        """화면 문구에 "을(를)"·"은(는)" 같은 자리표시 조사를 쓰지 않음."""
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        for bad in ("을(를)", "은(는)", "이(가)", "와(과)"):
            self.assertNotIn(bad, html)


OPTS = ["1. 로지텍 M196", "2. 로지텍 Pebble", "3. 앱코 A660"]
MATCH = [   # (입력, 선택지, 기대: 고른 선택지 또는 None = 새 명령으로)
    ("2", OPTS, OPTS[1]), ("2번", OPTS, OPTS[1]), ("두 번째", OPTS, OPTS[1]), ("둘째", OPTS, OPTS[1]),
    ("2번으로 할게", OPTS, OPTS[1]), ("Pebble", OPTS, OPTS[1]), ("로지텍 pebble", OPTS, OPTS[1]),
    ("1. 로지텍 M196", OPTS, OPTS[0]), ("M196", OPTS, OPTS[0]), ("앱코", OPTS, OPTS[2]),
    ("로지텍", OPTS, None),                     # 두 개에 걸리면 애매 → 답 아님
    ("9", OPTS, None), ("에어팟 검색해줘", OPTS, None), ("무선 키보드 찜해줘", OPTS, None), ("", OPTS, None),
    ("네", ["네", "아니요"], "네"), ("응", ["네", "아니요"], None), ("2", [], None),
]


@unittest.skipUnless(NODE, "node가 없어요")
class MatchOptionTest(unittest.TestCase):
    def test_match_option(self):
        script = ("const {matchOption} = require(process.argv[1]);"
                  "console.log(JSON.stringify(JSON.parse(process.argv[2]).map(([t, o]) => matchOption(t, o))));")
        out = subprocess.run([NODE, "-e", script, str(ROOT / "intent.js"), json.dumps([[t, o] for t, o, _ in MATCH])],
                             capture_output=True, text=True, timeout=30, check=True).stdout
        for (t, o, want), got in zip(MATCH, json.loads(out)):
            self.assertEqual(got, want, (t, o))


OPTS3 = ["1. 테팔 무선 청소기", "2. 리빙센스 청소기", "3. 필립스 청소기"]
NAMES = ["삼성 갤럭시 버즈 FE", "삼성 갤럭시 버즈2", "애플 에어팟 4"]
MULTI = [   # (입력, 선택지, 기대)
    ("1, 3", OPTS3, [OPTS3[0], OPTS3[2]]), ("1번이랑 3번", OPTS3, [OPTS3[0], OPTS3[2]]),
    ("테팔이랑 리빙센스", OPTS3, [OPTS3[0], OPTS3[1]]), ("1 3", OPTS3, [OPTS3[0], OPTS3[2]]),
    ("2번하고 3번", OPTS3, [OPTS3[1], OPTS3[2]]), ("테팔, 필립스", OPTS3, [OPTS3[0], OPTS3[2]]),
    ("테팔", OPTS3, [OPTS3[0]]), ("1,1", OPTS3, [OPTS3[0]]), ("에어팟 검색해줘", OPTS3, []), ("", OPTS3, []),
    ("1, 2", NAMES, NAMES[:2]), ("버즈 FE와 버즈2", NAMES, NAMES[:2]),
]


@unittest.skipUnless(NODE, "node가 없어요")
class MatchOptionsTest(unittest.TestCase):
    def test_match_options(self):
        script = ("const {matchOptions} = require(process.argv[1]);"
                  "console.log(JSON.stringify(JSON.parse(process.argv[2]).map(([t, o]) => matchOptions(t, o))));")
        out = subprocess.run([NODE, "-e", script, str(ROOT / "intent.js"), json.dumps([[t, o] for t, o, _ in MULTI])],
                             capture_output=True, text=True, timeout=30, check=True).stdout
        for (t, o, want), got in zip(MULTI, json.loads(out)):
            self.assertEqual(got, want, (t, o))


class IntentFileTest(unittest.TestCase):
    def test_served_and_loaded(self):
        import os, tempfile, sys  # noqa: E401
        sys.path.insert(0, str(ROOT))
        os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="pickit-test-"))
        import app as server
        res = server.app.test_client().get("/intent.js")
        self.assertEqual(res.status_code, 200)
        self.assertIn("isActionCommand", res.get_data(as_text=True))
        res.close()
        self.assertRegex((ROOT / "index.html").read_text(encoding="utf-8"), r'<script src="intent\.js\?v=[0-9a-f]+"></script>')


if __name__ == "__main__":
    unittest.main()


DEALS = [   # 뽐뿌 핫딜 실제 제목 → (검색어, 조건, 핫딜가)
    ("[롯데온] 그린비아 영양케어 구수한맛 200ml 24팩 (24,500원/무료)", "그린비아 영양케어 구수한맛", "200ml, 24팩", "24,500원"),
    ("[롯데온] 밀레 남성 하펜 긴팔 집업 티셔츠 MUVFT421 (30,130원/무료)", "밀레 남성 하펜 긴팔 집업 티셔츠", "MUVFT421", "30,130원"),
    ("[롯데온] 학가산김치 7kg (33,750원/무료)", "학가산김치", "7kg", "33,750원"),
    ("[G마켓][스마일] 코카콜라 제로 355ml x 24 2+1 (15,900원/무료)", "코카콜라 제로", "355ml x 24, 2+1", "15,900원"),
    ("[쿠팡] 2+1 1kg (9,900원)", "2+1 1kg (9,900원)", "", "9,900원"),          # 2글자 이하가 되면 쇼핑몰명만 뺀 제목
    ("애플 맥북프로14 M6", "애플 맥북프로14 M6", "", ""),                      # 짧은 모델명(M6)은 남김
]


@unittest.skipUnless(NODE, "node가 없어요")
class DealQueryTest(unittest.TestCase):
    def test_deal_titles(self):
        script = ("const {dealQuery} = require(process.argv[1]);"
                  "console.log(JSON.stringify(JSON.parse(process.argv[2]).map(dealQuery)));")
        out = subprocess.run([NODE, "-e", script, str(ROOT / "intent.js"), json.dumps([d[0] for d in DEALS])],
                             capture_output=True, text=True, check=True)
        for (title, q, c, price), got in zip(DEALS, json.loads(out.stdout)):
            self.assertEqual(got, {"query": q, "condition": c, "price": price}, title)


SHORTS = [   # Gemini가 실패했을 때: 수식어·맛·색을 빼고 뒤쪽 2단어, 첫 단어가 브랜드면 브랜드 + 마지막 단어
    ("[네이버] 국내산 전라도식 총각김치 2kg (9,400원/무료)", "전라도식 총각김치"),        # 원산지 빼고 상품 종류 포함
    ("[롯데온] 그린비아 영양케어 구수한맛 200ml 24팩 (24,500원/무료)", "그린비아 영양케어"),   # ○○맛 빼기
    ("[롯데온] 밀레 남성 하펜 긴팔 집업 티셔츠 MUVFT421 (30,130원/무료)", "밀레 티셔츠"),     # 알려진 브랜드 + 마지막 단어
    ("[롯데온] 학가산김치 7kg (33,750원/무료)", "학가산김치"),
    ("[쿠팡] Apple 에어팟 프로 2 (299,000원)", "Apple 프로"),                               # 영문 브랜드, 숫자만인 단어는 건너뜀
    ("[11번가] 정품 무료배송 (1,000원)", "정품 무료배송"),                                   # 다 빠지면 원래 앞 2단어
]


@unittest.skipUnless(NODE, "node가 없어요")
class DealShortTest(unittest.TestCase):
    def test_rule_fallback(self):
        script = ("const {dealShort} = require(process.argv[1]);"
                  "console.log(JSON.stringify(JSON.parse(process.argv[2]).map(dealShort)));")
        out = subprocess.run([NODE, "-e", script, str(ROOT / "intent.js"), json.dumps([t for t, _ in SHORTS])],
                             capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(out.stdout), [q for _, q in SHORTS])


@unittest.skipUnless(NODE, "node가 없어요")
class DealQueryWithinTest(unittest.TestCase):
    """dealQueryWithin: 검색어를 최대 ms 기다리고, 늦거나 실패하면 대신 쓸 값 (결과는 한 번만)."""

    def run_cases(self):
        script = r"""
const {dealQueryWithin} = require(process.argv[1]);
const later = (ms, v, fail) => () => new Promise((ok, no) => setTimeout(() => fail ? no(new Error("x")) : ok(v), ms));
const calls = [];
const cases = {
  fast: dealQueryWithin(later(10, "학가산 김치"), "학가산김치", 200),
  timeout: dealQueryWithin(later(300, "늦은 답"), "밀레 남성", 50),
  fail: dealQueryWithin(later(10, null, true), "그린비아 영양케어", 200),
  empty: dealQueryWithin(later(10, "  "), "앞 두단어", 200),
  nul: dealQueryWithin(later(10, null), "앞 두단어", 200),
  sync_throw: dealQueryWithin(() => { throw new Error("x"); }, "대신", 200),
  once: new Promise(r => { let n = 0; dealQueryWithin(later(100, "늦음"), "대신", 20).then(v => { n++; calls.push(v); });
                           setTimeout(() => r({n, first: calls[0]}), 250); }),
};
Promise.all(Object.entries(cases).map(([k, p]) => p.then(v => [k, v]))).then(xs => console.log(JSON.stringify(Object.fromEntries(xs))));
"""
        out = subprocess.run([NODE, "-e", script, str(ROOT / "intent.js")], capture_output=True, text=True, check=True)
        return json.loads(out.stdout)

    def test_cases(self):
        r = self.run_cases()
        self.assertEqual(r["fast"], {"query": "학가산 김치", "source": "gemini"})
        self.assertEqual(r["timeout"], {"query": "밀레 남성", "source": "fallback"})      # 시간 초과 → 앞 2단어
        self.assertEqual(r["fail"], {"query": "그린비아 영양케어", "source": "fallback"})
        self.assertEqual(r["empty"]["source"], "fallback")
        self.assertEqual(r["nul"]["source"], "fallback")
        self.assertEqual(r["sync_throw"], {"query": "대신", "source": "fallback"})
        self.assertEqual(r["once"], {"n": 1, "first": {"query": "대신", "source": "fallback"}})   # 늦게 온 답으로 다시 안 바꿈

"""⚡ 찜/찜 빼기 결과 표시 테스트 (index.html).

- actWish: 기존 찜 함수(toggleWish·reWish)로 바꾸고 DB 저장 결과를 기다림. 실패하면 화면(wishList)도 되돌림
- 결과 카드(chatWishCard): 상태 배지·되돌리기·찜 목록 보기·결과에서 보기, 실패는 빨간 카드
- 결과 목록: 스크롤 없이 하트 튀기·테두리 강조, 헤더 찜 개수 튀기, prefers-reduced-motion이면 애니메이션 끔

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
HTML = (ROOT / "index.html").read_text(encoding="utf-8")


def part(start, end):
    i = HTML.index(start)
    return HTML[i:HTML.index(end, i)]


def body(sig):
    """함수 하나의 본문 (다음 줄 맨 앞 '}'까지)."""
    i = HTML.index(sig)
    return HTML[i:HTML.index("\n}\n", i)]


@unittest.skipUnless(shutil.which("node"), "node 없음")
class ActWishTest(unittest.TestCase):
    """실제 index.html의 찜 함수를 node에서 실행 (Supabase는 가짜)."""

    def run_js(self, scenario):
        code = "\n".join([
            "const norm = s => s.trim().split(/\\s+/).join(' ').toLowerCase();",
            "const GUEST = 'guest'; let loadedScope = 'u1'; const storeGet = () => []; const storeSet = () => {};",
            "const productUrl = p => p.url || null; const setStatus = () => {}; console.warn = () => {};",
            "let refreshed = 0; function refreshWish() { refreshed++; }",
            "let authUser = { id: 'u1' }; let shownResult = null; let recentlyRemoved = [];",
            "let fail = null; const calls = [];",
            "const builder = () => { const o = { upsert() { calls.push('upsert'); return o; }, delete() { calls.push('delete'); return o; },",
            "  eq() { return o; }, in() { return o; }, then(ok, bad) { return fail instanceof Error ? Promise.reject(fail).then(ok, bad)",
            "  : Promise.resolve({ error: fail }).then(ok, bad); } }; return o; };",
            "const sb = { from: () => builder() };",
            part("const WISH_MAX", "// ---------- 회원 찜"),
            part("const wishTime", "// 내 계정 찜 불러오기"),
            part("function reWish(", "// ⚡ 찜 결과를 결과 목록에"),
            "const A = { brand: '로지텍', model: 'K295', price: 39000, currency: 'KRW' };",
            "const B = { brand: '앱코', model: 'K660', price: 45000, currency: 'KRW' };",
            "const keys = () => wishList.map(w => w.key);",
            "(async () => { const out = await (async () => {" + scenario + "})();",
            "process.stdout.write(JSON.stringify(out)); })();",
        ])
        res = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)

    def test_add_success_saved(self):
        out = self.run_js("shownResult = { products: [A, B] }; const r = await actWish(A, true);"
                          "return { r, keys: keys(), calls };")
        self.assertEqual(out["r"], {"ok": True})
        self.assertEqual(out["keys"], ["로지텍 k295"])
        self.assertIn("upsert", out["calls"])

    def test_add_fail_reverts(self):
        out = self.run_js("shownResult = { products: [A, B] }; fail = { code: '42501', message: 'denied' };"
                          "const r = await actWish(A, true); return { r, keys: keys() };")
        self.assertEqual(out["r"], {"ok": False, "reason": "로그인이 만료됐거나 권한이 없어요"})
        self.assertEqual(out["keys"], [])   # 저장 안 됐으니 화면에도 찜 없음

    def test_remove_fail_restores_position(self):
        out = self.run_js("shownResult = { products: [A, B] }; await actWish(A, true); await actWish(B, true);"
                          "fail = new TypeError('Failed to fetch'); const r = await actWish(A, false);"
                          "return { r, keys: keys(), removed: recentlyRemoved.length };")
        self.assertEqual(out["r"], {"ok": False, "reason": "저장 서버에 연결할 수 없어요"})
        self.assertEqual(out["keys"], ["앱코 k660", "로지텍 k295"])   # 원래 자리로
        self.assertEqual(out["removed"], 0)

    def test_remove_success_then_undo(self):
        out = self.run_js("shownResult = { products: [A] }; await actWish(A, true); const r = await actWish(A, false);"
                          "const k1 = keys(); const rem = recentlyRemoved.map(w => w.key);"
                          "shownResult = null; const u = await actWish(recentlyRemoved[0], true);"   # 결과에 없으면 reWish
                          "return { r, k1, rem, u, k2: keys(), calls };")
        self.assertEqual((out["r"], out["k1"], out["rem"]), ({"ok": True}, [], ["로지텍 k295"]))
        self.assertEqual((out["u"], out["k2"]), ({"ok": True}, ["로지텍 k295"]))
        self.assertEqual(out["calls"].count("delete"), 1)

    def test_rewish_fail_keeps_removed_memory(self):
        out = self.run_js("shownResult = { products: [A] }; await actWish(A, true); await actWish(A, false); shownResult = null;"
                          "fail = { message: 'boom' }; const r = await actWish(recentlyRemoved[0], true);"
                          "return { r, keys: keys(), rem: recentlyRemoved.length };")
        self.assertEqual(out["r"], {"ok": False, "reason": "저장 서버에서 오류가 났어요"})
        self.assertEqual((out["keys"], out["rem"]), ([], 1))   # "다시 찜해줘"를 또 할 수 있게

    def test_already_no_toggle(self):
        out = self.run_js("shownResult = { products: [A] }; await actWish(A, true); calls.length = 0;"
                          "const r = await actWish(A, true); return { r, keys: keys(), calls };")
        self.assertEqual(out["r"], {"ok": True, "already": True})
        self.assertEqual((out["keys"], out["calls"]), (["로지텍 k295"], []))


class WishCardPageTest(unittest.TestCase):
    def test_client_tools_use_save_result(self):
        tool = body("async function runClientTool(")
        add = tool[tool.index('name === "add_favorite"'):tool.index('name === "remove_favorite"')]
        rem = tool[tool.index('name === "remove_favorite"'):tool.index('name === "open_favorites"')]
        for seg in (add, rem):
            self.assertIn("await actWish(", seg)
            self.assertIn('state: "fail"', seg)
            self.assertIn("pulseWish(", seg)
            self.assertNotIn("highlightProduct(", seg)   # 화면 밖이어도 스크롤하지 않음 (링크만)
            self.assertNotIn("toggleWish(", seg)          # actWish를 거쳐서만
        self.assertIn("찜하지 못했어요: ${r.reason}", add)
        self.assertIn('state: "already"', add)
        self.assertIn('state: "on"', add)
        self.assertIn('state: "off"', rem)
        self.assertIn("!seen ? idx : null", add)
        self.assertIn("if (r.card) chatWishCard(r.card);", body("async function runAct("))

    def test_card_contents(self):
        card = body("function chatWishCard(")
        for text in ("되돌리기", "찜 목록 보기", "결과에서 보기", "못했어요: ", 'openSheet("wishSheet")', "actWish(item, want)"):
            self.assertIn(text, card)
        self.assertNotIn("innerHTML", card)   # 상품명은 textContent로만
        self.assertIn('{ on: "♥ 찜 완료", off: "♡ 찜 해제", already: "이미 찜한 상품" }', HTML)
        self.assertIn('if (c.state !== "already")', card)   # 이미 찜한 상품은 되돌릴 게 없음

    def test_count_bump_and_reduced_motion(self):
        self.assertIn('replayClass(cnt, "bump"', body("function refreshWish("))
        self.assertIn("@media (prefers-reduced-motion: reduce) { #wishCount.bump, .heart.pop, .pick.wish-flash, #tbody tr.wish-flash { animation: none; } }", HTML)

    def test_card_mobile_wrap(self):
        self.assertIn(".wish-res-item b { flex: 1; min-width: 0;", HTML)
        css = part(".wish-res-item b {", "\n")
        self.assertIn("word-break: keep-all; overflow-wrap: anywhere;", css)
        self.assertIn("overflow-wrap: anywhere", part(".wish-fail {", "\n"))


if __name__ == "__main__":
    unittest.main()

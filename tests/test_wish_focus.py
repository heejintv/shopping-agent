"""⚡ "제일 싼 거 찜해 줘": 승인 카드가 뜨는 순간 그 상품 카드/비교표 줄로 스크롤 + 은은한 반짝임.

원인(확인): 11/23 1703519(⚡를 Function Calling으로 교체)에서 고르기 단계의 highlightProduct(...) 호출이 빠졌고,
승인 카드(approveCard)에는 강조가 다시 붙지 않음 → 찜 뒤 pulseWish(하트 튀기)만 남음 (스크롤 없음).
수정: holdWishTarget(승인 대기: 스크롤 + wish-pending 2~3번 반짝임) → celebrateWish(저장: "찜했어요 ♥" + 1~2초 강조)
      → releaseWishTarget(원래대로). 취소는 조용히 해제. 휴대폰: 채팅창을 잠깐 절반 높이로(half) 줄이고 그 위에 상품
index.html의 wishfocus 구간을 node에서 가짜 DOM으로 실제 실행해 확인.

실행: python -m unittest discover -s tests -v
"""

import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # noqa: E401,E702  tests/ (안전장치 찾기)
import _no_external  # noqa: E402,F401  실제 Gemini·Claude·Supabase 호출 차단: 다른 import보다 먼저

import json  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
NODE = shutil.which("node")

HARNESS = r"""
const [code, scJson] = [process.argv[1], process.argv[2]];
const sc = JSON.parse(scJson);
const log = [];
function el(tag, rect, cls = []) {
  const e = { tag, cls: new Set(cls), children: [], rect, offsetParent: rect ? {} : null, attrs: {},
    classList: { add: (...c) => c.forEach(x => e.cls.add(x)), remove: (...c) => c.forEach(x => e.cls.delete(x)),
                 contains: c => e.cls.has(c) },
    matches: s => s === tag, getBoundingClientRect: () => e.rect,
    querySelector: s => s === "td.model" ? e.children.find(c => c.cls.has("model")) || null : null,
    prepend: c => { e.children.unshift(c); c.parent = e; },
    remove: () => { if (e.parent) e.parent.children = e.parent.children.filter(c => c !== e); },
    setAttribute: (k, v) => { e.attrs[k] = v; } };
  return e;
}
const card = el("div", sc.card, ["pick"]);
const row = el("tr", sc.row);
row.children.push(Object.assign(el("td", null, ["model"]), { parent: row }));
const chat = el("div", null, sc.chatOpen ? ["open"] : []);
chat.getBoundingClientRect = () => ({ top: chat.cls.has("half") ? sc.halfTop : sc.chatTop });
const timers = [];
const ctx = {
  shownResult: { products: [{ k: "a" }, { k: "cheap" }] }, wishKey: p => p.k, innerHeight: 844,
  $: id => id === "chatBox" ? chat : null,
  matchMedia: q => ({ matches: q.includes("max-width") ? !!sc.mobile : q.includes("reduce") ? !!sc.reduce : false }),
  scrollBy: o => log.push(["scroll", o]),
  setTimeout: (f, ms) => { timers.push([f, ms]); return timers.length; }, clearTimeout: () => {},
  document: { querySelectorAll: s => s.startsWith(".pick") ? (s.includes('"1"') ? [card] : []) : (s.includes('"1"') ? [row] : []),
              createElement: t => el(t, null) },
};
const api = new Function(...Object.keys(ctx), code + "\nreturn { holdWishTarget, celebrateWish, releaseWishTarget };")(...Object.values(ctx));
const state = () => ({ card: [...card.cls].sort(), row: [...row.cls].sort(), chatHalf: chat.cls.has("half"),
  badge: (card.children[0] || row.children[0]?.children?.[0] || {}).textContent || null });
const out = {};
for (const step of sc.steps) {
  if (step === "hold") out.hold = api.holdWishTarget("cheap");
  if (step === "holdMissing") out.holdMissing = api.holdWishTarget("nope");
  if (step === "celebrate") out.celebrate = api.celebrateWish("cheap");
  if (step === "release") api.releaseWishTarget();
  if (step === "timers") { out.timerMs = timers.map(t => t[1]); timers.splice(0).forEach(t => t[0]()); }
  out[step + "State"] = state();
}
out.hold = !!out.hold; out.log = log;
console.log(JSON.stringify(out));
"""

OFF = {"top": 1500, "bottom": 1800, "height": 300}


@unittest.skipUnless(NODE, "node 없음")
class WishFocusTest(unittest.TestCase):
    def run_js(self, **sc):
        sc = {"card": OFF, "row": None, "chatTop": 99999, "halfTop": 422, **sc}
        code = HTML[HTML.index("// wishfocus:start"):HTML.index("// wishfocus:end")]
        p = subprocess.run([NODE, "-e", HARNESS, code, json.dumps(sc)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_hold_scrolls_and_glows(self):
        r = self.run_js(steps=["hold"])
        self.assertTrue(r["hold"])
        self.assertIn("wish-pending", r["holdState"]["card"])
        (kind, opt), = r["log"]
        self.assertEqual(opt["behavior"], "smooth")
        self.assertEqual(opt["top"], 1500 - (844 - 300) / 2)          # 화면 가운데로
        self.assertFalse(r["holdState"]["chatHalf"])

    def test_already_visible_no_scroll(self):
        r = self.run_js(card={"top": 200, "bottom": 500, "height": 300}, steps=["hold"])
        self.assertEqual(r["log"], [])
        self.assertIn("wish-pending", r["holdState"]["card"])

    def test_mobile_shows_above_chat(self):
        r = self.run_js(mobile=True, chatOpen=True, steps=["hold", "release"])
        self.assertTrue(r["holdState"]["chatHalf"])                     # 채팅창을 절반으로 → 위쪽에 상품
        (_, opt), = r["log"]
        self.assertEqual(opt["top"], 1500 - (422 - 300) / 2)            # 채팅창 위 빈 칸 가운데
        self.assertFalse(r["releaseState"]["chatHalf"])

    def test_tall_card_top_aligned_on_mobile(self):
        r = self.run_js(mobile=True, chatOpen=True, card={"top": 900, "bottom": 1400, "height": 500}, steps=["hold"])
        self.assertEqual(r["log"][0][1]["top"], 900 - 8)                # 카드가 칸보다 크면 위쪽부터 보이게

    def test_reduced_motion(self):
        r = self.run_js(reduce=True, steps=["hold"])
        self.assertEqual(r["log"][0][1]["behavior"], "auto")

    def test_row_when_no_card(self):
        r = self.run_js(card=None, row=OFF, steps=["hold"])
        self.assertIn("wish-pending", r["holdState"]["row"])

    def test_cancel_releases_quietly(self):
        r = self.run_js(steps=["hold", "release"])
        self.assertEqual(r["releaseState"]["card"], ["pick"])
        self.assertIsNone(r["releaseState"]["badge"])

    def test_approve_celebrates_then_restores(self):
        r = self.run_js(steps=["hold", "celebrate", "timers"])
        self.assertTrue(r["celebrate"])
        self.assertEqual(r["celebrateState"]["badge"], "찜했어요 ♥")
        self.assertIn("wish-saved", r["celebrateState"]["card"])
        self.assertNotIn("wish-pending", r["celebrateState"]["card"])
        self.assertTrue(all(1000 <= ms <= 2000 for ms in r["timerMs"]), r["timerMs"])   # 1~2초 뒤
        self.assertEqual(r["timersState"]["card"], ["pick"])
        self.assertIsNone(r["timersState"]["badge"])

    def test_missing_product(self):
        r = self.run_js(steps=["holdMissing", "celebrate"])
        self.assertFalse(r["celebrate"])
        self.assertEqual(r["log"], [])


class WiringTest(unittest.TestCase):
    def fn(self, name):
        m = re.search(r"^(async )?function " + name + r"\(.*?^}\n", HTML, re.S | re.M)
        self.assertIsNotNone(m, name)
        return m.group(0)

    def test_approve_card(self):
        src = self.fn("approveCard")
        self.assertLess(src.index("holdWishTarget(p.key)"), src.index("askUser("))   # 카드가 뜨는 순간
        self.assertIn("releaseWishTarget()", src)                                  # 취소: 조용히 해제

    def test_add_favorite(self):
        src = self.fn("runClientTool")
        part = src[src.index('if (name === "add_favorite")'):src.index('if (name === "remove_favorite")')]
        self.assertIn("celebrateWish(p.key)", part)
        self.assertGreaterEqual(part.count("releaseWishTarget()"), 3)               # 이미 찜·상품 없음·저장 실패
        self.assertIn("actWish(item, true)", part)                                  # 하트·찜 개수는 기존 함수로

    def test_count_updates(self):
        self.assertIn('replayClass(cnt, "bump", 500)', HTML)                       # 헤더 찜 개수 바로 갱신

    def test_css(self):
        css = HTML[:HTML.index("</style>")]
        self.assertRegex(css, r"\.pick\.wish-pending, #tbody tr\.wish-pending \{ animation: wishGlow 1s ease-in-out 3; \}")
        self.assertIn("var(--accent)", css[css.index("@keyframes wishGlow"):css.index("@keyframes wishGlow") + 200])
        rm = re.findall(r"@media \(prefers-reduced-motion: reduce\) \{[^\n]*wish-pending[^\n]*", css)
        self.assertTrue(rm and "animation: none" in rm[0])                          # 반짝임 없이 테두리만
        self.assertIn("#chatBox.half", css)


if __name__ == "__main__":
    unittest.main()

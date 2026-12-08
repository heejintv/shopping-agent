"""첫 접속 인트로 (발표용, 안전하게).

- 처음 한 번만(sessionStorage "pickit:intro"), sessionStorage가 안 되면 건너뜀
- 움직임 줄이기·공유 링크(?q=…)·자동 검사(navigator.webdriver, bot/crawler/headless UA)는 인트로 없음
- 전체 3초 안팎(오버레이·검색창 3초 이내), 오른쪽 아래 "건너뛰기" + 화면 어디든 누르거나 키를 누르면 바로 건너뜀
- JS가 멈춰도 CSS 애니메이션 끝에서 오버레이가 visibility:hidden (화면을 막지 않음)
- 인트로는 다른 스크립트를 기다리게 하지 않음 (서버 연결·로그인 확인은 그대로)
index.html의 intro 구간을 node에서 가짜 window·DOM으로 실제 실행해 확인.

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
CSS = HTML[:HTML.index("</style>")]

DECIDE = r"""
const [code, scJson] = [process.argv[1], process.argv[2]];
const out = [];
for (const sc of JSON.parse(scJson)) {
  const store = Object.assign({}, sc.store || {});
  const w = {
    matchMedia: q => ({ matches: !!sc.reduce && q.includes("reduce") }),
    location: { search: sc.search || "" },
    navigator: { webdriver: !!sc.webdriver, userAgent: sc.ua || "Mozilla/5.0 (iPhone) Safari" },
    sessionStorage: sc.noStorage ? { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); } }
      : { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; } },
  };
  const fn = new Function(code + "\nreturn shouldShowIntro;")();
  out.push({ show: fn(w), store });
}
console.log(JSON.stringify(out));
"""

END = r"""
const code = process.argv[1];
const listeners = {}, timers = [];
const cls = new Set(["intro-on"]);
let removed = false;
const intro = { remove: () => { removed = true; } };
const ctx = {
  document: { documentElement: { classList: { contains: c => cls.has(c), remove: c => cls.delete(c) } },
              getElementById: id => id === "intro" ? intro : null },
  addEventListener: (t, f, cap) => { listeners[t] = [f, cap]; },
  removeEventListener: (t, f) => { if (listeners[t] && listeners[t][0] === f) delete listeners[t]; },
  setTimeout: (f, ms) => { timers.push([f, ms]); return timers.length; }, clearTimeout: () => {},
};
const run = () => new Function(...Object.keys(ctx), code + "\nreturn endIntroSetup;")(...Object.values(ctx))();
run();
const r = { timer: timers.map(t => t[1]), events: Object.keys(listeners).sort(), capture: Object.values(listeners).map(l => l[1]) };
listeners.keydown[0]();
r.afterKey = { on: cls.has("intro-on"), removed, events: Object.keys(listeners) };
console.log(JSON.stringify(r));
"""


def segment(start, end):
    return HTML[HTML.index(start):HTML.index(end)]


@unittest.skipUnless(NODE, "node 없음")
class DecideTest(unittest.TestCase):
    def decide(self, *sc):
        code = segment("// intro-decide:start", "// intro-decide:end")
        p = subprocess.run([NODE, "-e", DECIDE, code, json.dumps(sc)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_cases(self):
        first, again, reduce, share, share_c, bot, webdriver, headless, blocked = self.decide(
            {}, {"store": {"pickit:intro": "1"}}, {"reduce": True}, {"search": "?q=%EB%A7%88%EC%9A%B0%EC%8A%A4"},
            {"search": "?c=x&q=a"}, {"ua": "Mozilla/5.0 (compatible; Googlebot/2.1)"}, {"webdriver": True},
            {"ua": "Mozilla/5.0 HeadlessChrome/131"}, {"noStorage": True})
        self.assertEqual(first, {"show": True, "store": {"pickit:intro": "1"}})   # 처음 한 번 + 기록
        for name, r in [("again", again), ("reduce", reduce), ("share", share), ("share_c", share_c), ("bot", bot),
                        ("webdriver", webdriver), ("headless", headless), ("blocked", blocked)]:
            self.assertFalse(r["show"], name)
        self.assertEqual(reduce["store"], {})    # 건너뛴 경우는 기록 안 함


@unittest.skipUnless(NODE, "node 없음")
class EndTest(unittest.TestCase):
    def test_timer_and_skip(self):
        code = segment("// intro-end:start", "// intro-end:end")
        p = subprocess.run([NODE, "-e", END, code], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        r = json.loads(p.stdout)
        self.assertEqual(r["timer"], [3000])                        # 3초 뒤 정리
        self.assertEqual(r["events"], ["keydown", "pointerdown"])
        self.assertTrue(all(r["capture"]))
        self.assertEqual(r["afterKey"], {"on": False, "removed": True, "events": []})   # 키 한 번에 바로 건너뜀


class MarkupTest(unittest.TestCase):
    def test_placement(self):
        body = HTML[HTML.index("<body>"):]
        self.assertLess(body.index('id="intro"'), body.index("<main>"))
        self.assertIn('<div class="intro-stage" aria-hidden="true">', HTML)   # 장식은 화면 읽기 프로그램에서 숨김
        intro = HTML[HTML.index('<div id="intro"'):HTML.index("<main>")]
        for text in ("픽잇", "고민은 짧게, 선택은 정확하게"):   # "Pickit"은 한 글자씩 (아래에서 확인)
            self.assertIn(text, intro)
        self.assertNotIn("await", intro)                          # 다른 스크립트를 기다리게 하지 않음
        self.assertNotIn("fetch(", intro)
        self.assertNotIn("<img", intro)                            # 외부 이미지·라이브러리 없이 SVG + CSS
        self.assertNotRegex(intro, r"(src|href)=")
        self.assertIn('class="intro-skip">건너뛰기</button>', intro)
        self.assertGreaterEqual(intro.count('class="intro-ico"'), 5)   # 옷·이어폰·컵·선물상자·하트…
        self.assertIn('class="intro-check"', intro)
        self.assertIn('class="intro-shine"', intro)
        self.assertEqual(re.findall(r'<span style="--i:\d">(.)</span>', intro), list("Pickit"))   # 한 글자씩

    def test_css_timing_and_safety(self):
        self.assertIn("#intro { display: none; }", CSS)
        out = re.search(r"animation: introOut ([\d.]+)s [a-z-]+ ([\d.]+)s forwards", CSS)
        self.assertIsNotNone(out)
        self.assertLessEqual(float(out.group(1)) + float(out.group(2)), 3.0)       # 전체 3초 이내
        settle = re.search(r"html\.intro-on #f \{ animation: introSettle ([\d.]+)s [a-z-]+ ([\d.]+)s both; \}", CSS)
        self.assertIsNotNone(settle)
        self.assertLessEqual(float(settle.group(1)) + float(settle.group(2)), 3.0)
        kf = CSS[CSS.index("@keyframes introOut"):CSS.index("@keyframes introOut") + 160]
        self.assertIn("visibility: hidden", kf)                    # JS가 멈춰도 화면을 막지 않음
        self.assertRegex(CSS, r"@media \(prefers-reduced-motion: reduce\) \{ #intro \{ display: none !important; \}")
        self.assertIn("word-break: keep-all", CSS[CSS.index("#intro p"):CSS.index("#intro p") + 200])


if __name__ == "__main__":
    unittest.main()

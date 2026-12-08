"""FIRST-1: 로그인 안 한 사람이 검색 버튼을 누르기 전에 "새 검색은 로그인 후"를 알 수 있다.
검색창 바로 아래 한 줄 안내 + [로그인], 로그인하면 숨김, 390px에서는 작은 글씨 한 줄 (화면은 사용자가 확인).

실행: python -m unittest discover -s tests -v
"""

import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # noqa: E401,E702  tests/ (안전장치 찾기)
import _no_external  # noqa: E402,F401  실제 Gemini·Claude·Supabase 호출 차단: 다른 import보다 먼저

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
NODE = shutil.which("node")


def js_function(name: str) -> str:
    """index.html에서 함수 하나의 소스 (다음 최상위 줄 전까지)."""
    m = re.search(r"^function " + name + r"\(.*?^}\n", HTML, re.S | re.M)
    assert m, name
    return m.group(0)


def js_let(name: str) -> str:
    m = re.search(r"^let " + name + r" = [^;]+;", HTML, re.M)
    assert m, name
    return m.group(0)


# setAuthUser가 부르는 다른 화면 함수는 빈 가짜로, 요소는 hidden 값이 바뀔 때마다 기록
HARNESS = r"""
const shown = [];   // loginHint가 보이게 된 순간 (hidden=false)
const els = {};
const $ = id => els[id] ||= (id === "loginHint"
  ? { _h: true, get hidden() { return this._h; }, set hidden(v) { this._h = v; if (!v) shown.push(step); } }
  : { hidden: false, value: "", textContent: "", title: "", querySelector: () => null, style: {}, setAttribute() {} });
let step = "";
var chatResult = null, actHistory = [], recentlyRemoved = [], watchAlerts = [], watchKeywords = [], watchUnread = 0, cmpAnswered = null;
const noop = () => {};
const wipeAccountScreen = noop, chatReset = noop, renderBell = noop, refreshUsage = noop, chatSetEnabled = noop;
const enterScope = () => false, loadCloudWish = () => Promise.resolve(), offerGuestWish = noop;
__DECLS__
__FUNCS__
const result = {};
for (const [name, steps] of Object.entries(JSON.parse(process.argv[1]))) {
  authUser = null; authChecked = false; shown.length = 0; els.loginHint = undefined;
  for (const s of steps) {
    step = s;
    if (s === "load") renderAuth();                       // 페이지를 열 때 첫 renderAuth() (로그인 확인 전)
    else if (s === "checked:user") setAuthUser({ id: "u1", email: "a@b.c" });   // INITIAL_SESSION: 로그인됨
    else if (s === "checked:none") setAuthUser(null);     // INITIAL_SESSION: 로그인 안 됨
    else if (s === "logout") setAuthUser(null);
  }
  result[name] = { shown: [...shown], hidden: $("loginHint").hidden };
}
console.log(JSON.stringify(result));
"""


class LoginHintTest(unittest.TestCase):
    def hint(self):
        m = re.search(r'<p [^>]*id="loginHint"[^>]*>.*?</p>', HTML, re.S)
        self.assertIsNotNone(m, "검색창 아래 로그인 안내 줄이 없어요")
        return m.group(0)

    def test_right_below_search_form(self):
        form_end = HTML.index("</form>", HTML.index('<form id="f">'))
        between = HTML[form_end:HTML.index('id="loginHint"')]
        self.assertNotIn("<div", between, "안내 줄은 검색창(form) 바로 다음에 있어야 해요")

    def test_text_and_login_button(self):
        h = self.hint()
        self.assertIn("🔒 새 검색은 로그인 후 쓸 수 있어요", h)
        self.assertIn("최근 검색 결과는 바로 볼 수 있어요", h)
        self.assertRegex(h, r'data-auth="login"[^>]*>로그인<')   # 기존 data-auth 처리로 로그인 창이 열림

    def test_hidden_until_auth_known(self):
        """로그인 상태를 알기 전에는 숨김 → 로그인한 사람에게 잠깐 보였다 사라지지 않음."""
        self.assertRegex(self.hint(), r"<p [^>]*\bhidden\b")

    def test_render_auth_toggles(self):
        body = js_function("renderAuth")
        self.assertIn("loginHint", body)
        self.assertIn("authChecked", body, "로그인 확인 전에는 보이지 않게 authChecked를 봐야 해요")

    def test_mobile_one_line(self):
        self.assertRegex(HTML, r"\.login-hint \{[^}]*white-space: nowrap")
        mobile = re.search(r"@media \(max-width: 520px\) \{[^\n]*\.login-hint[^\n]*", HTML)
        self.assertIsNotNone(mobile, "휴대폰에서 한 줄로 줄이는 규칙이 없어요")
        self.assertIn(".login-hint .more { display: none; }", mobile.group(0))



@unittest.skipUnless(NODE, "node가 없어요")
class LoginHintBehaviorTest(unittest.TestCase):
    """index.html의 실제 renderAuth·setAuthUser를 node에서 실행: 확인 전 숨김 → 비로그인일 때만 표시."""

    def run_steps(self, scenarios: dict) -> dict:
        code = HARNESS.replace("__DECLS__", js_let("authUser") + "\n" + js_let("authChecked")) \
                      .replace("__FUNCS__", js_function("renderAuth") + js_function("setAuthUser"))
        out = subprocess.run([NODE, "-e", code, json.dumps(scenarios)], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_logged_in_never_flashes(self):
        """저장된 로그인이 있는 사람: 첫 renderAuth()부터 확인 뒤까지 한 번도 보이지 않음 (밀렸다 올라가는 깜빡임 없음)."""
        r = self.run_steps({"login": ["load", "checked:user"]})["login"]
        self.assertEqual(r["shown"], [])
        self.assertTrue(r["hidden"])

    def test_hidden_before_check(self):
        r = self.run_steps({"wait": ["load"]})["wait"]
        self.assertEqual(r["shown"], [])
        self.assertTrue(r["hidden"])

    def test_shown_only_after_check_says_guest(self):
        r = self.run_steps({"guest": ["load", "checked:none"]})["guest"]
        self.assertEqual(r["shown"], ["checked:none"])   # 확인 결과가 나온 그때 처음 보임
        self.assertFalse(r["hidden"])

    def test_logout_shows(self):
        r = self.run_steps({"out": ["load", "checked:user", "logout"]})["out"]
        self.assertEqual(r["shown"], ["logout"])
        self.assertFalse(r["hidden"])


if __name__ == "__main__":
    unittest.main()

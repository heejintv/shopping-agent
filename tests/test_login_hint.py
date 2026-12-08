"""FIRST-1: 로그인 안 한 사람이 검색 버튼을 누르기 전에 "새 검색은 로그인 후"를 알 수 있다.
검색창 바로 아래 한 줄 안내 + [로그인], 로그인하면 숨김, 390px에서는 작은 글씨 한 줄 (화면은 사용자가 확인).

실행: python -m unittest discover -s tests -v
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "index.html").read_text(encoding="utf-8")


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
        body = HTML[HTML.index("function renderAuth()"):HTML.index("function setAuthMode(")]
        self.assertIn('$("loginHint").hidden = !!authUser;', body)

    def test_mobile_one_line(self):
        self.assertRegex(HTML, r"\.login-hint \{[^}]*white-space: nowrap")
        mobile = re.search(r"@media \(max-width: 520px\) \{[^\n]*\.login-hint[^\n]*", HTML)
        self.assertIsNotNone(mobile, "휴대폰에서 한 줄로 줄이는 규칙이 없어요")
        self.assertIn(".login-hint .more { display: none; }", mobile.group(0))


if __name__ == "__main__":
    unittest.main()

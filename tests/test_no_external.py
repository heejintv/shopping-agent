"""테스트 공통 안전장치(tests/_no_external.py)가 실제로 막는지 + 모든 테스트 파일이 맨 먼저 불러오는지.

실행: python -m unittest discover -s tests -v
"""

import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # noqa: E401,E702  tests/ (안전장치 찾기)
import _no_external  # noqa: E402,F401  실제 Gemini·Claude·Supabase 호출 차단: 다른 import보다 먼저

import os  # noqa: E402
import re  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402
import unittest  # noqa: E402
import urllib.request  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest import mock  # noqa: E402

from _no_external import ExternalCallBlocked, expect_blocked  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import members  # noqa: E402

PROJECT_MODULES = {p.stem for p in ROOT.glob("*.py")}


class EveryFileUsesGuardTest(unittest.TestCase):
    def test_guard_imported_before_project_modules(self):
        for f in sorted((ROOT / "tests").glob("test_*.py")):
            lines = f.read_text(encoding="utf-8").splitlines()
            guard = next((i for i, l in enumerate(lines) if l.startswith("import _no_external")), None)
            self.assertIsNotNone(guard, f"{f.name}: 맨 앞에 import _no_external 이 없어요")
            for i, line in enumerate(lines[:guard]):
                m = re.match(r"\s*(?:import|from)\s+([\w.]+)", line)
                if m and m.group(1).split(".")[0] in PROJECT_MODULES | {"tests"}:
                    self.fail(f"{f.name}:{i + 1}: 안전장치보다 먼저 프로젝트 모듈을 불러와요")


class GuardBlocksTest(unittest.TestCase):
    def test_secret_env_blank(self):
        """.env의 진짜 키가 테스트 프로세스에 들어오지 않음 (app이 setdefault로 읽으므로)."""
        import app  # noqa: F401  .env를 읽는 app을 불러온 뒤에도
        for name in ("GEMINI_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "SUPABASE_SERVICE_KEY", "SUPABASE_URL"):
            self.assertEqual(os.environ.get(name), "", name)

    def test_http_blocked(self):
        with expect_blocked() as b, self.assertRaises(ExternalCallBlocked):
            urllib.request.urlopen("https://generativelanguage.googleapis.com/", timeout=1)
        self.assertTrue(b.caught)

    def test_supabase_request_blocked(self):
        env = {"SUPABASE_URL": "https://example.supabase.co", "SUPABASE_SERVICE_KEY": "sb_secret_fake"}
        with mock.patch.dict(os.environ, env), expect_blocked(), self.assertRaises(ExternalCallBlocked):
            members._request("GET", "search_cache", {"limit": "1"})

    def test_raw_socket_blocked(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(s.close)
        with expect_blocked(), self.assertRaises(ExternalCallBlocked):
            s.connect(("8.8.8.8", 443))

    def test_localhost_allowed(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(s.close)
        s.settimeout(1)
        self.assertNotEqual(s.connect_ex(("127.0.0.1", 9)), None)   # 막히지 않음 (연결 거부여도 괜찮음)

    def test_claude_cli_blocked(self):
        with expect_blocked(), self.assertRaises(ExternalCallBlocked):
            subprocess.run(["claude", "-p", "hi"], capture_output=True)
        with expect_blocked(), self.assertRaises(ExternalCallBlocked):
            subprocess.run(["/usr/local/bin/claude", "-p", "hi"], capture_output=True)

    def test_other_subprocess_allowed(self):
        out = subprocess.run([sys.executable, "-c", "print(1)"], capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "1")

    def test_swallowed_call_still_fails_test(self):
        """코드가 예외를 잡아 삼켜도(로그만 남김) 그 테스트는 실패로 바뀜."""
        class Inner(unittest.TestCase):
            def test_it(self):
                try:
                    urllib.request.urlopen("https://api.anthropic.com/", timeout=1)
                except Exception:
                    pass
        result = unittest.TestResult()
        with expect_blocked():
            Inner("test_it").run(result)
        self.assertEqual(len(result.failures), 1)
        self.assertIn("실제 외부 호출", result.failures[0][1])


if __name__ == "__main__":
    unittest.main()

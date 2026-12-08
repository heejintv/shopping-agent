"""내 PC 서버에 Python 3.12(crewai)가 없으면 관리자 [보고서 만들기]·승인을 Render로 보내기.

- /health에 report(이 서버에서 보고서를 만들 수 있는지)
- Render의 CORS: 내 PC에서 연 관리자 화면(http://localhost:5000)은 /admin/report·/admin/report/approve만 허용
  (검색 등 다른 경로는 지금처럼 GitHub Pages만). 다른 사이트는 허용 안 함
- admin.html: 내 PC가 report=false면 RENDER_URL로 같은 토큰을 붙여 보냄. 잠들었으면 /health로 깨우고,
  그래도 안 되면 "잠시 후 다시 눌러 주세요"만. "이 환경에서는 쓸 수 없어요" 경고는 화면에 안 보임
  (node에서 가짜 fetch로 실제 코드를 실행해 확인)

실행: python -m unittest discover -s tests -v
"""

import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # noqa: E401,E702  tests/ (안전장치 찾기)
import _no_external  # noqa: E402,F401  실제 Gemini·Claude·Supabase 호출 차단: 다른 import보다 먼저

import json  # noqa: E402
import os  # noqa: E402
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
import report_crew  # noqa: E402

ADMIN = (ROOT / "admin.html").read_text(encoding="utf-8")
LOCAL = "http://localhost:5000"
RENDER = "https://pickit-31qt.onrender.com"


class HealthTest(unittest.TestCase):
    def test_report_flag(self):
        c = server.app.test_client()
        for ok in (True, False):
            with mock.patch.object(report_crew, "available", return_value=ok):
                self.assertIs(c.get("/health").get_json()["report"], ok)


class CorsTest(unittest.TestCase):
    def setUp(self):
        self.c = server.app.test_client()

    def preflight(self, path, origin):
        return self.c.options(path, headers={"Origin": origin, "Access-Control-Request-Method": "POST",
                                             "Access-Control-Request-Headers": "authorization, content-type"})

    def test_local_admin_page_can_call_render_report(self):
        for origin in (LOCAL, "http://127.0.0.1:5000"):
            for path in ("/admin/report", "/admin/report/approve"):
                r = self.preflight(path, origin)
                self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), origin, (origin, path))
                self.assertIn("Authorization", r.headers.get("Access-Control-Allow-Headers", ""))
                self.assertIn("POST", r.headers.get("Access-Control-Allow-Methods", ""))
            self.assertIsNone(r.headers.get("Access-Control-Allow-Credentials"))   # 쿠키 없이 토큰 헤더만

    def test_other_paths_unchanged(self):
        for path in ("/search", "/admin/stats", "/admin/report/auto", "/chat"):
            self.assertIsNone(self.preflight(path, LOCAL).headers.get("Access-Control-Allow-Origin"), path)
        self.assertEqual(self.preflight("/search", server.ALLOWED_ORIGIN).headers.get("Access-Control-Allow-Origin"),
                         server.ALLOWED_ORIGIN)

    def test_other_sites_denied(self):
        for origin in ("https://evil.example", "http://localhost:5001", "null"):
            self.assertIsNone(self.preflight("/admin/report", origin).headers.get("Access-Control-Allow-Origin"), origin)

    def test_still_needs_admin(self):
        r = self.c.post("/admin/report", json={}, headers={"Origin": LOCAL})
        self.assertEqual(r.status_code, 401)


HARNESS = r"""
const [code, scJson] = [process.argv[1], process.argv[2]];
const out = [];
(async () => {
  for (const sc of JSON.parse(scJson)) {
    const calls = [];
    const ctx = {
      RENDER_URL: sc.render, base: sc.base, baseInfo: sc.info, baseHeaders: { "x-local": "1" },
      AbortSignal: { timeout: ms => ({ ms }) },
      fetch: async (url, opts) => { calls.push([url, opts && opts.signal && opts.signal.ms]);
        if (!(sc.up || []).includes(url)) throw new TypeError("down"); return { ok: true, json: async () => ({ ok: true }) }; },
      $: () => ({ set textContent(v) { ctx.msg = v; } }),
    };
    const fn = new Function(...Object.keys(ctx), code + "\nreturn { reportServer, setCtx: v => {} };");
    const api = fn(...Object.values(ctx));
    const r = await api.reportServer(sc.wake);
    out.push({ r, calls });
  }
  console.log(JSON.stringify(out));
})();
"""


@unittest.skipUnless(shutil.which("node"), "node 없음")
class AdminReportServerTest(unittest.TestCase):
    def run_js(self, *sc):
        code = ADMIN[ADMIN.index("// reportserver:start"):ADMIN.index("// reportserver:end")]
        p = subprocess.run(["node", "-e", HARNESS, code, json.dumps(sc)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_choices(self):
        local_ok, remote, render_page, asleep, sleeping_quiet = self.run_js(
            {"base": LOCAL, "info": {"report": True}, "render": RENDER, "wake": True},
            {"base": LOCAL, "info": {"report": False}, "render": RENDER, "wake": True, "up": [RENDER + "/health"]},
            {"base": RENDER, "info": {"report": True}, "render": RENDER, "wake": True},
            {"base": LOCAL, "info": {"report": False}, "render": RENDER, "wake": True},
            {"base": LOCAL, "info": {"report": False}, "render": RENDER, "wake": False, "up": [RENDER + "/health"]})
        self.assertEqual(local_ok, {"r": {"url": LOCAL, "headers": {"x-local": "1"}}, "calls": []})
        self.assertEqual(remote["r"], {"url": RENDER, "headers": {}})       # 같은 토큰은 reportCall이 붙임
        self.assertEqual(remote["calls"], [[RENDER + "/health", 60000]])   # 잠든 서버는 최대 1분 깨우기
        self.assertEqual(render_page["r"]["url"], RENDER)
        self.assertIsNone(asleep["r"])
        self.assertEqual(sleeping_quiet["calls"], [[RENDER + "/health", 3000]])   # 처음 열 때는 짧게만 (깨우지 않음)

    def test_page_wording(self):
        self.assertIn("잠시 후 다시 눌러 주세요", ADMIN)
        self.assertNotIn("이 환경에서는", ADMIN)
        call = ADMIN[ADMIN.index("async function reportCall"):ADMIN.index("function showReport")]
        self.assertIn("reportServer(", call)
        self.assertIn("Authorization: `Bearer ${t}`", call)
        self.assertNotIn("base + path", call)                              # 만들기·상태·승인 모두 고른 서버로

    def test_unavailable_error_not_shown(self):
        call = ADMIN[ADMIN.index("async function reportCall"):ADMIN.index("function showReport")]
        self.assertIn("res.status === 503", call)                          # 혹시 받아도 경고 대신 다시 누르기 안내
        self.assertIn("RETRY", call)


if __name__ == "__main__":
    unittest.main()

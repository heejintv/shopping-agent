"""쇼핑몰 페이지를 Apps Script 중계로 대신 열기 (Render IP로 다나와 403).

- proxy/gemini_proxy.gs: action "fetch" = 비밀값이 맞을 때만, GET만, 허용 도메인만, 앞부분만. Gemini 중계는 그대로
  (node에서 가짜 UrlFetchApp·PropertiesService로 실제 코드를 실행해 확인)
- links.py: 직접 접속이 403·차단이면(또는 Render에서 차단으로 알려진 사이트면) 중계로 한 번 더 (LINK_PROXY=1일 때)
- /admin/shop-check: 다나와 상품 페이지 하나를 직접/중계로 열어 결과(상태)와 별점 읽기 성공 여부만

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
import auth  # noqa: E402
import links  # noqa: E402
import members  # noqa: E402

server.ASYNC_LOG = False
GS = (ROOT / "proxy" / "gemini_proxy.gs").read_text(encoding="utf-8")
ADMIN = (ROOT / "admin.html").read_text(encoding="utf-8")
NODE = shutil.which("node")
SECRET = "test-proxy-secret-1234"
PROXY_ENV = {"GEMINI_PROXY_URL": "https://script.google.com/macros/s/FAKE/exec", "GEMINI_PROXY_SECRET": SECRET,
             "LINK_PROXY": "1"}
URL = "https://prod.danawa.com/info/?pcode=106756001"
PAGE = ('<html><head><title>Apple 맥북에어 15 M3 : 다나와</title><script type="application/ld+json">'
        '{"@type":"Product","aggregateRating":{"ratingValue":"4.8","reviewCount":"321","bestRating":"5"}}'
        "</script></head><body>…</body></html>")

# Apps Script 실행 환경 흉내: 스크립트 속성·UrlFetchApp·ContentService
GS_HARNESS = r"""
const vm = require("vm");
const [code, scenariosJson] = [process.argv[1], process.argv[2]];
const results = [];
for (const sc of JSON.parse(scenariosJson)) {
  const calls = [];
  const ctx = {
    PropertiesService: { getScriptProperties: () => ({ getProperty: k => (sc.props || {})[k] ?? null }) },
    ContentService: { MimeType: { JSON: "json" }, createTextOutput: s => ({ text: s, setMimeType() { return this; } }) },
    UrlFetchApp: { fetch: (url, opts) => {
      calls.push({ url, method: (opts && opts.method) || "get", follow: opts && opts.followRedirects,
                   headers: opts && opts.headers });
      const r = (sc.responses || {})[url] || { code: 200, headers: { "Content-Type": "text/html" }, body: "<html></html>" };
      return { getResponseCode: () => r.code, getHeaders: () => r.headers || {},
               getContentText: () => r.body === "BIG" ? "x".repeat(900000) : (r.body || "") };
    } },
  };
  vm.createContext(ctx);
  vm.runInContext(code, ctx);
  const out = JSON.parse(ctx.doPost({ postData: { contents: JSON.stringify(sc.req) } }).text);
  if (out.body && typeof out.body.html === "string") out.body.html_len = out.body.html.length, delete out.body.html;
  results.push({ out, calls });
}
console.log(JSON.stringify(results));
"""


@unittest.skipUnless(NODE, "node가 없어요")
class AppsScriptFetchTest(unittest.TestCase):
    PROPS = {"GEMINI_PROXY_SECRET": SECRET, "GEMINI_API_KEY": "fake-gemini-key"}

    def run_gs(self, *scenarios):
        out = subprocess.run([NODE, "-e", GS_HARNESS, GS, json.dumps(scenarios)], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def fetch(self, url, secret=SECRET, props=None, responses=None):
        return {"props": props or self.PROPS, "req": {"secret": secret, "action": "fetch", "url": url},
                "responses": responses or {}}

    def test_wrong_secret(self):
        (r,) = self.run_gs(self.fetch(URL, secret="nope"))
        self.assertEqual(r["out"]["status"], 401)
        self.assertEqual(r["out"]["body"]["error"]["status"], "PROXY_UNAUTHORIZED")
        self.assertEqual(r["calls"], [])

    def test_only_allowed_domains(self):
        bad = ["https://example.com/", "https://danawa.com.evil.com/x", "https://danawa.com@evil.com/",
               "http://127.0.0.1/", "file:///etc/passwd", "https://evil.com/?u=danawa.com", ""]
        for r in self.run_gs(*[self.fetch(u) for u in bad]):
            self.assertEqual(r["out"]["status"], 403, r)
            self.assertEqual(r["out"]["body"]["error"]["status"], "PROXY_URL_NOT_ALLOWED")
            self.assertEqual(r["calls"], [])

    def test_get_only_and_truncated(self):
        (r,) = self.run_gs(self.fetch(URL, responses={URL: {"code": 200, "headers": {"Content-Type": "text/html"}, "body": "BIG"}}))
        self.assertEqual(r["out"]["status"], 200)
        self.assertEqual(r["calls"][0]["method"], "get")
        self.assertIs(r["calls"][0]["follow"], False)          # 리다이렉트는 직접 따라가며 도메인 다시 확인
        self.assertEqual(r["out"]["body"]["status_code"], 200)
        self.assertLessEqual(r["out"]["body"]["html_len"], 400000)
        self.assertNotIn("Authorization", json.dumps(r["calls"][0]["headers"] or {}))

    def test_status_passed_through(self):
        (r,) = self.run_gs(self.fetch(URL, responses={URL: {"code": 403, "headers": {"Content-Type": "text/html"}, "body": "no"}}))
        self.assertEqual((r["out"]["status"], r["out"]["body"]["status_code"]), (403, 403))

    def test_redirects_checked(self):
        other = "https://evil.com/x"
        ok2 = "https://prod.danawa.com/info/?pcode=2"
        r1, r2 = self.run_gs(
            self.fetch(URL, responses={URL: {"code": 302, "headers": {"Location": other}}}),
            self.fetch(URL, responses={URL: {"code": 301, "headers": {"location": "/info/?pcode=2"}},
                                       ok2: {"code": 200, "headers": {"Content-Type": "text/html"}, "body": "<html>ok</html>"}}))
        self.assertEqual(r1["out"]["status"], 403)
        self.assertEqual(len(r1["calls"]), 1)
        self.assertEqual(r2["out"]["status"], 200)
        self.assertEqual([c["url"] for c in r2["calls"]], [URL, ok2])

    def test_fetch_works_without_gemini_key(self):
        (r,) = self.run_gs(self.fetch(URL, props={"GEMINI_PROXY_SECRET": SECRET}))
        self.assertEqual(r["out"]["status"], 200)

    def test_gemini_relay_unchanged(self):
        req = {"secret": SECRET, "model": "gemini-2.5-flash", "request": {"contents": []}}
        gem = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
        (r,) = self.run_gs({"props": self.PROPS, "req": req,
                            "responses": {gem: {"code": 200, "headers": {}, "body": '{"candidates": []}'}}})
        self.assertEqual(r["out"], {"status": 200, "body": {"candidates": []}})
        self.assertEqual(r["calls"][0]["url"], gem)
        self.assertEqual(r["calls"][0]["method"], "post")

    def test_domain_lists_match_server(self):
        m = re.search(r"var PAGE_DOMAINS = \[([^\]]*)\]", GS)
        self.assertIsNotNone(m)
        self.assertEqual(sorted(re.findall(r'"([^"]+)"', m.group(1))), sorted(links.PROXY_DOMAINS))


class ProxyBase(unittest.TestCase):
    def setUp(self):
        links._blocked_until.clear()
        links._recent.clear()
        self.posts = []
        self.proxy_reply = {"status": 200, "body": {"status_code": 200, "content_type": "text/html; charset=utf-8", "html": PAGE}}

        def fake_post(payload):
            self.posts.append(payload)
            return self.proxy_reply
        mock.patch.object(links, "_proxy_post", side_effect=fake_post).start()
        self.direct = mock.patch.object(links, "fetch_page_info", return_value=(None, "http_403")).start()
        self.addCleanup(mock.patch.stopall)

    def verify(self, url=URL, env=None):
        p = {"brand": "Apple", "model": "맥북에어 15 M3", "url": url, "rating": None}
        with mock.patch.dict(os.environ, {**PROXY_ENV, "RENDER": "", "LINK_BLOCK_MODE": "", **(env or {})}):
            links.verify_links([p])
        return p


class ServerProxyTest(ProxyBase):
    def test_403_then_proxy_ok_reads_rating(self):
        p = self.verify()
        self.direct.assert_called_once()
        self.assertEqual(self.posts, [{"secret": SECRET, "action": "fetch", "url": URL}])
        self.assertTrue(p["url_verified"])
        self.assertEqual((p["rating"], p["review_count"], p["rating_source"]), (4.8, 321, "page"))

    def test_render_known_blocked_goes_straight_to_proxy(self):
        p = self.verify(env={"RENDER": "true"})
        self.direct.assert_not_called()                     # 다나와는 직접 접속을 기다리지 않음
        self.assertEqual(len(self.posts), 1)
        self.assertTrue(p["url_verified"])

    def test_proxy_fails_keeps_old_behavior(self):
        self.proxy_reply = {"status": 403, "body": {"status_code": 403, "content_type": "text/html", "html": "blocked"}}
        p = self.verify(env={"RENDER": "true"})
        self.assertEqual(p["url"], URL)                     # Render: 링크는 남기고 '확인 불가' (화면은 상품 보기 ↗)
        self.assertEqual(p["url_status"], "unverifiable")
        self.assertFalse(p["url_verified"])

    def test_off_without_link_proxy(self):
        self.verify(env={"LINK_PROXY": ""})
        self.assertEqual(self.posts, [])

    def test_not_allowed_domain_not_sent(self):
        self.verify(url="https://www.example-shop.com/p/1")
        self.assertEqual(self.posts, [])

    def test_reasons(self):
        cases = [({"status": 401, "body": {"error": {"status": "PROXY_UNAUTHORIZED"}}}, "proxy_unauthorized"),
                 ({"status": 400, "body": {"error": {"status": "INVALID_ARGUMENT"}}}, "proxy_not_updated"),
                 ({"status": 403, "body": {"error": {"status": "PROXY_URL_NOT_ALLOWED"}}}, "proxy_denied"),
                 ({"status": 429, "body": {"status_code": 429, "html": ""}}, "http_429"),
                 ({"status": 200, "body": {"status_code": 200, "content_type": "application/json", "html": ""}}, "not_html"),
                 ("garbage", "proxy_error")]
        with mock.patch.dict(os.environ, PROXY_ENV):
            for reply, want in cases:
                self.proxy_reply = reply
                self.assertEqual(links.fetch_via_proxy(URL), (None, want), reply)
            self.proxy_reply = {"status": 200, "body": {"status_code": 200, "content_type": "text/html", "html": PAGE}}
            self.assertEqual(links.fetch_via_proxy(URL), (PAGE, "ok"))
        with mock.patch.dict(os.environ, {"GEMINI_PROXY_URL": "", "GEMINI_PROXY_SECRET": ""}):
            self.assertEqual(links.fetch_via_proxy(URL), (None, "proxy_off"))


class AdminShopCheckTest(ProxyBase):
    def setUp(self):
        super().setUp()
        self.client = server.app.test_client()
        users = {"admin-token": {"id": "u-admin", "email": "a@x.com"}, "user-token": {"id": "u-user", "email": "u@x.com"}}

        def fake_fetch_user(token):
            if token in users:
                return users[token]
            raise auth.AuthError("로그인이 만료됐어요.")
        mock.patch.object(auth, "fetch_user", side_effect=fake_fetch_user).start()
        mock.patch.object(members, "get_role", side_effect=lambda uid, fresh=False: "admin" if uid == "u-admin" else "user").start()

    def get(self, token=None):
        return self.client.get("/admin/shop-check", headers={"Authorization": f"Bearer {token}"} if token else {})

    def test_permissions(self):
        self.assertEqual(self.get().status_code, 401)
        self.assertEqual(self.get("user-token").status_code, 403)
        self.direct.assert_not_called()
        self.assertEqual(self.posts, [])

    def test_direct_blocked_proxy_ok(self):
        with mock.patch.dict(os.environ, PROXY_ENV):
            r = self.get("admin-token")
        d = r.get_json()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.assertEqual(d["url"], server.links.SHOP_CHECK_URL)
        self.assertEqual((d["direct"]["result"], d["direct"]["rating_ok"]), ("http_403", False))
        self.assertEqual((d["proxy"]["result"], d["proxy"]["rating_ok"]), ("ok", True))
        self.assertTrue(d["proxy_in_search"])
        text = r.get_data(as_text=True)
        self.assertNotIn("<html", text)                     # 페이지 내용은 안 돌려줌
        self.assertNotIn(SECRET, text)

    def test_proxy_not_configured(self):
        with mock.patch.dict(os.environ, {"GEMINI_PROXY_URL": "", "GEMINI_PROXY_SECRET": "", "LINK_PROXY": ""}):
            d = self.get("admin-token").get_json()
        self.assertEqual(d["proxy"]["result"], "proxy_off")
        self.assertFalse(d["proxy_in_search"])

    def test_admin_page_has_no_button(self):
        """발표 때 실패 표시가 보이지 않게 관리자 화면에서는 뺌 (서버 /admin/shop-check는 시험용으로 남김)."""
        self.assertNotIn('id="shopCheck"', ADMIN)
        self.assertNotIn("/admin/shop-check", ADMIN)
        self.assertNotIn("쇼핑몰 접속 확인", ADMIN)


class ProbeTest(ProxyBase):
    def test_probe_rows_and_log(self):
        self.direct.return_value = ('<html><title>G마켓</title><script>var d = {"avgStar": "4.6"};</script></html>', "ok")
        with mock.patch.dict(os.environ, PROXY_ENV), self.assertLogs("pickit.links", "WARNING") as logs:
            rows = links.probe_sites({"gmarket": "https://item.gmarket.co.kr/Item?goodscode=1"})
        (row,) = rows
        self.assertEqual(row["direct"]["result"], "ok")
        self.assertIsNone(row["direct"]["rating"])                 # JSON-LD 없음
        self.assertEqual(row["direct"]["hint"], "avgStar=4.6")     # 페이지 안 평점 값은 있음
        self.assertEqual((row["proxy"]["result"], row["proxy"]["rating"], row["proxy"]["count"]), ("ok", 4.8, 321))
        text = "\n".join(logs.output)
        self.assertIn("shop-probe gmarket", text)
        self.assertNotIn("<html", text)                            # 페이지 내용은 로그에 안 남김
        self.assertNotIn(SECRET, text)

    def test_probe_urls_cover_sites(self):
        self.assertEqual(set(links.PROBE_URLS), {"11st", "gmarket", "auction", "ssg", "lotteon", "coupang", "danawa"})
        for url in links.PROBE_URLS.values():
            self.assertTrue(links.proxy_allowed(url), url)

    def test_probe_only_on_render_until_cutoff(self):
        with mock.patch.object(server.threading, "Thread") as th:
            with mock.patch.object(server, "ON_RENDER", False):
                self.assertFalse(server.start_shop_probe())
            with mock.patch.object(server, "ON_RENDER", True):
                late = server.SHOP_PROBE_UNTIL.replace(day=10)
                self.assertFalse(server.start_shop_probe(now=late))
                self.assertTrue(server.start_shop_probe(now=server.SHOP_PROBE_UNTIL.replace(hour=12)))
            th.assert_called_once()


if __name__ == "__main__":
    unittest.main()

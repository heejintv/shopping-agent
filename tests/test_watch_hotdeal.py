"""tools/watch_hotdeal.py (GitHub Actions 핫딜 감시) 테스트. 네트워크는 가짜로 바꾼다.

- /health로 깨우고 재시도 → /watch/keywords (X-Watch-Token) → 뽐뿌 RSS(euc-kr) → 키워드 포함 글만 → /watch/alerts
- 로그에는 건수만 (토큰·제목·링크·키워드 없음)
- RSS가 막히면(403) 이유를 남기고 코드 1
"""

import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # noqa: E401,E702  tests/ (안전장치 찾기)
import _no_external  # noqa: E402,F401  실제 Gemini·Claude·Supabase 호출 차단: 다른 import보다 먼저

import contextlib
import io
import json
import sys
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import watch_hotdeal as wh  # noqa: E402

TOKEN = "t" * 40
NOW = datetime.now(timezone.utc)


def rss(items, encoding="euc-kr") -> bytes:
    body = "".join(f"<item><title><![CDATA[{t}]]></title><link>{l.replace("&", "&amp;")}</link><pubDate>{d}</pubDate></item>" for t, l, d in items)
    xml = f'<?xml version="1.0" encoding="{encoding}"?><rss version="2.0"><channel><title>뽐뿌</title>{body}</channel></rss>'
    return xml.encode("cp949" if encoding == "euc-kr" else encoding)


ITEMS = [
    ("[롯데온] 핑크  필통 3종 (3,900원/무료)", "https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=1", format_datetime(NOW - timedelta(minutes=10))),
    ("[쿠팡] AirPods Pro 2 (199,000원/무료)", "https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=2", format_datetime(NOW - timedelta(minutes=30))),
    ("[G마켓] 핑크 필통 옛날 글 (1,000원)", "https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=3", format_datetime(NOW - timedelta(days=1))),
    ("[11번가] 키보드 (9,900원)", "https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=4", format_datetime(NOW - timedelta(minutes=5))),
]


class FakeResp:
    def __init__(self, status, body=b""):
        self.status, self.body = status, body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.body


class FakeNet:
    """URL별 응답 (목록이면 차례대로). 보낸 요청을 기록."""

    def __init__(self, routes):
        self.routes = {k: list(v) if isinstance(v, list) else v for k, v in routes.items()}
        self.reqs = []

    def __call__(self, req, timeout=None):
        self.reqs.append(req)
        key = req.full_url.split("://", 1)[1].split("/", 1)[1].split("?")[0] if "ppomppu" not in req.full_url else "rss"
        r = self.routes[key]
        r = r.pop(0) if isinstance(r, list) else r
        if isinstance(r, Exception):
            raise r
        status, body = r
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "err", {}, None)
        return FakeResp(status, body)


def run(routes, env=None):
    net = FakeNet(routes)
    out = io.StringIO()
    with mock.patch.object(wh, "urlopen", net), mock.patch.object(wh, "sleep", lambda s: None), \
            contextlib.redirect_stdout(out):
        code = wh.main({"WATCH_CRON_TOKEN": TOKEN, "BASE_URL": "https://pickit.test", **(env or {})})
    return code, out.getvalue(), net


def ok_json(d):
    return (200, json.dumps(d).encode())


class HotdealTest(unittest.TestCase):
    def routes(self, **kw):
        r = {"health": (200, b"{}"), "watch/keywords": ok_json({"keywords": ["핑크 필통", "airpods", "모니터"]}),
             "rss": (200, rss(ITEMS)), "watch/alerts": ok_json({"ok": True, "users": 1, "saved": 1})}
        r.update(kw)
        return r

    def test_full_flow(self):
        code, log, net = run(self.routes())
        self.assertEqual(code, 0)
        posts = [json.loads(r.data) for r in net.reqs if r.get_method() == "POST"]
        self.assertEqual([p["keyword"] for p in posts], ["핑크 필통", "airpods"])   # 공백·대소문자 정리, 하루 전 글은 뺌
        self.assertEqual(posts[0]["title"], "[롯데온] 핑크 필통 3종 (3,900원/무료)")
        self.assertEqual(posts[0]["link"], ITEMS[0][1])
        self.assertEqual(posts[0]["posted_at"], ITEMS[0][2])
        self.assertEqual(set(posts[0]), {"keyword", "title", "link", "posted_at"})
        for r in net.reqs:
            if "pickit.test/watch" in r.full_url:
                self.assertEqual(r.get_header("X-watch-token"), TOKEN)
            else:
                self.assertIsNone(r.get_header("X-watch-token"))          # 뽐뿌·/health에는 토큰을 안 보냄
        self.assertIn("키워드 3개", log)
        self.assertIn("RSS 글 4개, 새 글 3개, 키워드 맞는 글 2개", log)
        self.assertIn("전송 2개 (새로 저장된 알림 2개)", log)

    def test_log_has_counts_only(self):
        _, log, _ = run(self.routes())
        for secret in (TOKEN, "핑크", "필통", "airpods", "AirPods", "ppomppu.co.kr/zboard", "3,900원"):
            self.assertNotIn(secret, log)

    def test_wake_retry(self):
        code, log, net = run(self.routes(health=[urllib.error.URLError("sleep"), (503, b""), (200, b"{}")]))
        self.assertEqual(code, 0)
        self.assertIn("3번째 시도", log)
        code, log, _ = run(self.routes(health=(503, b"")))
        self.assertEqual(code, 1)
        self.assertIn("Render 서버가 응답하지 않아요", log)

    def test_rss_blocked(self):
        code, log, net = run(self.routes(rss=(403, b"")))
        self.assertEqual(code, 1)
        self.assertIn("::error::", log)
        self.assertIn("403", log)
        self.assertFalse([r for r in net.reqs if r.get_method() == "POST"])
        code, log, _ = run(self.routes(rss=(200, b"<html>blocked</html")))
        self.assertEqual(code, 1)
        self.assertIn("형식을 읽을 수 없어요", log)
        code, log, _ = run(self.routes(rss=urllib.error.URLError("dns")))
        self.assertIn("연결 실패", log)

    def test_token_problems(self):
        code, log, net = run(self.routes(), env={"WATCH_CRON_TOKEN": ""})
        self.assertEqual(code, 1)
        self.assertEqual(net.reqs, [])
        self.assertIn("WATCH_CRON_TOKEN이 없어요", log)
        code, log, _ = run(self.routes(**{"watch/keywords": (401, b"")}))
        self.assertEqual(code, 1)
        self.assertIn("토큰이 맞지 않아요", log)
        code, log, _ = run(self.routes(**{"watch/keywords": (503, b"")}))
        self.assertIn("503", log)

    def test_no_keywords_skips_rss(self):
        code, log, net = run(self.routes(**{"watch/keywords": ok_json({"keywords": []})}))
        self.assertEqual(code, 0)
        self.assertFalse([r for r in net.reqs if "ppomppu" in r.full_url])

    def test_send_retry_and_failure(self):
        code, log, _ = run(self.routes(**{"watch/alerts": [(502, b""), ok_json({"saved": 1}), ok_json({"saved": 0})]}))
        self.assertEqual(code, 0)
        self.assertIn("전송 2개 (새로 저장된 알림 1개)", log)
        code, log, _ = run(self.routes(**{"watch/alerts": (502, b"")}))
        self.assertEqual(code, 1)
        self.assertIn("2개를 보내지 못했어요", log)

    def test_utf8_feed_and_no_date(self):
        items = [("핑크 필통 특가", "https://example.com/1", "")]
        with mock.patch.object(wh, "urlopen", FakeNet({"rss": (200, rss(items, "utf-8"))})):
            got = wh.read_rss("https://www.ppomppu.co.kr/rss.php")
        self.assertEqual(got[0]["title"], "핑크 필통 특가")
        self.assertEqual(len(wh.recent(got, 60, NOW)), 1)                 # 시각을 못 읽으면 포함 (서버가 중복을 거름)

    def test_stdlib_only(self):
        src = (ROOT / "tools/watch_hotdeal.py").read_text(encoding="utf-8")
        mods = {m.split(".")[0] for m in __import__("re").findall(r"^(?:import|from) ([\w.]+)", src, __import__("re").M)}
        self.assertTrue(mods <= set(sys.stdlib_module_names), mods - set(sys.stdlib_module_names))

    def test_workflow(self):
        yml = (ROOT / ".github/workflows/hotdeal-watch.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "7,22,37,52 * * * *"', yml)
        self.assertIn("workflow_dispatch", yml)
        self.assertIn("secrets.WATCH_CRON_TOKEN", yml)
        self.assertIn("python tools/watch_hotdeal.py", yml)

"""관심 상품 핫딜 알림 테스트 (watch.py, /watch/*, ⚡ 알림 도구). Supabase·Gemini는 가짜로 바꾼다.

- n8n용 /watch/keywords·/watch/alerts: X-Watch-Token = WATCH_CRON_TOKEN일 때만, 키워드 목록에 user_id 없음
- 알림 저장: 그 키워드를 등록한 사용자마다, (user_id, link) 중복 무시
- 로그인 사용자용: 내 키워드 목록·추가(최대 5개)·삭제, 내 알림 목록·읽음
- ⚡ add_watch_keyword·remove_watch_keyword·list_watch_keywords (server_tool, 화면에 watch_changed)
"""

import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="pickit-test-"))

import actions  # noqa: E402
import app as server  # noqa: E402
import auth  # noqa: E402
import members  # noqa: E402
import react_graph  # noqa: E402
import watch  # noqa: E402

server.ASYNC_LOG = False
TOKEN = "w" * 40
N8N = {"X-Watch-Token": TOKEN}
GOOD = {"Authorization": "Bearer good-token"}
OTHER = {"Authorization": "Bearer other-token"}
USERS = {"good-token": {"id": "u-good", "email": "u@example.com"},
         "other-token": {"id": "u-other", "email": "o@example.com"}}


def fake_fetch_user(token):
    if token in USERS:
        return USERS[token]
    raise auth.AuthError("로그인이 만료됐어요. 다시 로그인해 주세요.")


class FakeDB:
    """members._request를 흉내 내는 작은 메모리 DB (watch_keywords·watch_alerts)."""

    def __init__(self):
        self.tables = {"watch_keywords": [], "watch_alerts": []}
        self.next_id = 1
        self.calls = []

    @staticmethod
    def _match(row, params):
        for k, v in params.items():
            if k in ("select", "order", "limit", "offset", "on_conflict"):
                continue
            op, _, val = v.partition(".")
            cell = row.get(k)
            if op == "eq" and str(cell) != val:
                return False
            if op == "is" and val == "null" and cell is not None:
                return False
            if op == "in" and str(cell) not in val.strip("()").split(","):
                return False
        return True

    def request(self, method, path, params=None, body=None, extra=None):
        params = dict(params or {})
        self.calls.append((method, path, params, body, extra))
        rows = self.tables[path]
        if method == "GET":
            hit = [r for r in rows if self._match(r, params)]
            if params.get("order", "").endswith(".desc"):
                hit = sorted(hit, key=lambda r: r["id"], reverse=True)
            start = int(params.get("offset", 0))
            hit = hit[start:start + int(params.get("limit", 10 ** 6))]
            total = len([r for r in rows if self._match(r, params)])
            sel = params.get("select", "")
            cols = sel.split(",") if sel else None
            out = [{c: r.get(c) for c in cols} if cols else r for r in hit]
            return {"Content-Range": f"*/{total}"}, json.dumps(out).encode()
        if method == "POST":
            items = body if isinstance(body, list) else [body]
            added = []
            for it in items:
                if path == "watch_alerts" and any(r["user_id"] == it["user_id"] and r["link"] == it["link"] for r in rows):
                    continue   # unique (user_id, link) + ignore-duplicates
                row = {"id": self.next_id, "created_at": f"2026-12-07T00:00:{self.next_id:02d}+00:00", "read_at": None, **it}
                self.next_id += 1
                rows.append(row)
                added.append(row)
            return {}, json.dumps(added).encode()
        if method == "DELETE":
            gone = [r for r in rows if self._match(r, params)]
            self.tables[path] = [r for r in rows if r not in gone]
            return {}, json.dumps(gone).encode()
        if method == "PATCH":
            hit = [r for r in rows if self._match(r, params)]
            for r in hit:
                r.update(body)
            return {}, json.dumps(hit).encode()
        raise AssertionError(method)


class WatchBase(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.client = server.app.test_client()
        for p in (mock.patch.object(members, "_request", side_effect=self.db.request),
                  mock.patch.object(auth, "fetch_user", side_effect=fake_fetch_user),
                  mock.patch.dict(os.environ, {"WATCH_CRON_TOKEN": TOKEN})):
            p.start()
        self.addCleanup(mock.patch.stopall)

    def add(self, kw, headers=GOOD):
        return self.client.post("/watch/my/keywords", json={"keyword": kw}, headers=headers)


class KeywordTest(WatchBase):
    def test_norm_keyword(self):
        self.assertEqual(watch.norm_keyword("  핑크   필통 "), "핑크 필통")
        self.assertEqual(watch.norm_keyword("AirPods"), "airpods")
        for bad in ("", "a", "가" * 31, None):
            with self.assertRaises(watch.WatchError):
                watch.norm_keyword(bad)

    def test_add_list_delete_own_only(self):
        res = self.add("핑크  필통")
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.get_json()["keyword"]["keyword"], "핑크 필통")
        self.assertEqual(self.add("핑크 필통").status_code, 200)            # 이미 있으면 그대로
        self.assertFalse(self.add("핑크 필통").get_json()["added"])
        self.add("에어팟", headers=OTHER)
        mine = self.client.get("/watch/my/keywords", headers=GOOD).get_json()
        self.assertEqual([k["keyword"] for k in mine["keywords"]], ["핑크 필통"])
        self.assertEqual(mine["max"], 5)
        other_id = self.db.tables["watch_keywords"][1]["id"]
        self.assertEqual(self.client.delete(f"/watch/my/keywords/{other_id}", headers=GOOD).status_code, 404)   # 남의 것
        my_id = mine["keywords"][0]["id"]
        self.assertEqual(self.client.delete(f"/watch/my/keywords/{my_id}", headers=GOOD).status_code, 200)
        self.assertEqual(self.client.get("/watch/my/keywords", headers=GOOD).get_json()["keywords"], [])
        self.assertEqual(len(self.db.tables["watch_keywords"]), 1)              # 다른 사람 것은 남음

    def test_max_five(self):
        for kw in ("필통", "에어팟", "키보드", "마우스", "모니터"):
            self.assertEqual(self.add(kw).status_code, 201)
        res = self.add("텀블러")
        self.assertEqual(res.status_code, 400)
        self.assertIn("최대 5개", res.get_json()["error"])

    def test_login_required(self):
        self.assertEqual(self.client.get("/watch/my/keywords").status_code, 401)
        self.assertEqual(self.client.get("/watch/my/alerts").status_code, 401)
        self.assertEqual(self.add("필통", headers={}).status_code, 401)
        self.assertEqual(self.client.get("/watch/my/alerts", headers={**GOOD, "Origin": "https://evil.example"}).status_code, 403)

    def test_bad_keyword_and_db_down(self):
        self.assertEqual(self.add("a").status_code, 400)
        with mock.patch.object(members, "_request", side_effect=members.MemberError("down")):
            self.assertEqual(self.client.get("/watch/my/keywords", headers=GOOD).status_code, 503)


class N8nTest(WatchBase):
    ALERT = {"keyword": "핑크 필통", "title": "[쿠팡] 핑크 필통 3,900원 (무료)", "link": "https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no=1",
             "posted_at": "Mon, 07 Dec 2026 09:30:00 +0900"}

    def test_token_required(self):
        self.assertEqual(self.client.get("/watch/keywords").status_code, 401)
        self.assertEqual(self.client.get("/watch/keywords", headers={"X-Watch-Token": "x" * 40}).status_code, 401)
        self.assertEqual(self.client.post("/watch/alerts", json=self.ALERT, headers=GOOD).status_code, 401)   # 로그인 토큰으로는 안 됨
        with mock.patch.dict(os.environ, {"WATCH_CRON_TOKEN": "short"}):
            self.assertEqual(self.client.get("/watch/keywords", headers={"X-Watch-Token": "short"}).status_code, 503)
        with mock.patch.dict(os.environ, {"WATCH_CRON_TOKEN": ""}):
            self.assertEqual(self.client.get("/watch/keywords", headers={"X-Watch-Token": ""}).status_code, 503)

    def test_keywords_unique_without_user(self):
        self.add("핑크 필통")
        self.add("핑크 필통", headers=OTHER)
        self.add("에어팟", headers=OTHER)
        res = self.client.get("/watch/keywords", headers=N8N)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json(), {"keywords": ["에어팟", "핑크 필통"]})
        self.assertNotIn("u-good", res.get_data(as_text=True))
        reads = [c for c in self.db.calls if c[0] == "GET" and c[1] == "watch_keywords" and "user_id" not in c[2]]
        self.assertTrue(reads and all(c[2]["select"] == "keyword" for c in reads))   # user_id는 읽지도 않음

    def test_alert_saved_per_user_once(self):
        self.add("핑크 필통")
        self.add("핑크 필통", headers=OTHER)
        self.add("에어팟", headers=OTHER)
        res = self.client.post("/watch/alerts", json={**self.ALERT, "keyword": " 핑크  필통 "}, headers=N8N)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json(), {"ok": True, "users": 2, "saved": 2})
        again = self.client.post("/watch/alerts", json=self.ALERT, headers=N8N).get_json()
        self.assertEqual(again["saved"], 0)                                     # 같은 글은 한 번만
        rows = self.db.tables["watch_alerts"]
        self.assertEqual(sorted(r["user_id"] for r in rows), ["u-good", "u-other"])
        self.assertEqual(rows[0]["posted_at"], "2026-12-07T00:30:00+00:00")     # RSS pubDate → UTC
        post = [c for c in self.db.calls if c[0] == "POST" and c[1] == "watch_alerts"][0]
        self.assertEqual(post[2]["on_conflict"], "user_id,link")
        self.assertIn("ignore-duplicates", post[4]["Prefer"])
        none = self.client.post("/watch/alerts", json={**self.ALERT, "keyword": "아무도없음"}, headers=N8N).get_json()
        self.assertEqual(none, {"ok": True, "users": 0, "saved": 0})

    def test_alert_validation(self):
        for bad in ({**self.ALERT, "link": "javascript:alert(1)"}, {**self.ALERT, "title": " "},
                    {**self.ALERT, "keyword": ""}, ["x"]):
            self.assertEqual(self.client.post("/watch/alerts", json=bad, headers=N8N).status_code, 400, bad)
        self.assertIsNone(watch.parse_posted("어제"))
        self.assertEqual(watch.parse_posted("2026-12-07T09:30:00+09:00"), "2026-12-07T00:30:00+00:00")


class AlertListTest(WatchBase):
    def setUp(self):
        super().setUp()
        self.add("필통")
        for i in range(3):
            self.client.post("/watch/alerts", headers=N8N, json={
                "keyword": "필통", "title": f"필통 핫딜 {i}", "link": f"https://ppomppu.co.kr/{i}", "posted_at": ""})

    def test_list_and_read(self):
        d = self.client.get("/watch/my/alerts", headers=GOOD).get_json()
        self.assertEqual(d["unread"], 3)
        self.assertEqual([a["title"] for a in d["alerts"]], ["필통 핫딜 2", "필통 핫딜 1", "필통 핫딜 0"])   # 최신순
        self.assertEqual(self.client.get("/watch/my/alerts", headers=OTHER).get_json(), {"alerts": [], "unread": 0})
        first = d["alerts"][0]["id"]
        r = self.client.post("/watch/my/alerts/read", json={"ids": [first]}, headers=GOOD).get_json()
        self.assertEqual(r["updated"], 1)
        self.assertEqual(self.client.get("/watch/my/alerts", headers=GOOD).get_json()["unread"], 2)
        self.assertEqual(self.client.post("/watch/my/alerts/read", json={"ids": [first]}, headers=OTHER).get_json()["updated"], 0)
        self.assertEqual(self.client.post("/watch/my/alerts/read", json={}, headers=GOOD).get_json()["updated"], 2)
        self.assertEqual(self.client.get("/watch/my/alerts", headers=GOOD).get_json()["unread"], 0)

    def test_read_bad_ids(self):
        for ids in ("1", ["a"], [True], list(range(101))):
            self.assertEqual(self.client.post("/watch/my/alerts/read", json={"ids": ids}, headers=GOOD).status_code, 400)


# ---------- ⚡ 알림 도구 ----------

def call(name, args=None):
    return {"type": "call", "name": name, "args": args or {}, "signature": None}


def text(t):
    return {"type": "text", "text": t}


class FakeLLM:
    def __init__(self, *outs):
        self.outs = list(outs)
        self.seen = []

    def __call__(self, system, contents, tools, timeout, usage=None):
        self.seen.append([dict(c) for c in contents])
        return self.outs.pop(0)


class WatchToolTest(WatchBase):
    def run_cmd(self, *outs, user="u-good"):
        llm = FakeLLM(*outs)
        with mock.patch.object(react_graph, "llm", llm):
            out = react_graph.run(react_graph.initial_state("핑크 필통 알림 걸어줘", user, [], [], "", [], [], 5), "t-watch")
        react_graph.forget("t-watch")
        return out, llm

    def last_response(self, llm):
        return llm.seen[-1][-1]["parts"][0]["functionResponse"]["response"]

    def test_tools_registered(self):
        for name in ("add_watch_keyword", "remove_watch_keyword", "list_watch_keywords"):
            self.assertIn(name, actions.TOOLS)
            self.assertTrue(actions.TOOLS[name][2])                    # 로그인 필요
            self.assertIn(name, react_graph.SERVER_TOOLS)
        self.assertIn("add_watch_keyword", actions.SYSTEM)
        _, why = actions.check_call("add_watch_keyword", {"keyword": "필통"}, None)
        self.assertEqual(why, "알림 기능은 로그인이 필요해요.")
        _, why = actions.check_call("add_watch_keyword", {}, "u-good")
        self.assertIn("keyword", why)

    def test_add_then_answer(self):
        out, llm = self.run_cmd(call("add_watch_keyword", {"keyword": "핑크 필통"}), text("핑크 필통 알림을 걸었어요."))
        self.assertEqual(out["type"], "text")
        self.assertEqual(out["effects"], ["watch_changed"])            # 화면이 🔔 키워드를 다시 읽음
        self.assertEqual(out["tools"], ["add_watch_keyword"])
        self.assertEqual(self.last_response(llm)["keywords"], ["핑크 필통"])
        self.assertEqual([r["user_id"] for r in self.db.tables["watch_keywords"]], ["u-good"])

    def test_already_and_limit(self):
        watch.add_keyword("u-good", "핑크 필통")
        out, llm = self.run_cmd(call("add_watch_keyword", {"keyword": "핑크 필통"}), text("이미 걸려 있어요."))
        self.assertTrue(self.last_response(llm)["already"])
        self.assertEqual(out["effects"], [])
        self.assertEqual(out["tools"], [])                             # 실행 0회
        for kw in ("에어팟", "키보드", "마우스", "모니터"):
            watch.add_keyword("u-good", kw)
        out, llm = self.run_cmd(call("add_watch_keyword", {"keyword": "텀블러"}), text("최대 5개예요."))
        self.assertIn("최대 5개", self.last_response(llm)["error"])

    def test_remove_and_list(self):
        watch.add_keyword("u-good", "필통")
        out, llm = self.run_cmd(call("list_watch_keywords"), call("remove_watch_keyword", {"keyword": "필통"}), text("지웠어요."))
        self.assertEqual(llm.seen[1][-1]["parts"][0]["functionResponse"]["response"]["keywords"], ["필통"])
        self.assertEqual(self.last_response(llm)["keywords"], [])
        self.assertEqual(out["effects"], ["watch_changed"])
        out, llm = self.run_cmd(call("remove_watch_keyword", {"keyword": "필통"}), text("없어요."))
        self.assertIn("없어요", self.last_response(llm)["error"])

    def test_db_down_is_error_not_crash(self):
        with mock.patch.object(members, "_request", side_effect=members.MemberError("down")):
            out, llm = self.run_cmd(call("list_watch_keywords"), text("지금은 확인할 수 없어요."))
        self.assertIn("error", self.last_response(llm))
        self.assertEqual(out["type"], "text")


class ScreenTest(unittest.TestCase):
    """화면(index.html)에 들어간 것 (브라우저 없이 글자로만 확인)."""

    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "index.html").read_text(encoding="utf-8")

    def test_bell_and_sheet(self):
        for s in ('id="bellBtn"', 'id="bellCount"', 'id="watchSheet"', 'id="watchKwForm"', "/watch/my/alerts/read",
                  "Pickit으로 비교하기", "글 보기", '"watch_changed"'):
            self.assertIn(s, self.html)

    def test_compare_fills_only(self):
        i = self.html.index('const fill = e.target.closest("[data-fill]")')
        block = self.html[i:i + 600]
        self.assertIn('$("q").value', block)
        self.assertNotIn("requestSubmit", block)
        self.assertNotIn("doSearch", block)
        self.assertNotIn('$("f").submit', block)
        self.assertIn("dealQuery(a.title)", block)                     # 제목을 규칙으로 정리해서 채움
        self.assertIn('$("c").value = deal.condition', block)
        self.assertIn("뽐뿌 핫딜가", block)

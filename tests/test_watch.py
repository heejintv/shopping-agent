"""관심 상품 핫딜 알림 테스트 (watch.py, /watch/*, ⚡ 알림 도구). Supabase·Gemini는 가짜로 바꾼다.

- n8n용 /watch/keywords·/watch/alerts: X-Watch-Token = WATCH_CRON_TOKEN일 때만, 키워드 목록에 user_id 없음
- 알림 저장: 그 키워드를 등록한 사용자마다, (user_id, link) 중복 무시
- 로그인 사용자용: 내 키워드 목록·추가(최대 5개)·삭제, 내 알림 목록·읽음
- ⚡ add_watch_keyword·remove_watch_keyword·list_watch_keywords (server_tool, 화면에 watch_changed)
"""

import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # noqa: E401,E702  tests/ (안전장치 찾기)
import _no_external  # noqa: E402,F401  실제 Gemini·Claude·Supabase 호출 차단: 다른 import보다 먼저

import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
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
watch_too_old = watch.too_old   # 진짜 함수 (시계 고정 테스트용)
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
            if op == "not" and val == "is.null" and cell is None:
                return False
            if op == "lt" and (cell is None or not datetime.fromisoformat(cell) < datetime.fromisoformat(val)):
                return False
        return True

    no_query_col = False   # True면 search_query 칸이 없는 DB (SQL 실행 전)

    def request(self, method, path, params=None, body=None, extra=None):
        params = dict(params or {})
        self.calls.append((method, path, params, body, extra))
        rows_in = body if isinstance(body, list) else [body] if isinstance(body, dict) else []
        if self.no_query_col and ("search_query" in params.get("select", "") or any("search_query" in r for r in rows_in)):
            raise members.MemberError(f"Supabase {path} 400", 400)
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
                row = {"id": self.next_id, "created_at": f"2026-12-07T00:00:{self.next_id:02d}+00:00", "read_at": None, "deleted_at": None, **it}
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
                  mock.patch.dict(os.environ, {"WATCH_CRON_TOKEN": TOKEN}),
                  mock.patch.object(watch, "gemini_text", side_effect=watch.gemini.EngineError("가짜: Gemini 꺼짐", 503))):
            p.start()
        watch._query_cache.clear()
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
             "posted_at": format_datetime(datetime(2026, 12, 7, 9, 30, tzinfo=timezone(timedelta(hours=9))))}

    def setUp(self):
        super().setUp()
        # 7일보다 오래된 글은 안 받으니, 시험용 글이 "오늘" 올라온 것으로 보이게 시계를 고정
        p = mock.patch.object(watch, "too_old", side_effect=lambda posted, now=None: watch_too_old(
            posted, datetime(2026, 12, 8, tzinfo=timezone.utc)))
        p.start()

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
        self.assertEqual(res.get_json(), {"ok": True, "users": 2, "saved": 2, "purged": 0, "query": False})
        again = self.client.post("/watch/alerts", json=self.ALERT, headers=N8N).get_json()
        self.assertEqual(again["saved"], 0)                                     # 같은 글은 한 번만
        rows = self.db.tables["watch_alerts"]
        self.assertEqual(sorted(r["user_id"] for r in rows), ["u-good", "u-other"])
        self.assertEqual(rows[0]["posted_at"], "2026-12-07T00:30:00+00:00")     # RSS pubDate → UTC
        post = [c for c in self.db.calls if c[0] == "POST" and c[1] == "watch_alerts"][0]
        self.assertEqual(post[2]["on_conflict"], "user_id,link")
        self.assertIn("ignore-duplicates", post[4]["Prefer"])
        none = self.client.post("/watch/alerts", json={**self.ALERT, "keyword": "아무도없음"}, headers=N8N).get_json()
        self.assertEqual(none, {"ok": True, "users": 0, "saved": 0, "purged": 0})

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
        block = self.html[i:i + 1200]
        self.assertIn('$("q").value', block)
        self.assertNotIn("requestSubmit", block)
        self.assertNotIn("doSearch", block)
        self.assertNotIn('$("f").submit', block)
        self.assertIn("dealQuery(a.title)", block)                     # 제목을 규칙으로 정리해서 채움
        self.assertIn('$("c").value = "";', block)                       # 조건 칸은 비움
        self.assertIn("dealShort(a.title)", block)                       # Gemini를 못 쓰면 앞 2단어
        self.assertIn("뽐뿌 핫딜가", block)


# ---------- 알림 정리 (삭제·30일 자동 정리·다시 안 생김) ----------

class DeleteTest(WatchBase):
    def setUp(self):
        super().setUp()
        self.add("필통")
        self.add("필통", headers=OTHER)
        self.add("에어팟")
        for i, kw in enumerate(["필통", "필통", "에어팟"]):
            self.post(kw, i)

    def post(self, kw, i):
        return self.client.post("/watch/alerts", headers=N8N, json={
            "keyword": kw, "title": f"{kw} 핫딜 {i}", "link": f"https://ppomppu.co.kr/{i}", "posted_at": ""}).get_json()

    def mine(self, headers=GOOD):
        return self.client.get("/watch/my/alerts", headers=headers).get_json()

    def test_delete_one_own_only(self):
        d = self.mine()
        target = d["alerts"][0]["id"]
        theirs = [r["id"] for r in self.db.tables["watch_alerts"] if r["user_id"] == "u-other"][0]
        self.assertEqual(self.client.delete(f"/watch/my/alerts/{theirs}", headers=GOOD).status_code, 404)   # 남의 알림
        self.assertEqual(self.client.delete(f"/watch/my/alerts/{target}", headers=GOOD).status_code, 200)
        after = self.mine()
        self.assertNotIn(target, [a["id"] for a in after["alerts"]])
        self.assertEqual(after["unread"], d["unread"] - 1)
        self.assertEqual(self.client.delete(f"/watch/my/alerts/{target}", headers=GOOD).status_code, 404)   # 이미 지움
        self.assertEqual(len(self.mine(OTHER)["alerts"]), 2)
        self.assertEqual(self.client.delete(f"/watch/my/alerts/{target}").status_code, 401)

    def test_deleted_alert_not_recreated(self):
        target = [a for a in self.mine()["alerts"] if a["link"].endswith("/0")][0]["id"]
        self.client.delete(f"/watch/my/alerts/{target}", headers=GOOD)
        again = self.post("필통", 0)                                       # 같은 글이 RSS에 다시 나옴
        self.assertEqual(again["saved"], 0)
        self.assertNotIn("/0", " ".join(a["link"] for a in self.mine()["alerts"]))
        self.assertEqual(len(self.db.tables["watch_alerts"]), 5)            # 지운 기록(행)은 남아 있음

    def test_delete_read(self):
        ids = [a["id"] for a in self.mine()["alerts"]]
        self.client.post("/watch/my/alerts/read", json={"ids": ids[:2]}, headers=GOOD)
        self.client.post("/watch/my/alerts/read", json={}, headers=OTHER)
        r = self.client.post("/watch/my/alerts/delete-read", json={}, headers=GOOD).get_json()
        self.assertEqual(r["removed"], 2)
        d = self.mine()
        self.assertEqual([a["id"] for a in d["alerts"]], ids[2:])            # 안 읽은 것만 남음
        self.assertEqual(d["unread"], 1)
        self.assertEqual(len(self.mine(OTHER)["alerts"]), 2)                # 다른 사람 읽은 알림은 그대로

    def test_keyword_delete_with_or_without_alerts(self):
        kws = {k["keyword"]: k["id"] for k in self.client.get("/watch/my/keywords", headers=GOOD).get_json()["keywords"]}
        c = self.client.get(f"/watch/my/keywords/{kws['필통']}/alerts", headers=GOOD).get_json()
        self.assertEqual(c, {"keyword": "필통", "count": 2})
        other_kw = [r["id"] for r in self.db.tables["watch_keywords"] if r["user_id"] == "u-other"][0]
        self.assertEqual(self.client.get(f"/watch/my/keywords/{other_kw}/alerts", headers=GOOD).status_code, 404)
        r = self.client.delete(f"/watch/my/keywords/{kws['필통']}?with_alerts=1", headers=GOOD).get_json()
        self.assertEqual((r["removed"], r["alerts_removed"]), (1, 2))
        self.assertEqual([a["keyword"] for a in self.mine()["alerts"]], ["에어팟"])
        self.assertEqual(len(self.mine(OTHER)["alerts"]), 2)                # 같은 키워드라도 남의 알림은 그대로
        r = self.client.delete(f"/watch/my/keywords/{kws['에어팟']}", headers=GOOD).get_json()   # [알림은 남기기]
        self.assertEqual(r["alerts_removed"], 0)
        self.assertEqual(len(self.mine()["alerts"]), 1)

    def test_purge_after_30_days(self):
        now = datetime.now(timezone.utc)
        rows = self.db.tables["watch_alerts"]
        rows[0]["read_at"] = (now - timedelta(days=31)).isoformat()         # 읽은 지 31일 → 삭제
        rows[1]["read_at"] = (now - timedelta(days=29)).isoformat()         # 29일 → 남김
        rows[2]["deleted_at"] = (now - timedelta(days=31)).isoformat()      # 지운 지 31일 → 삭제
        r = self.client.post("/watch/alerts", headers=N8N, json={
            "keyword": "필통", "title": "새 글", "link": "https://ppomppu.co.kr/new", "posted_at": ""}).get_json()
        self.assertEqual(r["purged"], 2)
        left = sorted((x["user_id"], x["link"].rsplit("/", 1)[1]) for x in self.db.tables["watch_alerts"])
        self.assertEqual(left, [("u-good", "2"), ("u-good", "new"), ("u-other", "0"), ("u-other", "1"), ("u-other", "new")])

    def test_old_post_rejected(self):
        old = format_datetime(datetime.now(timezone.utc) - timedelta(days=watch.MAX_POST_AGE_DAYS + 1))
        r = self.client.post("/watch/alerts", headers=N8N, json={
            "keyword": "필통", "title": "옛날 글", "link": "https://ppomppu.co.kr/old", "posted_at": old}).get_json()
        self.assertEqual((r["saved"], r["old"]), (0, True))
        self.assertLess(watch.MAX_POST_AGE_DAYS, watch.PURGE_DAYS)         # 실제로 지운 뒤에도 다시 안 생기게

    def test_read_ignores_deleted(self):
        target = self.mine()["alerts"][0]["id"]
        self.client.delete(f"/watch/my/alerts/{target}", headers=GOOD)
        r = self.client.post("/watch/my/alerts/read", json={}, headers=GOOD).get_json()
        self.assertEqual(r["updated"], 2)

    def test_tool_remove_keeps_alerts(self):
        llm = FakeLLM(call("remove_watch_keyword", {"keyword": "필통"}), text("지웠어요."))
        with mock.patch.object(react_graph, "llm", llm):
            react_graph.run(react_graph.initial_state("필통 알림 꺼줘", "u-good", [], [], "", [], [], 5), "t-del")
        react_graph.forget("t-del")
        self.assertEqual(len(self.mine()["alerts"]), 3)

    def test_screen(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        for s in ("이 키워드 알림 ${d.count}개도 지울까요?", "같이 지우기", "알림은 남기기", "읽은 알림 지우기",
                  "/watch/my/alerts/delete-read", "data-del=", "?with_alerts=1"):
            self.assertIn(s, html)


# ---------- [Pickit으로 비교하기] 검색어 (Gemini는 가짜) ----------

EXAMPLES = {   # 실제 뽐뿌 제목 → 가짜 Gemini 답
    "[롯데온] 그린비아 영양케어 구수한맛 200ml 24팩 (24,500원/무료)": "그린비아 영양케어",
    "[롯데온] 밀레 남성 하펜 긴팔 집업 티셔츠 MUVFT421 (30,130원/무료)": "밀레 집업 티셔츠",
    "[롯데온] 학가산김치 7kg (33,750원/무료)": "학가산 김치",
}


class QueryBase(WatchBase):
    def setUp(self):
        super().setUp()
        watch._query_cache.clear()
        self.calls = []

        def fake_gemini(system, prompt, timeout, usage=None, json_mode=False):
            self.calls.append(prompt)
            if self.broken:
                raise watch.gemini.EngineError("Gemini 위치 차단", 400)
            title = prompt.removeprefix("제목: ")
            return json.dumps({"query": self.answer or EXAMPLES[title]}, ensure_ascii=False)

        self.broken, self.answer = self.BROKEN_AT_SAVE, None
        mock.patch.object(watch, "gemini_text", side_effect=fake_gemini).start()
        self.add("김치")
        self.add("김치", headers=OTHER)
        for i, title in enumerate(EXAMPLES):
            self.client.post("/watch/alerts", headers=N8N, json={"keyword": "김치", "title": title,
                                                                 "link": f"https://ppomppu.co.kr/{i}", "posted_at": ""})
        self.broken = False
        self.calls.clear()

    BROKEN_AT_SAVE = True   # 저장할 때 Gemini 실패 → 버튼을 누를 때 불러오는 경로

    def ids(self, headers=GOOD):
        return {a["title"]: a["id"] for a in self.client.get("/watch/my/alerts", headers=headers).get_json()["alerts"]}

    def ask(self, alert_id, headers=GOOD):
        return self.client.post(f"/watch/my/alerts/{alert_id}/query", json={}, headers=headers)


class QueryTest(QueryBase):
    """저장할 때 Gemini가 실패한 알림: 버튼을 누를 때 불러옴 (뽑은 검색어는 그 알림에 저장)."""

    def test_three_examples(self):
        ids = self.ids()
        for title, want in EXAMPLES.items():
            self.assertEqual(self.ask(ids[title]).get_json(), {"query": want, "cached": False}, title)
        self.assertIn("브랜드 + 상품 종류", watch.QUERY_SYSTEM)
        self.assertIn("맛·색상·용량·수량·모델 코드·쇼핑몰 이름·가격", watch.QUERY_SYSTEM)

    def test_same_title_cached(self):
        title = next(iter(EXAMPLES))
        self.ask(self.ids()[title])
        self.assertEqual(self.ask(self.ids()[title]).get_json(), {"query": "그린비아 영양케어", "cached": True})
        self.assertEqual(self.ask(self.ids(OTHER)[title], headers=OTHER).get_json()["cached"], True)   # 다른 사람 같은 제목도
        self.assertEqual(len(self.calls), 1)                                   # Gemini는 한 번만

    def test_failure_returns_null_and_not_cached(self):
        title = next(iter(EXAMPLES))
        self.broken = True
        self.assertEqual(self.ask(self.ids()[title]).get_json(), {"query": None, "cached": False})
        self.broken = False
        self.assertEqual(self.ask(self.ids()[title]).get_json()["query"], "그린비아 영양케어")   # 실패는 기억 안 함
        self.assertEqual(len(self.calls), 2)

    def test_ask_saves_to_alert(self):
        title = list(EXAMPLES)[2]
        alert_id = self.ids()[title]
        self.ask(alert_id)
        row = [r for r in self.db.tables["watch_alerts"] if r["id"] == alert_id][0]
        self.assertEqual(row["search_query"], "학가산 김치")                 # 다음부터는 목록에 같이 옴

    def test_bad_answers_rejected(self):
        ids = list(self.ids().values())
        for bad in ("그린비아 영양케어 구수한맛 200ml 24팩", "[롯데온] 그린비아", "24,500원", "", "https://x.com",
                    "가 나 다 라 마"):
            watch._query_cache.clear()
            self.answer = bad or " "
            self.assertIsNone(self.ask(ids[0]).get_json()["query"], bad)
        self.assertEqual(watch.clean_query(" '학가산 김치' "), "학가산 김치")

    def test_own_alert_only(self):
        ids = self.ids()
        theirs = self.ids(OTHER)
        self.assertEqual(self.ask(next(iter(theirs.values()))).status_code, 404)   # 남의 알림 id로는 못 씀
        self.assertEqual(self.ask(next(iter(ids.values())), headers={}).status_code, 401)
        self.client.delete(f"/watch/my/alerts/{next(iter(ids.values()))}", headers=GOOD)
        self.assertEqual(self.ask(next(iter(ids.values()))).status_code, 404)       # 지운 알림
        self.assertEqual(self.calls, [])


class DealFillScreenTest(unittest.TestCase):
    """[Pickit으로 비교하기]: 최종 검색어를 한 번만 넣음 (기다리는 동안 비우고 잠금, 사용자가 손대면 덮어쓰지 않음)."""

    @classmethod
    def setUpClass(cls):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        i = html.index('const fill = e.target.closest("[data-fill]")')
        cls.block = html[i:html.index('$("q").addEventListener("input"', i)]

    def test_no_fallback_first(self):
        self.assertNotIn("|| fallback", self.block)                        # 앞 2단어를 먼저 넣지 않음
        self.assertEqual(self.block.count('$("q").value = query'), 1)      # 넣는 곳은 show() 한 곳
        self.assertIn("dealQueryWithin(() => fetchDealQuery(a), fallback, DEAL_WAIT_MS)", self.block)
        self.assertIn("const DEAL_WAIT_MS = 10000;", self.block)          # 중계로 8초쯤 걸려서 10초

    def test_wait_state(self):
        for s in ('q.value = "";', 'q.placeholder = "검색어 정리 중…";', "q.readOnly = true;", '$("btn").disabled = true;',
                  '$("btn").disabled = dealWait.btnWas;', "q.readOnly = false;"):
            self.assertIn(s, self.block)
        self.assertNotIn("q.disabled", self.block)                          # disabled면 클릭·입력 이벤트가 안 옴

    def test_cached_skips_wait(self):
        i = self.block.index("if (dealQueries.has(a.title)) return show(")
        self.assertLess(i, self.block.index("startDealWait()"))
        self.assertLess(self.block.index("if (a.search_query) dealQueries.set(a.title, a.search_query)"), i)   # 미리 만든 검색어

    def test_placeholder_animation_pauses(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        anim = html[html.index("(function typePlaceholder()"):]
        anim = anim[:anim.index("})();")]
        self.assertIn("if (dealWait) return setTimeout(step, 300);", anim)   # 0.1초마다 덮어쓰던 원인
        self.assertIn("if (dealWait) return;", anim)                         # 움직임 줄이기 모드도

    def test_user_takes_over(self):
        self.assertIn('$("q").addEventListener("pointerdown", cancelDealWait);', self.block)
        self.assertIn('$("q").addEventListener("keydown", cancelDealWait);', self.block)
        self.assertIn("if (dealWait !== wait) return;", self.block)       # 잠금을 푼 뒤 온 결과로 덮어쓰지 않음

    def test_price_with_final_query(self):
        show = self.block[self.block.index("const show = query =>"):self.block.index("if (dealQueries.has(a.title))")]
        self.assertIn("뽐뿌 핫딜가", show)
        before = self.block[:self.block.index("const show = query =>")]
        self.assertIn('$("dealHint").hidden = true;', before)              # 기다리는 동안은 숨김



class PrecomputeTest(QueryBase):
    """알림을 저장할 때 검색어를 미리 만들어 watch_alerts.search_query에 저장."""
    BROKEN_AT_SAVE = False

    def test_saved_with_alert(self):
        rows = self.db.tables["watch_alerts"]
        self.assertEqual(len(rows), 6)                                         # 3개 글 × 2명
        for r in rows:
            self.assertEqual(r["search_query"], EXAMPLES[r["title"]])
        alerts = self.client.get("/watch/my/alerts", headers=GOOD).get_json()["alerts"]
        self.assertEqual({a["title"]: a["search_query"] for a in alerts}, EXAMPLES)   # 화면이 바로 씀
        self.assertEqual(self.ask(alerts[0]["id"]).get_json()["cached"], True)
        self.assertEqual(self.calls, [])                                       # 버튼을 눌러도 Gemini 안 부름

    def test_gemini_once_per_title_and_skip_duplicates(self):
        watch._query_cache.clear()
        title = next(iter(EXAMPLES))
        self.client.post("/watch/alerts", headers=N8N, json={"keyword": "김치", "title": title,
                                                             "link": "https://ppomppu.co.kr/0", "posted_at": ""})
        self.assertEqual(self.calls, [])                                       # 모두 이미 받은 글이면 Gemini 안 부름

    def test_timeout_and_prompt(self):
        self.assertEqual(watch.QUERY_TIMEOUT, 15)                              # Apps Script 중계가 8초쯤 걸림
        self.assertIn("원산지·지역 수식어", watch.QUERY_SYSTEM)
        self.assertIn("총각김치", watch.QUERY_SYSTEM)

    def test_without_column_before_sql(self):
        self.db.no_query_col = True
        watch._query_cache.clear()
        self.add("총각김치")
        self.answer = "전라도식 총각김치"
        r = self.client.post("/watch/alerts", headers=N8N, json={"keyword": "총각김치", "title": "[네이버] 국내산 전라도식 총각김치 2kg (9,400원/무료)",
                                                                 "link": "https://ppomppu.co.kr/kimchi", "posted_at": ""})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["saved"], 1)                             # 칸이 없어도 알림은 저장
        d = self.client.get("/watch/my/alerts", headers=GOOD).get_json()
        self.assertTrue(d["alerts"])                                           # 목록도 그대로
        kimchi = [a for a in d["alerts"] if "총각김치" in a["title"]][0]
        self.assertEqual(self.ask(kimchi["id"]).status_code, 200)

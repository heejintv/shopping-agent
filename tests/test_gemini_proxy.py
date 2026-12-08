"""Gemini 중계(Apps Script) 호출, 위치 차단 분류, /admin/gemini-check 테스트. 네트워크는 가짜로 바꾼다.

실행: python -m unittest discover -s tests -v
"""

import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # noqa: E401,E702  tests/ (안전장치 찾기)
import _no_external  # noqa: E402,F401  실제 Gemini·Claude·Supabase 호출 차단: 다른 import보다 먼저

import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="pickit-test-"))

try:
    import httpx  # noqa: F401
    from google.genai import errors  # noqa: F401
    HAS_GENAI = True
except ImportError:
    HAS_GENAI = False

import app as server  # noqa: E402
import auth  # noqa: E402
import claude_errors  # noqa: E402
import daily_report  # noqa: E402
import gemini  # noqa: E402
import members  # noqa: E402
from gemini import EngineError  # noqa: E402

server.ASYNC_LOG = False
PROXY_ENV = {"GEMINI_PROXY_URL": "https://script.google.com/macros/s/x/exec", "GEMINI_PROXY_SECRET": "proxy-secret-123"}
LOCATION = {"error": {"code": 400, "message": "User location is not supported for the API use.",
                      "status": "FAILED_PRECONDITION"}}


def text_body(text, tokens=10):
    return {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": "STOP"}],
            "usageMetadata": {"totalTokenCount": tokens}}


class FakeResp:
    def __init__(self, data, status_code=200):
        self.data, self.status_code = data, status_code
        self.headers = {"content-type": "application/json; charset=utf-8"}
        self.history, self.text = [], data if isinstance(data, str) else json.dumps(data)

    def json(self):
        if isinstance(self.data, str):
            raise ValueError("not json")
        return self.data


@unittest.skipUnless(HAS_GENAI, "google-genai 없음")
class ProxyCallTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, PROXY_ENV)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("GEMINI_API_KEY", None)   # 중계 모드에서는 키가 서버에 없어도 됨
        self.sent = []

    def proxy(self, *replies):
        replies = list(replies)

        def fake_post(url, json=None, timeout=None, follow_redirects=False):
            self.sent.append({"url": url, "json": json, "follow": follow_redirects})
            r = replies.pop(0)
            return r if isinstance(r, FakeResp) else FakeResp({"status": 200, "body": r})
        return mock.patch("httpx.post", side_effect=fake_post)

    def test_mode(self):
        self.assertEqual(gemini.mode(), "proxy")
        with mock.patch.dict(os.environ, {"GEMINI_PROXY_URL": ""}):
            self.assertEqual(gemini.mode(), "direct")

    def test_chat_json_mode_and_tokens(self):
        usage = {}
        with self.proxy(text_body('{"a": 1}', 42)):
            text = gemini.chat_gemini("시스템", "질문", 5, usage, json_mode=True)
        self.assertEqual(text, '{"a": 1}')
        self.assertEqual(usage["tokens"], 42)
        sent = self.sent[0]
        self.assertTrue(sent["follow"])   # Apps Script 302를 따라감
        self.assertEqual(sent["json"]["secret"], "proxy-secret-123")
        self.assertEqual(sent["json"]["model"], gemini.model_name())
        req = sent["json"]["request"]
        self.assertEqual(req["contents"], [{"role": "user", "parts": [{"text": "질문"}]}])
        self.assertEqual(req["systemInstruction"], {"parts": [{"text": "시스템"}]})
        self.assertEqual(req["generationConfig"], {"temperature": 0.4, "responseMimeType": "application/json"})

    def test_search_tools(self):
        schema = {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]}
        with self.proxy(text_body('```json\n{"x": "값"}\n```', 7)):
            data = gemini.call_gemini("찾아줘", schema, 5)
        self.assertEqual(data["x"], "값")
        self.assertEqual(data["tokens"], 7)
        self.assertEqual(self.sent[0]["json"]["request"]["tools"], [{"googleSearch": {}}, {"urlContext": {}}])

    def test_function_call_roundtrip(self):
        sig = base64.b64encode(b"\x01\x02sig").decode()
        reply = {"candidates": [{"content": {"role": "model", "parts": [
            {"functionCall": {"name": "add_favorite", "args": {"id": "p1"}}, "thoughtSignature": sig}]}}],
            "usageMetadata": {"totalTokenCount": 5}}
        tools = {"add_favorite": ("찜하기", {"type": "object", "properties": {"id": {"type": "string"}}}),
                 "logout": ("로그아웃", None)}
        contents = [{"role": "user", "parts": [{"text": "찜해줘"}]},
                    {"role": "model", "parts": [{"functionCall": {"name": "find", "args": {}}, "thoughtSignature": sig}]},
                    {"role": "user", "parts": [{"functionResponse": {"name": "find", "response": {"ok": True}}}]}]
        usage = {}
        with self.proxy(reply):
            out = gemini.step_call("sys", contents, tools, 5, usage)
        self.assertEqual(out, {"type": "call", "name": "add_favorite", "args": {"id": "p1"}, "signature": sig})
        self.assertEqual(usage["tokens"], 5)
        req = self.sent[0]["json"]["request"]
        self.assertEqual(req["contents"][1]["parts"][0]["thoughtSignature"], sig)   # 서명이 그대로 다시 감
        self.assertEqual(req["contents"][2]["parts"][0]["functionResponse"], {"name": "find", "response": {"ok": True}})
        decls = req["tools"][0]["functionDeclarations"]
        self.assertEqual([d["name"] for d in decls], ["add_favorite", "logout"])
        self.assertIn("parametersJsonSchema", decls[0])
        self.assertEqual(req["toolConfig"], {"functionCallingConfig": {"mode": "AUTO"}})
        self.assertNotIn("automaticFunctionCalling", json.dumps(req))

    def test_step_text(self):
        with self.proxy(text_body("완료했어요")):
            out = gemini.step_call("sys", [{"role": "user", "parts": [{"text": "hi"}]}], {"logout": ("x", None)}, 5)
        self.assertEqual(out, {"type": "text", "text": "완료했어요"})

    def test_unknown_fields_ignored(self):
        """Gemini가 SDK가 모르는 필드를 보내도 ValidationError 없이 읽음 (실제로 났던 오류)."""
        body = text_body("OK", 6)
        body["usageMetadata"].update(promptTokensDetails=[{"modality": "TEXT", "tokenCount": 5, "newX": 1}], brandNew=2)
        body["candidates"][0].update(newCandidateField={"a": 1})
        body["candidates"][0]["content"]["parts"][0]["newPartField"] = True
        body.update(modelVersion="m", responseId="r", someNewTopField={})
        usage = {}
        with self.proxy(body):
            self.assertEqual(gemini.chat_gemini("s", "p", 5, usage), "OK")
        self.assertEqual(usage["tokens"], 6)

    def test_function_args_kept_with_unknown_fields(self):
        reply = {"candidates": [{"content": {"role": "model", "parts": [
            {"functionCall": {"name": "search", "args": {"query": "q", "nested": {"x": 1}}, "id": "c1", "newF": 1}}]}}]}
        with self.proxy(reply):
            out = gemini.step_call("sys", [{"role": "user", "parts": [{"text": "hi"}]}], {"search": ("x", None)}, 5)
        self.assertEqual(out["args"], {"query": "q", "nested": {"x": 1}})   # 함수 인자(dict)는 지우지 않음

    def test_follows_apps_script_redirect(self):
        """실제 httpx로: POST /exec → 302 → GET script.googleusercontent.com 결과를 읽음."""
        seen = []

        def handler(request):
            seen.append((request.method, request.url.host))
            if request.url.host == "script.google.com":
                return httpx.Response(302, headers={"Location": "https://script.googleusercontent.com/macros/echo?k=1"})
            return httpx.Response(200, json={"status": 200, "body": text_body("OK")},
                                  headers={"content-type": "application/json; charset=utf-8"})
        client = httpx.Client(transport=httpx.MockTransport(handler))
        with mock.patch("httpx.post", side_effect=lambda url, **kw: client.post(url, **kw)):
            d = gemini.check()
        self.assertEqual(seen, [("POST", "script.google.com"), ("GET", "script.googleusercontent.com")])
        self.assertTrue(d["ok"], d)
        self.assertEqual(d["proxy"]["http_status"], 200)
        self.assertEqual(d["proxy"]["redirects"], 1)
        self.assertEqual(d["proxy"]["final_host"], "script.googleusercontent.com")
        self.assertTrue(d["proxy"]["content_type"].startswith("application/json"))

    def test_check_diag_masks_secrets(self):
        key = "AIza" + "B" * 35
        html = f"<html>오류 {key} proxy-secret-123 " + "x" * 500
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "other-key-value"}), self.proxy(FakeResp(html)):
            d = gemini.check()
        self.assertFalse(d["ok"])
        self.assertEqual(d["error"], "other")   # 키·비밀값으로 잘못 분류하지 않음
        p = d["proxy"]
        self.assertEqual(p["http_status"], 200)
        self.assertLessEqual(len(p["preview"]), 300)
        self.assertTrue(p["preview"].startswith("<html>오류"))
        self.assertNotIn(key, p["preview"])
        self.assertNotIn("proxy-secret-123", p["preview"])

    def test_validation_error_is_other(self):
        bad = {"candidates": [{"content": {"role": "model", "parts": [{"text": 123}]}}]}   # text가 숫자
        with self.proxy(bad):
            d = gemini.check()
        self.assertEqual((d["ok"], d["error"]), (False, "other"))
        self.assertIn("형식 오류", d["message"])

    def test_status_codes_pass_through(self):
        for status, code in ((429, 429), (503, 503), (403, 403)):
            body = {"error": {"code": status, "message": "m", "status": "X"}}
            with self.proxy(FakeResp({"status": status, "body": body})), self.assertRaises(EngineError) as cm:
                gemini.chat_gemini("s", "p", 5)
            self.assertEqual(cm.exception.code, code)

    def test_location_kind(self):
        with self.proxy(FakeResp({"status": 400, "body": LOCATION})), self.assertRaises(EngineError) as cm:
            gemini.chat_gemini("s", "p", 5)
        self.assertEqual(cm.exception.kind, "location")
        self.assertEqual(claude_errors.error_kind(cm.exception), "location")

    def test_bad_secret(self):
        body = {"error": {"code": 401, "message": "proxy secret mismatch", "status": "PROXY_UNAUTHORIZED"}}
        with self.proxy(FakeResp({"status": 401, "body": body})), self.assertRaises(EngineError) as cm:
            gemini.chat_gemini("s", "p", 5)
        self.assertIn("GEMINI_PROXY_SECRET", str(cm.exception))
        self.assertEqual(claude_errors.error_kind(cm.exception), "token")

    def test_not_json(self):
        with self.proxy(FakeResp("<html>로그인</html>")), self.assertRaises(EngineError) as cm:
            gemini.chat_gemini("s", "p", 5)
        self.assertIn("Apps Script", str(cm.exception))

    def test_timeout(self):
        with mock.patch("httpx.post", side_effect=httpx.ReadTimeout("t")), self.assertRaises(EngineError) as cm:
            gemini.chat_gemini("s", "p", 5)
        self.assertEqual(claude_errors.error_kind(cm.exception), "timeout")

    def test_missing_secret(self):
        with mock.patch.dict(os.environ, {"GEMINI_PROXY_SECRET": ""}), self.assertRaises(EngineError) as cm:
            gemini.chat_gemini("s", "p", 5)
        self.assertIn("GEMINI_PROXY_SECRET", str(cm.exception))

    def test_secret_masked(self):
        self.assertNotIn("proxy-secret-123", claude_errors.mask("본문 proxy-secret-123"))


@unittest.skipUnless(HAS_GENAI, "google-genai 없음")
class DirectLocationTest(unittest.TestCase):
    def test_direct_location_error(self):
        from google.genai import errors
        client = mock.MagicMock()
        client.models.generate_content.side_effect = errors.ClientError(400, LOCATION)
        with mock.patch.dict(os.environ, {"GEMINI_PROXY_URL": ""}), \
                mock.patch.object(gemini, "_client", return_value=(client, mock.MagicMock())), \
                self.assertRaises(EngineError) as cm:
            gemini.chat_gemini("s", "p", 5)
        self.assertEqual(cm.exception.kind, "location")
        self.assertEqual(claude_errors.error_kind(cm.exception), "location")
        self.assertEqual(claude_errors.error_kind(EngineError("x", 400)), "other")   # 다른 400은 그대로


class ReportLocationTest(unittest.TestCase):
    def test_fail_kind_listed(self):
        self.assertIn("location", daily_report.FAIL_KINDS)
        self.assertEqual(daily_report.RUN_REASONS["gemini_location"], "Gemini 위치 차단")
        out = daily_report._failure_kinds([{"status": "error", "error_kind": "location"}], [])
        self.assertEqual(out["location"], 1)

    def test_report_reason(self):
        err = EngineError("이 서버 위치(국가)에서는 Gemini API를 쓸 수 없어요.", kind="location")
        with mock.patch.object(members, "usage_between", return_value=([], False)), \
                mock.patch.object(daily_report, "load_events", return_value=[]), \
                mock.patch.object(server.report_crew, "run", side_effect=err):
            out = server._build_report("r1")
        self.assertEqual((out["state"], out["reason"]), ("error", "gemini_location"))

    def test_run_summary_text(self):
        s = daily_report.run_summary({"id": 1, "at": "2026-12-07T00:00:00+00:00", "status": "failed",
                                      "reason": "gemini_location"}, None, server.datetime.now(daily_report.KST))
        self.assertIn("Gemini 위치 차단", s["text"])


class AdminGeminiCheckTest(unittest.TestCase):
    def setUp(self):
        self.client = server.app.test_client()
        users = {"user-token": {"id": "u-user", "email": "u@example.com"},
                 "admin-token": {"id": "u-admin", "email": "a@example.com"}}

        def fake_fetch_user(token):
            if token in users:
                return users[token]
            raise auth.AuthError("로그인이 만료됐어요. 다시 로그인해 주세요.")

        for p in (mock.patch.object(auth, "fetch_user", side_effect=fake_fetch_user),
                  mock.patch.object(members, "get_role",
                                    side_effect=lambda uid, fresh=False: "admin" if uid == "u-admin" else "user")):
            p.start()
            self.addCleanup(p.stop)

    def get(self, token=None):
        return self.client.get("/admin/gemini-check", headers={"Authorization": f"Bearer {token}"} if token else {})

    def test_permissions(self):
        with mock.patch.object(gemini, "chat_gemini") as chat:
            self.assertEqual(self.get().status_code, 401)
            self.assertEqual(self.get("user-token").status_code, 403)
        chat.assert_not_called()

    def test_ok_proxy(self):
        with mock.patch.dict(os.environ, PROXY_ENV), mock.patch.object(gemini, "chat_gemini", return_value="비밀 답변"):
            r = self.get("admin-token")
        d = r.get_json()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.assertEqual((d["ok"], d["mode"], d["error"]), (True, "proxy", None))
        self.assertIsInstance(d["ms"], int)
        self.assertIn("proxy", d)
        self.assertNotIn("비밀 답변", r.get_data(as_text=True))   # 답변 내용은 안 보냄

    def test_fail_direct_location(self):
        err = EngineError("이 서버 위치(국가)에서는 Gemini API를 쓸 수 없어요.", kind="location")
        with mock.patch.dict(os.environ, {"GEMINI_PROXY_URL": ""}), mock.patch.object(gemini, "chat_gemini", side_effect=err), \
                self.assertLogs(server.app.logger, "WARNING"):
            d = self.get("admin-token").get_json()
        self.assertEqual((d["ok"], d["mode"], d["error"]), (False, "direct", "location"))


class AppsScriptFileTest(unittest.TestCase):
    def test_reads_key_from_properties(self):
        code = (ROOT / "proxy" / "gemini_proxy.gs").read_text(encoding="utf-8")
        self.assertIn("function doPost(e)", code)
        self.assertIn('getProperty("GEMINI_API_KEY")', code)
        self.assertIn('getProperty("GEMINI_PROXY_SECRET")', code)
        self.assertIn("PROXY_UNAUTHORIZED", code)        # gemini.py가 이 값으로 비밀값 오류를 구분
        self.assertIn("muteHttpExceptions: true", code)  # 4xx·5xx 상태 코드도 그대로 돌려줌
        self.assertNotRegex(code, r"AIza[0-9A-Za-z_\-]{20,}")   # 키가 코드에 없음


if __name__ == "__main__":
    unittest.main()

"""오늘 아침 자동 보고서 정리.

1) 숫자 검증이 통과했으면(검토 통과·AI 최종 검토 생략·남은 지적 있음) 배지는 초록 "✅ 숫자 검증 통과"만.
   남은 지적은 근거 탭 맨 아래 작은 회색 글씨(.meter-note). 숫자가 틀렸을 때(수정 필요)만 빨간 경고 + 위쪽 목록
2) AI 요약은 해요체: report-rules.md·작성/검토 지시에 반영 + 저장된 보고서도 보여 줄 때 끝맺음 다듬기 (polish.polite)
3) "특별히 할 일 없음" → "특별히 할 일은 없어요" (예전 문구도 통과로 인정)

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

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="pickit-test-"))

import app as server  # noqa: E402
import daily_report as dr  # noqa: E402
import report_crew  # noqa: E402

ADMIN = (ROOT / "admin.html").read_text(encoding="utf-8")
RULES = (ROOT / "report-rules.md").read_text(encoding="utf-8")
CREW = (ROOT / "report_crew.py").read_text(encoding="utf-8")


class WordingTest(unittest.TestCase):
    def test_no_todo(self):
        self.assertEqual(dr.NO_TODO, "특별히 할 일은 없어요")
        self.assertNotIn("특별히 할 일 없음", RULES)
        self.assertIn("특별히 할 일은 없어요", RULES)

    def test_bad_todo_accepts_new_and_old(self):
        agg = {"date": "2026-12-07", "anomalies": []}
        for third in ("특별히 할 일은 없어요", "특별히 할 일은 없어요.", "특별히 할 일 없음"):
            self.assertEqual(dr.bad_todo({"summary": ["a", "b", third]}, agg), [], third)

    def test_rules_and_prompts_ask_haeyo(self):
        self.assertIn("~예요/~해요", RULES)
        self.assertIn("~이다", RULES)                           # "~이다"로 쓰지 말라는 규칙
        self.assertIn("해요체", report_crew.WRITER["backstory"])
        self.assertIn("해요체", report_crew.load_rules()["검토"])   # 검토 Agent도 끝맺음을 봄

    def test_polite_summary(self):
        cases = {
            "검색 요청은 12회[search.total]이다": "검색 요청은 12회[search.total]예요",
            "평균 20초[search.avg_sec]이고 실패율은 14.3%[search.fail_rate]이다.": "평균 20초[search.avg_sec]이고 실패율은 14.3%[search.fail_rate]예요.",
            "실패율이 기준을 넘었다": "실패율이 기준을 넘었어요",
            "특별히 할 일 없음": "특별히 할 일은 없어요",
            "특별히 할 일 없음.": "특별히 할 일은 없어요",
            "검색 실패 원인을 확인하고 가장 많은 것부터 고치기": "검색 실패 원인을 확인하고 가장 많은 것부터 고쳐 보세요",
            "검색 속도 개선 방법 검토하기": "검색 속도 개선 방법 검토해 보세요",
            "사용 기록이 없는 날이에요": "사용 기록이 없는 날이에요",
            "이미 해요체예요.": "이미 해요체예요.",
        }
        for src, want in cases.items():
            self.assertEqual(dr.polite_summary([src]), [want], src)

    def test_numbers_unchanged(self):
        lines = ["검색 요청은 1,234회[search.total], 대화는 3회[chat.total]였다", "평균 2.5초[search.avg_sec]이다", "특별히 할 일 없음"]
        out = dr.polite_summary(lines)
        for a, b in zip(lines, out):
            self.assertEqual(dr._numbers(a, "2026-12-07"), dr._numbers(b, "2026-12-07"))


class ViewTest(unittest.TestCase):
    ROW = {"id": "a" * 16, "status": "draft", "created_at": "2026-12-08T09:00:00+09:00",
           "report": {"verdict": report_crew.PASS_NOTES, "problems": ["문구 지적"],
                      "draft": {"summary": ["검색은 3회[search.total]이다", "평균 2초[search.avg_sec]이다", "특별히 할 일 없음"],
                                "anomalies": ["특이 사항 없음"], "suggestions": ["제안 없음"]}}}

    def test_auto_view_polishes_copy(self):
        stored = json.loads(json.dumps(self.ROW))
        v = server._auto_view(stored)
        self.assertEqual(v["draft"]["summary"], ["검색은 3회[search.total]예요", "평균 2초[search.avg_sec]예요", "특별히 할 일은 없어요"])
        self.assertEqual(stored["report"]["draft"]["summary"][2], "특별히 할 일 없음")   # 저장된 원문은 그대로

    def test_manual_report_response_polished(self):
        with server._report_lock:
            old = server._report
            server._report = {"state": "draft", **json.loads(json.dumps(self.ROW["report"]))}
        try:
            with server.app.test_request_context():
                d = server._report_response().get_json()
            self.assertEqual(d["draft"]["summary"][2], "특별히 할 일은 없어요")
            self.assertEqual(server._report["draft"]["summary"][2], "특별히 할 일 없음")
        finally:
            with server._report_lock:
                server._report = old

    def test_view_without_draft(self):
        self.assertEqual(server._auto_view({"id": "b" * 16, "status": "draft", "report": {}})["state"], "draft")


@unittest.skipUnless(shutil.which("node"), "node 없음")
class BadgeTest(unittest.TestCase):
    def run_js(self, expr):
        code = ADMIN[ADMIN.index("// verdict:start"):ADMIN.index("// verdict:end")]
        p = subprocess.run(["node", "-e", f"{code}\nprocess.stdout.write(JSON.stringify({expr}))"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_badges(self):
        for v in (report_crew.PASS, report_crew.PASS_NO_AI, report_crew.PASS_NOTES):
            self.assertEqual(self.run_js(f"[verdictOk({{verdict: {json.dumps(v)}}}), verdictText({{verdict: {json.dumps(v)}}})]"),
                             [True, "✅ 숫자 검증 통과"], v)
        self.assertEqual(self.run_js(f"[verdictOk({{verdict: {json.dumps(report_crew.NEEDS_FIX)}}}), "
                                     f"verdictText({{verdict: {json.dumps(report_crew.NEEDS_FIX)}}})]"),
                         [False, "⚠️ 수정 필요"])

    def test_no_orange_note_in_page(self):
        self.assertNotIn("남은 지적 있음", ADMIN)

    def test_notes_at_bottom_of_evidence(self):
        ev = ADMIN[ADMIN.index('["근거",'):ADMIN.index("(root.charts || []).forEach")]
        self.assertIn("검토 AI 남은 의견", ev)
        self.assertIn("meter-note", ev)
        self.assertLess(ev.index("시간대별·그래프 표"), ev.index("검토 AI 남은 의견"))   # 맨 아래


if __name__ == "__main__":
    unittest.main()

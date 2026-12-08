"""index.html이 부르는 intent.js 함수가 "브라우저 환경"에서 전역(window)으로 열려 있는지 + 캐시 버전 확인.

node 테스트는 require()(module.exports)로 불러서 통과해도, 브라우저에서는 window.<이름>이 없으면
"dealShort is not defined"가 난다. 그래서 module이 없는 vm 컨텍스트(브라우저처럼)에서 intent.js를 실행해 확인한다.
또 GitHub Pages가 JS를 10분 캐시하므로 <script src="intent.js?v=내용 해시">가 파일 내용과 맞는지 본다.
"""

import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # noqa: E401,E702  tests/ (안전장치 찾기)
import _no_external  # noqa: E402,F401  실제 Gemini·Claude·Supabase 호출 차단: 다른 import보다 먼저

import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
sys.path.insert(0, str(ROOT / "tools"))
import asset_version  # noqa: E402

HTML = (ROOT / "index.html").read_text(encoding="utf-8")
INTENT = (ROOT / "intent.js").read_text(encoding="utf-8")
SCRIPT = "\n".join(re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", HTML, re.S))


def intent_functions() -> set[str]:
    """intent.js 안에서 선언한 함수 이름."""
    return set(re.findall(r"\bfunction\s+([A-Za-z_$][\w$]*)\s*\(", INTENT))


def used_by_page() -> set[str]:
    """index.html 스크립트가 부르는데 index.html 안에서는 정의하지 않은 intent.js 함수."""
    defined_here = set(re.findall(r"\bfunction\s+([A-Za-z_$][\w$]*)\s*\(", SCRIPT)) | \
        set(re.findall(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=", SCRIPT))
    called = {n for n in intent_functions()
              if re.search(r"(?<![\w$.])" + re.escape(n) + r"\s*\(", SCRIPT)          # dealShort(…)
              or re.search(r"\bwindow\." + re.escape(n) + r"\b", SCRIPT)}             # window.isActionCommand?.(…)
    return called - defined_here


class BrowserGlobalsTest(unittest.TestCase):
    def test_page_uses_intent_functions(self):
        used = used_by_page()
        for name in ("dealQuery", "dealShort", "isActionCommand", "matchOption", "matchOptions", "josa"):   # 이번 버그·핵심 함수는 반드시 목록에 있어야 함
            self.assertIn(name, used)

    @unittest.skipUnless(NODE, "node가 없어요")
    def test_defined_on_window_without_module(self):
        script = r"""
const vm = require("vm"), fs = require("fs");
const window = {};
const ctx = vm.createContext({ window });          // 브라우저처럼: module·require 없음
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx, { filename: "intent.js" });
const names = JSON.parse(process.argv[2]);
console.log(JSON.stringify(Object.fromEntries(names.map(n => [n, typeof window[n]]))));
"""
        names = sorted(used_by_page())
        out = subprocess.run([NODE, "-e", script, str(ROOT / "intent.js"), json.dumps(names)],
                             capture_output=True, text=True, check=True)
        got = json.loads(out.stdout)
        missing = [n for n, t in got.items() if t != "function"]
        self.assertEqual(missing, [], f"index.html이 부르지만 브라우저 전역(window)에 없는 함수: {missing}")

    def test_script_versions_match_content(self):
        for name in asset_version.ASSETS:
            m = re.search(r'<script src="' + re.escape(name) + r'\?v=([0-9a-f]+)"', HTML)
            self.assertIsNotNone(m, f"{name}에 ?v= 버전이 없어요")
            self.assertEqual(m.group(1), asset_version.version(name),
                             f"{name} 내용이 바뀌었어요. python tools/asset_version.py 를 실행하세요")
        self.assertEqual(asset_version.main(["--check"]), 0)

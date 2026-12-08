"""index.html의 <script src="intent.js?v=…">·config.js 버전을 파일 내용 해시로 맞추고,
index.html 자체의 빌드 번호(<meta name="pickit-build">)와 version.json을 맞춘다.

GitHub Pages는 JS를 10분 캐시(max-age=600)해서, index.html만 새것이고 intent.js는 옛것인 상태가 생길 수 있다
(예: dealShort is not defined). 내용이 바뀌면 주소(?v=)도 바뀌게 해서 브라우저가 새 파일을 받게 한다.
index.html도 10분 캐시되므로, 페이지가 version.json(캐시 없이)을 받아 자기 빌드 번호와 다르면 한 번 새로고침한다.
빌드 번호 = 빌드 번호 칸을 비운 index.html의 해시 → index.html을 고치면 꼭 이 도구를 실행.

사용: python tools/asset_version.py        → index.html 고침
      python tools/asset_version.py --check → 맞지 않으면 코드 1 (테스트에서 사용)
"""

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ("intent.js", "config.js")
PAGES = ("index.html",)
VERSION_FILE = ROOT / "version.json"
BUILD_RE = re.compile(r'(<meta name="pickit-build" content=")[0-9a-f]*(">)')


def version(name: str) -> str:
    return hashlib.sha256((ROOT / name).read_bytes()).hexdigest()[:10]


def tag_re(name: str) -> re.Pattern:
    return re.compile(r'(<script src=")' + re.escape(name) + r'(?:\?v=[0-9a-f]*)?(")')


def page_build(html: str) -> str:
    """빌드 번호 칸을 비운 페이지 내용의 해시 (칸에 번호를 넣어도 값이 그대로)."""
    return hashlib.sha256(BUILD_RE.sub(r"\g<1>\g<2>", html).encode("utf-8")).hexdigest()[:12]


def apply(html: str) -> str:
    for name in ASSETS:
        html = tag_re(name).sub(rf"\g<1>{name}?v={version(name)}\g<2>", html)
    return BUILD_RE.sub(rf"\g<1>{page_build(html)}\g<2>", html)


def version_json(html: str) -> str:
    return json.dumps({"build": page_build(html)}) + "\n"


def main(argv) -> int:
    bad = []
    for page in PAGES:
        path = ROOT / page
        old = path.read_text(encoding="utf-8")
        new = apply(old)
        if new != old:
            if "--check" in argv:
                bad.append(page)
            else:
                path.write_text(new, encoding="utf-8")
                print(f"{page}: 버전 갱신")
    index = apply((ROOT / "index.html").read_text(encoding="utf-8"))
    want = version_json(index)
    have = VERSION_FILE.read_text(encoding="utf-8") if VERSION_FILE.exists() else ""
    if have != want:
        if "--check" in argv:
            bad.append("version.json")
        else:
            VERSION_FILE.write_text(want, encoding="utf-8")
            print("version.json: 빌드 번호 갱신")
    if bad:
        print("버전이 안 맞아요. python tools/asset_version.py 를 실행하세요:", ", ".join(bad))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

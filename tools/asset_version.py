"""index.html의 <script src="intent.js?v=…">·config.js 버전을 파일 내용 해시로 맞춘다.

GitHub Pages는 JS를 10분 캐시(max-age=600)해서, index.html만 새것이고 intent.js는 옛것인 상태가 생길 수 있다
(예: dealShort is not defined). 내용이 바뀌면 주소(?v=)도 바뀌게 해서 브라우저가 새 파일을 받게 한다.

사용: python tools/asset_version.py        → index.html 고침
      python tools/asset_version.py --check → 맞지 않으면 코드 1 (테스트에서 사용)
"""

import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ("intent.js", "config.js")
PAGES = ("index.html",)


def version(name: str) -> str:
    return hashlib.sha256((ROOT / name).read_bytes()).hexdigest()[:10]


def tag_re(name: str) -> re.Pattern:
    return re.compile(r'(<script src=")' + re.escape(name) + r'(?:\?v=[0-9a-f]*)?(")')


def apply(html: str) -> str:
    for name in ASSETS:
        html = tag_re(name).sub(rf"\g<1>{name}?v={version(name)}\g<2>", html)
    return html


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
    if bad:
        print("버전이 안 맞아요. python tools/asset_version.py 를 실행하세요:", ", ".join(bad))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

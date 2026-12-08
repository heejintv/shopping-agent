"""pytest로 돌릴 때도 같은 안전장치 (unittest discover는 이 파일을 읽지 않아 각 test_*.py가 직접 불러옴)."""

import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # noqa: E401,E702
import _no_external  # noqa: E402,F401

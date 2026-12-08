"""테스트 공통 안전장치: 실제 Gemini·Claude·Supabase(및 모든 외부 서버) 호출을 막고, 일어나면 그 테스트를 실패시킨다.

모든 tests/test_*.py가 다른 import보다 먼저 불러온다 (test_no_external.py가 빠진 파일을 잡음).
`python -m unittest discover`는 conftest.py·tests/__init__.py를 읽지 않아서 이 방식으로 함 (pytest는 conftest.py가 불러옴).

1) 키 비우기: app.py는 내 PC에서 .env를 os.environ.setdefault로 읽음 → 여기서 먼저 빈 값으로 넣어 두면
   진짜 키가 테스트 프로세스에 들어오지 않음 (.env 파일 자체는 열지 않음).
2) 소켓 막기: localhost가 아닌 곳으로 이름 찾기(getaddrinfo)·연결(connect)하면 ExternalCallBlocked.
   urllib(Supabase)·httpx(google-genai) 등 모든 HTTP가 여기를 지남.
3) claude CLI 막기: subprocess로 claude·curl·wget을 실제로 실행하면 ExternalCallBlocked.
4) 코드가 예외를 잡아 삼켜도(예: "link retry failed" 로그만 남김) 기록해 두었다가 그 테스트를 실패로 바꿈.
"""

import os
import socket
import subprocess
import sys
import unittest

SECRET_ENV = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
              "GEMINI_API_KEY", "GEMINI_PROXY_URL", "GEMINI_PROXY_SECRET",
              "SUPABASE_URL", "SUPABASE_SERVICE_KEY", "SUPABASE_SERVICE_ROLE_KEY",
              "REPORT_CRON_TOKEN", "RENDER_API_KEY", "RENDER_SERVICE_ID",
              "SEARCH_CACHE_DB")   # 비밀값은 아니지만 .env에 1이 있어도 테스트는 실제 DB에 쓰지 않게
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", ""}
BLOCKED_PROGRAMS = {"claude", "claude.exe", "curl", "wget"}

VIOLATIONS: list[str] = []


class ExternalCallBlocked(RuntimeError):
    """테스트 중 실제 외부 호출 시도."""


def _blocked(what: str):
    VIOLATIONS.append(what)
    raise ExternalCallBlocked(f"테스트에서 실제 외부 호출을 막았어요: {what} (mock으로 바꿔 주세요)")


def _host(address) -> str:
    return str(address[0] if isinstance(address, tuple) else address).strip("[]").lower()


def _is_local(host: str) -> bool:
    return host in LOCAL_HOSTS or host.startswith("127.")


if not getattr(socket, "_pickit_guard", False):
    socket._pickit_guard = True

    for _name in SECRET_ENV:
        os.environ[_name] = ""   # setdefault로 .env 값이 들어오지 못하게 (테스트가 필요하면 mock.patch.dict로 가짜 값)

    _orig_getaddrinfo = socket.getaddrinfo
    _orig_connect = socket.socket.connect
    _orig_connect_ex = socket.socket.connect_ex

    def _getaddrinfo(host, *a, **kw):
        if host is not None and not _is_local(_host(host if isinstance(host, str) else host.decode())):
            _blocked(f"DNS {host}")
        return _orig_getaddrinfo(host, *a, **kw)

    def _check(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6) and not _is_local(_host(address)):
            _blocked(f"connect {_host(address)}")

    def _connect(self, address):
        _check(self, address)
        return _orig_connect(self, address)

    def _connect_ex(self, address):
        _check(self, address)
        return _orig_connect_ex(self, address)

    socket.getaddrinfo = _getaddrinfo
    socket.socket.connect = _connect
    socket.socket.connect_ex = _connect_ex

    _orig_popen_init = subprocess.Popen.__init__

    def _popen_init(self, args, *a, **kw):
        first = args if isinstance(args, (str, bytes)) else (args[0] if args else "")
        first = os.fsdecode(first).split()[0] if first else ""
        if os.path.basename(first).lower() in BLOCKED_PROGRAMS:
            _blocked(f"subprocess {os.path.basename(first)}")
        return _orig_popen_init(self, args, *a, **kw)

    subprocess.Popen.__init__ = _popen_init

    _orig_run = unittest.TestCase.run

    def _run(self, result=None):
        start = len(VIOLATIONS)
        out = _orig_run(self, result)
        new = VIOLATIONS[start:]
        if new and result is not None:   # 코드가 예외를 삼켰어도 실패로
            try:
                raise AssertionError("테스트 중 실제 외부 호출 시도: " + ", ".join(new))
            except AssertionError:
                result.addFailure(self, sys.exc_info())
        return out

    unittest.TestCase.run = _run


class expect_blocked:
    """안전장치 자체를 시험할 때: 막힌 기록을 지워서 그 테스트를 실패로 세지 않음."""

    def __enter__(self):
        self.start = len(VIOLATIONS)
        return self

    def __exit__(self, *exc):
        self.caught = VIOLATIONS[self.start:]
        del VIOLATIONS[self.start:]
        return False

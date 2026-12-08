"""쇼핑 가격비교 서버.

/search?q=상품명 요청이 오면 검색 엔진으로 브랜드·모델별 가격 정보를 JSON으로 받아 돌려준다.
결과는 cache/에 저장한다 (어떤 엔진으로 검색했는지 engine에 기록).

검색 엔진 (환경변수 SEARCH_ENGINE):
- claude (기본): `claude -p`를 웹 검색 전용으로 실행
- gemini: Gemini API + Google 검색 연동 (GEMINI_API_KEY, GEMINI_MODEL 사용, gemini.py)

인터넷에 공개할 때를 위한 보호 장치:
- 새 검색(/search, /search/stream)과 상담 챗봇(/chat)은 Supabase로 로그인한 회원만 (auth.py)
  최근 검색(/history)·공유 링크(/cached)는 로그인 없이 동작
- 회원은 계정당 하루 새 검색 DAILY_LIMIT회(기본 5), 상담 CHAT_DAILY_LIMIT회(기본 30). 캐시된 결과는 횟수 안 셈
- 서버 전체 새 검색도 하루 GLOBAL_SEARCH_LIMIT회(기본 20)까지
  profiles.role이 admin이거나 내 PC에서 직접 온 요청(is_local_request)은 둘 다 예외(무제한)
- 사용 기록은 Supabase usage_logs 표에 저장하고 하루 횟수도 거기서 셈 (members.py, SERVICE 키는 서버에서만)
- CORS는 GitHub Pages 주소(ALLOWED_ORIGIN)만 허용
- /search/stream: 새 검색의 진행 단계를 실시간으로 보냄 (Server-Sent Events). 취소하면 claude를 멈추고 횟수에서 빼지 않음
- /me: 로그인한 사람의 등급과 오늘 남은 횟수
- /chat/action/step: 챗봇 ⚡. LangGraph(react_graph.py)로 ReAct 반복, 화면 실행·승인은 interrupt/resume (명령 하나에 상담 1회·Gemini 최대 5번)
- /admin/stats: 관리자 대시보드 (admin.html). 토큰 확인 + profiles.role=admin일 때만, 아니면 403
- /admin/claude-check: admin 전용. claude --version + 짧은 claude -p로 토큰이 살아 있는지 (성공/실패·원인 종류만)
- /admin/report: admin 전용 일일 운영 보고서 (daily_report.py 집계 → report_crew.py CrewAI 초안·검토 → 관리자 승인)
- Render 배포(환경변수 RENDER=true): 모든 요청을 외부로 보고 하루 제한 적용, 처음 켜질 때 demo/ 결과를 캐시로 불러옴
- /stats: 모니터링 요약 (stats.py, 화면은 status.html). 질문 원문·IP는 기록하지 않음
"""

import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from flask import Flask, Response, g, jsonify, request, send_from_directory

import actions
import react_graph
import admin_stats
import auth
import cache_db
import chat
import claude_errors
import daily_report
import members
import report_crew
import stats
import watch
import gemini
from gemini import EngineError, call_gemini
from gemini import model_name as gemini_model
import links
from links import verify_links
from polish import polish_result

BASE_DIR = Path(__file__).resolve().parent
actions.commands.on_drop = react_graph.forget   # ⚡ 명령이 끝나거나 만료되면 LangGraph 체크포인트도 지움


def load_env(path: Path) -> None:
    """.env 파일의 KEY=VALUE 줄을 환경변수로 읽는다 (이미 있는 환경변수는 덮어쓰지 않음)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


# Render는 실행 환경에 RENDER=true를 자동으로 넣는다. 그때는 내 PC가 아니므로 모든 요청을 외부로 본다
ON_RENDER = os.environ.get("RENDER", "").lower() == "true"
if not ON_RENDER:   # Render에서는 설정을 전부 Render 환경변수로만 받음
    load_env(BASE_DIR / ".env")
# 캐시·모니터링 기록을 둘 폴더 (기본: 프로젝트 폴더)
DATA_DIR = Path(os.environ.get("DATA_DIR") or BASE_DIR)
CACHE_DIR = DATA_DIR / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
# 검색 결과 캐시를 Supabase search_cache 표에 저장·읽기 (Render 무료 서버는 재시작하면 cache/가 지워짐).
# Render에서만 기본으로 켬 (내 PC는 SEARCH_CACHE_DB=1일 때만, 테스트는 늘 꺼짐). DB가 실패하면 cache/ 파일로 대신함


def cache_db_enabled(env=os.environ) -> bool:
    return (env.get("RENDER") or "").lower() == "true" or env.get("SEARCH_CACHE_DB") == "1"


SEARCH_CACHE_DB = cache_db_enabled()

# 회원 한 명의 하루 한도 (members.py가 Supabase usage_logs에서 셈)
DAILY_LIMIT = int(os.environ.get("DAILY_LIMIT") or "5")
CHAT_DAILY_LIMIT = int(os.environ.get("CHAT_DAILY_LIMIT") or "30")
LIMITS = {"search": DAILY_LIMIT, "chat": CHAT_DAILY_LIMIT}
# 서버 전체 새 검색 하루 상한 (모든 회원 합계, admin·내 PC 제외). 검색 비용 보호용
GLOBAL_SEARCH_LIMIT = int(os.environ.get("GLOBAL_SEARCH_LIMIT") or "20")
LIMIT_MESSAGES = {"search": "오늘 새 검색 {n}회를 모두 썼어요. 내일 다시 시도하세요.",
                  "chat": "오늘 상담 {n}회를 모두 썼어요. 내일 다시 시도하세요."}
# Gemini 하루 무료 호출 한도 (관리자 대시보드의 남은 양 막대용. 0이면 막대 없이 호출 수만)
GEMINI_DAILY_LIMIT = int(os.environ.get("GEMINI_DAILY_LIMIT") or "0")
GLOBAL_LIMIT_MESSAGE = "오늘 검색이 모두 소진됐어요. 내일 다시 시도해 주세요. (최근 검색은 계속 볼 수 있어요)"
MEMBER_DOWN = "회원 정보를 확인할 수 없어요. 잠시 후 다시 시도해주세요."
ASYNC_LOG = True   # 사용 기록을 응답과 따로(백그라운드) 남김. 테스트에서는 False
ALLOWED_ORIGIN = "https://heejintv.github.io"
# Render 주소로 페이지를 직접 열었을 때의 출처 (Render가 RENDER_EXTERNAL_URL을 자동으로 넣음)
PUBLIC_URL = (os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("PUBLIC_URL") or "").rstrip("/")


KST = admin_stats.KST


def now_kst() -> str:
    """검색 시각: 시간대를 붙인 한국 시간 ("2026-11-23T10:00:00+09:00").
    Render 서버는 UTC라서, 시간대 없이 "%Y-%m-%d %H:%M:%S"로 쓰면 브라우저(KST)가 9시간 이른 시각으로 읽었음."""
    return datetime.now(KST).isoformat(timespec="seconds")


def parse_time(s, naive_tz=None) -> datetime | None:
    """저장된 시각 → aware datetime. 예전 시간대 없는 값은 naive_tz(기본: 이 서버의 현지 시간)로 봄."""
    try:
        t = datetime.fromisoformat(str(s or "").strip().replace(" ", "T"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=naive_tz) if naive_tz else t.astimezone()
    return t


def kst_text(s, naive_tz=None) -> str | None:
    t = parse_time(s, naive_tz)
    return t.astimezone(KST).isoformat(timespec="seconds") if t else None


def seed_cache_from_demo() -> int:
    """demo/의 검색 결과를 캐시에 없을 때만 복사한다 (Render는 재시작하면 캐시가 비므로 기본 결과를 채움).
    demo는 내 PC(한국 시간)에서 만들었으므로 시간대 없는 searched_at은 KST로 고쳐서 넣음."""
    copied = 0
    for f in (BASE_DIR / "demo").glob("*.json"):
        if f.name == "index.json":
            continue
        target = CACHE_DIR / f.name
        if not target.exists():
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                data["searched_at"] = kst_text(data.get("searched_at"), KST) or data.get("searched_at")
                target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            except (OSError, ValueError):
                target.write_bytes(f.read_bytes())
            copied += 1
    return copied


if ON_RENDER or os.environ.get("SEED_DEMO") == "1":
    seed_cache_from_demo()


def demo_rows() -> list[dict]:
    """demo/의 검색 결과 → search_cache 줄 (searched_at은 KST, recent_at도 그 시각이라 새 검색보다 뒤에 나옴)."""
    rows = []
    for f in sorted((BASE_DIR / "demo").glob("*.json")):
        if f.name == "index.json" or not re.fullmatch(r"[0-9a-f]{32}", f.stem):
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not data.get("query") or not isinstance(data.get("products"), list):
            continue
        data["searched_at"] = kst_text(data.get("searched_at"), KST)
        if data["searched_at"]:
            data.pop("recent_at", None)
            rows.append(cache_db.row_of(f.stem, data))
    return rows


def seed_db_from_demo() -> int:
    """search_cache가 비어 있어도 최근 검색이 텅 비지 않게 demo 결과를 넣음. 이미 있는 줄은 건너뜀 (요청 1번)."""
    rows = demo_rows()
    try:
        cache_db.insert_missing(rows)
    except members.MemberError as e:   # 표가 아직 없음(마이그레이션 전)·연결 실패: 파일 캐시로 계속 동작
        app.logger.warning("search_cache demo seed failed: %s", e)
        return 0
    return len(rows)


def start_demo_seed() -> bool:
    """Render(DB 캐시 켜짐)에서 서버가 켜질 때 한 번. 시작을 늦추지 않게 뒤에서 실행."""
    if not SEARCH_CACHE_DB:
        return False
    threading.Thread(target=seed_db_from_demo, name="demo-seed", daemon=True).start()
    return True

links.RESULT_HOOK = stats.record_link   # 링크 확인 결과를 사이트별로 /stats에 기록


def shop_links() -> bool:
    """Render(또는 SHOP_LINKS=1)에서는 다나와가 막힐 수 있어 다른 쇼핑몰 상품 링크(shop_url)도 같이 받는다."""
    return ON_RENDER or os.environ.get("SHOP_LINKS") == "1"


SHOP_URL_PROMPT = """- shop_url: 다나와가 아닌 쇼핑몰(G마켓, 11번가, 옥션, 컴퓨존, 브랜드 공식몰 등)의 같은 상품 상세 페이지 주소도 함께 찾아.
  웹페이지 읽기로 직접 열어서 확인한 주소만. 검색·목록 페이지는 안 됨. 못 찾으면 null.
"""

CLAUDE_TIMEOUT = 600  # 초. 웹 검색을 여러 번 하므로 넉넉하게 10분
WEB_TOOLS = "WebSearch,WebFetch"

# Claude가 반드시 이 모양으로 답하도록 강제하는 JSON 스키마
NULLABLE_NUM = {"type": ["number", "null"]}
NULLABLE_STR = {"type": ["string", "null"]}
PICK = {
    "type": ["object", "null"],
    "properties": {"model": {"type": "string"}, "reason": {"type": "string"}},
    "required": ["model", "reason"],
}
SCHEMA = {
    "type": "object",
    "properties": {
        "products": {
            "type": "array",
            "maxItems": 5,
            "items": {
                "type": "object",
                "properties": {
                    "brand": {"type": "string"},
                    "model": {"type": "string"},
                    "price": NULLABLE_NUM,
                    "currency": NULLABLE_STR,
                    "store": NULLABLE_STR,
                    "rating": NULLABLE_NUM,
                    "review_count": NULLABLE_NUM,
                    "pros": {"type": "array", "items": {"type": "string"}},
                    "cons": {"type": "array", "items": {"type": "string"}},
                    "url": NULLABLE_STR,
                },
                "required": ["brand", "model", "price", "currency", "store",
                             "rating", "review_count", "pros", "cons", "url"],
            },
        },
        "value_pick": PICK,
        "quality_pick": PICK,
        "notes": NULLABLE_STR,
    },
    "required": ["products", "value_pick", "quality_pick", "notes"],
}

PROMPT = """상품 "{q}"의 한국 쇼핑몰(다나와·네이버쇼핑·쿠팡 등) 가격을 비교해.
- 웹 검색은 최대 3번. 다나와 같은 가격비교 사이트 위주로 찾아.
- 인기 상위 5개 모델만: price(원, 숫자), store, rating(5점), review_count, pros/cons(각 1~2개), url.
- rating·review_count: 웹 검색 결과나 연 페이지에 보이는 별점(5점 만점으로)과 리뷰(상품평) 수를 그대로 옮겨.
  다나와·쇼핑몰 검색 결과 목록에 보이는 별점·상품의견 수도 돼. 보이지 않으면 null, 지어내지 마.
- cons는 상품 자체의 단점만. 평점·리뷰·가격 정보를 못 찾은 사실은 cons에 쓰지 마.
- url: 그 상품 하나의 상세 페이지 주소. 기획전·이벤트·카테고리·검색·목록 페이지는 안 됨.
  쇼핑몰 여러 곳에서 찾아: 쿠팡(coupang.com/vp/products/...), 11번가(11st.co.kr/products/...),
  G마켓(item.gmarket.co.kr/Item?goodscode=...), 네이버쇼핑(smartstore.naver.com/.../products/... 또는 search.shopping.naver.com/catalog/...),
  다나와 상품 상세(prod.danawa.com/info/?pcode=...). 한 곳에서 못 찾으면 다른 쇼핑몰에서 찾아.
  웹페이지 읽기로 실제로 열어서 확인한 주소만 쓰고, 추측해서 만들지 마. 확인 못 하면 null.
- 상품 페이지를 열지 못해도 상품을 빼지 마. 가격비교·쇼핑 검색 결과에 보이는 가격·정보로 채우고, 열지 못한 링크만 null.
  "페이지를 열지 못했다"·"검증하지 못했다" 같은 말은 notes에 쓰지 마.
- 확인 못 한 값은 null(목록은 빈 배열). 지어내지 마.
- value_pick(가성비)·quality_pick(품질): products의 model 이름 그대로 + 이유 한 줄. 근거 없으면 null.
- 이유(reason, fit_reason)는 "~해요", "~예요"로 끝나는 문장으로 써. "~있음", "~함", "~다", "~입니다" 같은 끝맺음은 쓰지 마.
- notes: 주의사항 한 문장 또는 null. null·URL·JSON 같은 개발 용어는 쓰지 마.
"""

# 사용자가 조건을 입력했을 때만 프롬프트 뒤에 붙임
CONDITION_PROMPT = """
사용자 조건: "{c}"
- 조건에 맞는 모델을 우선 찾아. 각 상품마다 fit(조건 적합도: "높음"/"보통"/"낮음")과 fit_reason(이유 한 줄).
- 가격 조건(예: 10만원 이하)은 검색 결과에 보이는 가격으로 판단해. 상품 페이지를 직접 열지 못한 것은 상품을 뺄 이유가 아니야.
- 조건에 맞는 상품이 하나도 없으면 지어내지 말고 products는 빈 배열, notes는 "조건에 맞는 상품을 못 찾음".
"""


# 검증에 실패한 상품만 모아서 링크를 다시 찾게 하는 지시 (재시도는 한 번만)
RETRY_PROMPT = """아래 상품들의 상세 페이지 주소를 찾아.
- 그 상품 하나의 상세 페이지만. 기획전·이벤트·카테고리·검색·목록 페이지는 안 됨.
- 쿠팡·11번가·G마켓·네이버쇼핑(스마트스토어 상품·가격비교 카탈로그)·다나와 상품 상세 중 열리는 곳 아무 데나.
- 웹페이지 읽기로 직접 열어서 제목에 모델명이 있는 걸 확인한 주소만. 추측해서 만들지 마. 못 찾으면 null.
- 웹 검색은 상품당 1번 이내.
{items}
"""
RETRY_SCHEMA = {
    "type": "object",
    "properties": {
        "links": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"no": {"type": "integer"}, "url": NULLABLE_STR},
                "required": ["no", "url"],
            },
        },
    },
    "required": ["links"],
}
RETRY_TIMEOUT = 300  # 초


def build_schema(with_condition: bool) -> dict:
    """조건이 있으면 상품마다 fit·fit_reason을 필수로, Render에서는 shop_url을 추가한 스키마."""
    if not with_condition and not shop_links():
        return SCHEMA
    schema = json.loads(json.dumps(SCHEMA))  # 깊은 복사
    item = schema["properties"]["products"]["items"]
    if shop_links():
        item["properties"]["shop_url"] = NULLABLE_STR
        item["required"] = item["required"] + ["shop_url"]
    if not with_condition:
        return schema
    item["properties"]["fit"] = {"type": "string", "enum": ["높음", "보통", "낮음"]}
    item["properties"]["fit_reason"] = {"type": "string"}
    item["required"] += ["fit", "fit_reason"]
    return schema

app = Flask(__name__)
start_demo_seed()   # demo 결과를 search_cache에 (없는 것만, app.logger를 쓰므로 app을 만든 뒤)
if not app.debug:
    import logging
    app.logger.setLevel(logging.INFO)   # 단계별 시간 같은 info 로그도 남김 (gunicorn·Render 로그)
react_graph.logger = app.logger   # ⚡ functionCall·find_in_results 후보를 Render 로그에 (가린 채로)

# 같은 검색어가 동시에 들어오면 claude를 한 번만 실행하도록 검색어별 잠금
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


# ngrok은 요청을 127.0.0.1로 전달하면서 이런 헤더를 붙인다. 하나라도 있으면 외부 요청
PROXY_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Real-IP", "Forwarded")
DEV_ORIGINS = {"http://localhost:5000", "http://127.0.0.1:5000"}
REMOTE_REPORT_PATHS = ("/admin/report", "/admin/report/approve")   # 내 PC 관리자 화면이 Render로 보내는 경로
LOCAL_ORIGINS = {ALLOWED_ORIGIN, "http://localhost:5000", "http://127.0.0.1:5000"} | ({PUBLIC_URL} if PUBLIC_URL else set())


def is_local_request() -> bool:
    """내 PC에서 직접 온 요청이면 True (무제한). Render에서 돌 때는 항상 False (모두 외부 요청)."""
    if ON_RENDER:
        return False
    if request.remote_addr not in ("127.0.0.1", "::1"):
        return False
    if any(h in request.headers for h in PROXY_HEADERS):  # ngrok을 거쳐 왔음
        return False
    # 내 PC 브라우저로 아무 사이트나 보다가 그 사이트가 몰래 localhost:5000을 부르는 경우 막기:
    # 다른 사이트에서 온 요청은 무제한으로 치지 않는다 (curl처럼 헤더가 없으면 내 PC로 봄)
    origin = request.headers.get("Origin")
    if origin:
        return origin in LOCAL_ORIGINS
    return request.headers.get("Sec-Fetch-Site", "none") in ("same-origin", "none")


def limit_info() -> dict:
    """로그인 없이 부르는 API(/health 등)에 붙이는 횟수 정보. 계정별 남은 횟수는 /me에서."""
    if is_local_request():
        return {"unlimited": True, "remaining": None, "limit": None}
    return {"unlimited": False, "remaining": None, "limit": DAILY_LIMIT}


# ---------- 회원 (로그인·등급·하루 한도·사용 기록) ----------

def login_user():
    """Authorization 토큰 확인. (사용자, None) 또는 (None, 오류 응답). 확인되면 g.user_id에 넣어 둠."""
    try:
        user = auth.verify(request.headers.get("Authorization"))
    except auth.AuthError as e:
        return None, (jsonify(error=str(e), login_required=e.status == 401), e.status)
    g.user_id = user["id"]
    g.user_email = user["email"]
    return user, None


def is_unlimited(user: dict) -> bool:
    """내 PC에서 직접 온 요청이거나 admin이면 무제한. Supabase에 못 물어보면 MemberError."""
    if is_local_request():
        return True
    return members.get_role(user["id"]) == "admin"


def limit_body(kind: str, scope: str) -> dict:
    """한도 초과 응답 내용. scope: "user"(내 계정) 또는 "global"(서버 전체)."""
    if scope == "global":
        return {"error": GLOBAL_LIMIT_MESSAGE, "scope": "global", "unlimited": False, "remaining": 0,
                "limit": LIMITS[kind]}
    n = LIMITS[kind]
    return {"error": LIMIT_MESSAGES[kind].format(n=n), "scope": "user", "unlimited": False, "remaining": 0, "limit": n}


def take_quota(user_id: str, kind: str) -> members.Ticket:
    """한도 칸 잡기 (새 검색은 서버 전체 상한도). LimitReached·MemberError는 부른 쪽에서 처리."""
    return members.quota.reserve(user_id, kind, LIMITS[kind], GLOBAL_SEARCH_LIMIT if kind == "search" else None)


def reserve(user: dict, kind: str, unlimited: bool):
    """하루 한도에서 한 칸 잡기. (잡은 칸 또는 None, 오류 응답 또는 None)"""
    if unlimited:
        return None, None
    try:
        return take_quota(user["id"], kind), None
    except members.LimitReached as e:
        return None, (jsonify(limit_body(kind, e.scope)), 429)
    except members.MemberError as e:
        app.logger.warning("quota check failed: %s", e)
        return None, (jsonify(error=MEMBER_DOWN), 503)


def finish(user: dict, action: str, status: str, t0: float, query=None, engine=None,
           ticket: "members.Ticket | None" = None, exempt: bool = False, tokens: int | None = None, **extra):
    """사용 기록을 남기고, 잡아 둔 한도 칸(ticket)을 놓는다. 기록이 끝난 뒤 놓아야 횟수가 정확함.
    exempt: admin·내 PC 사용 (서버 전체 상한에 안 셈). tokens: Gemini 사용 토큰 수.
    extra: outcome·error_kind·log_id (있을 때만). 백그라운드로 남기면 그 스레드를 돌려줌."""
    extra = {k: v for k, v in extra.items() if v is not None}

    def run():
        try:
            members.log_usage(user["id"], user.get("email"), action, status, query=query, engine=engine,
                              duration_ms=(time.time() - t0) * 1000, exempt=exempt, tokens=tokens, **extra)
        finally:
            if ticket:
                ticket.release()
    if ASYNC_LOG:
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t
    run()
    return None


_action_logs: dict[str, tuple] = {}   # 진행 중인 ⚡ 명령(cmd) → (usage_logs.log_id, 처음 기록하는 스레드)
MAX_ACTION_LOGS = 500                 # 끝내지 않고 떠난 명령이 쌓이지 않게


def finish_action(cmd: str, outcome: str, tools: list[str]) -> None:
    """⚡ 명령이 끝남: 처음 남긴 줄의 outcome을 고침 (처음 기록이 끝난 뒤에)."""
    log_id, first = _action_logs.pop(cmd, (None, None))
    if not log_id:
        return

    def run():
        if first:
            first.join(timeout=15)
        members.update_outcome(log_id, outcome, tools=tools)
    if ASYNC_LOG:
        threading.Thread(target=run, daemon=True).start()
    else:
        run()


def quota_info(unlimited: bool, kind: str, left) -> dict:
    return {"unlimited": unlimited, "remaining": None if unlimited else left,
            "limit": None if unlimited else LIMITS[kind]}


# ---------- 검색 ----------

def normalize(q: str) -> str:
    return " ".join(q.split()).lower()


def cache_path(q: str, c: str = "") -> Path:
    """검색어+조건 조합별 캐시 파일. 조건이 없으면 예전과 같은 키라 기존 캐시를 그대로 쓴다."""
    raw = normalize(q) if not c else normalize(q) + "\n" + normalize(c)
    key = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    return CACHE_DIR / f"{key}.json"


def search_engine() -> str:
    """SEARCH_ENGINE 환경변수 (claude 또는 gemini). 모르는 값이면 claude."""
    engine = (os.environ.get("SEARCH_ENGINE") or "claude").strip().lower()
    return engine if engine in ("claude", "gemini") else "claude"


class Cancelled(Exception):
    """사용자가 검색을 취소함."""


class Job:
    """진행 상황을 보내는 검색 하나. 취소 신호와 이벤트 줄(queue)을 가진다."""

    def __init__(self):
        self.id = secrets.token_hex(8)
        self.cancel = threading.Event()
        self.events: queue.Queue = queue.Queue()

    def emit(self, event: str | None, data: dict | None = None) -> None:
        self.events.put(None if event is None else (event, data or {}))

    def check(self) -> None:
        if self.cancel.is_set():
            raise Cancelled()


_jobs: dict[str, Job] = {}


def call_engine(prompt: str, schema: dict, timeout: int, engine: str, job: Job | None = None) -> dict:
    """검색 엔진 호출. 성공·실패(429/503/504 구분)를 모니터링에 기록한다. 취소는 실패로 치지 않는다."""
    try:
        out = call_gemini(prompt, schema, timeout) if engine == "gemini" else call_claude(prompt, schema, timeout, job)
    except Cancelled:
        raise
    except subprocess.TimeoutExpired:
        stats.record_engine(engine, False, 504)
        raise
    except EngineError as e:
        stats.record_engine(engine, False, e.code)
        raise
    except Exception:
        stats.record_engine(engine, False)
        raise
    stats.record_engine(engine, True)
    return out


def _kill(proc: subprocess.Popen) -> None:
    """claude와 그 아래에서 뜬 프로세스까지 한꺼번에 종료."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        proc.kill()
    proc.communicate()


def claude_bin() -> str:
    """claude 실행 파일: CLAUDE_BIN 환경변수 → PATH → 프로젝트의 bin/claude (Render 빌드에서 복사해 둔 것)."""
    local = BASE_DIR / "bin" / "claude"
    return os.environ.get("CLAUDE_BIN") or shutil.which("claude") or (str(local) if local.exists() else "claude")


def claude_failed(why: str, stderr: str, stdout: str):
    """claude 실패를 로그에 남기고(stderr·stdout 끝부분, 토큰·키는 가림) 원인별 EngineError를 낸다."""
    kind = claude_errors.classify(stderr, stdout)
    app.logger.warning("claude 실행 실패 (%s, 종류 %s) stderr=[%s] stdout=[%s]",
                       why, kind, claude_errors.tail(stderr), claude_errors.tail(stdout))
    message, code = claude_errors.KINDS[kind]
    raise EngineError(message, code)


def call_claude(prompt: str, schema: dict, timeout: int, job: Job | None = None) -> dict:
    """claude -p를 웹 도구만 허용해서 실행하고, 스키마 모양의 결과(dict)를 돌려준다.
    job이 있으면 0.5초마다 취소 여부를 확인해서, 취소되면 프로세스를 멈추고 Cancelled를 낸다."""
    cmd = [
        claude_bin(), "-p", prompt,
        "--tools", WEB_TOOLS,            # 쓸 수 있는 도구를 웹 검색·웹페이지 읽기로만 제한
        "--allowedTools", WEB_TOOLS,     # 그 두 도구는 확인 없이 허용
        "--output-format", "json",
        "--json-schema", json.dumps(schema),
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=BASE_DIR,
                            start_new_session=True)   # 취소할 때 프로세스 그룹째 멈출 수 있게
    deadline = time.time() + timeout
    while True:
        try:
            stdout, stderr = proc.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if job and job.cancel.is_set():
                _kill(proc)
                raise Cancelled()
            if time.time() > deadline:
                _kill(proc)
                raise subprocess.TimeoutExpired(cmd[:2], timeout)
    if proc.returncode != 0:
        claude_failed(f"코드 {proc.returncode}", stderr, stdout)
    try:
        out = json.loads(stdout)
    except json.JSONDecodeError:
        claude_failed("JSON 아님", stderr, stdout)
    if out.get("is_error"):
        claude_failed("is_error", stderr, stdout)
    data = out.get("structured_output")
    if data is None:  # 혹시 structured_output이 없으면 result 텍스트를 JSON으로 파싱
        data = json.loads(out["result"])
    data["cost_usd"] = out.get("total_cost_usd")
    return data


def run_search(q: str, c: str, engine: str, job: Job | None = None) -> dict:
    prompt = PROMPT.format(q=q) + (SHOP_URL_PROMPT if shop_links() else "") + (CONDITION_PROMPT.format(c=c) if c else "")
    return call_engine(prompt, build_schema(bool(c)), CLAUDE_TIMEOUT, engine, job)


def retry_links(failed: list[dict], engine: str, job: Job | None = None) -> float | None:
    """검증 실패한 상품들만 같은 엔진으로 한 번 더 상세 페이지를 찾고 검증한다. 비용(USD)을 돌려준다.
    지금 새 검색(perform_search)에서는 부르지 않음 (검색 시간 단축, 링크가 없으면 화면에서 "쇼핑몰에서 찾기")."""
    items = "\n".join(f"{i}. {p['brand']} {p['model']}" for i, p in enumerate(failed, 1))
    out = call_engine(RETRY_PROMPT.format(items=items), RETRY_SCHEMA, RETRY_TIMEOUT, engine, job)
    found = {x.get("no"): x.get("url") for x in out.get("links", [])}
    retried = []
    for i, p in enumerate(failed, 1):
        if found.get(i):
            p["url"] = found[i]
            retried.append(p)
    verify_links(retried)  # 다시 받은 주소도 똑같이 검증. 실패하면 링크 확인 안 됨으로 남음
    return out.get("cost_usd")


def has_link(p: dict) -> bool:
    """화면에 '상품 보기'로 나올 링크가 있음: 확인된 상세 페이지, 또는 쇼핑몰이 서버 접속을 막아 확인 못 한 링크."""
    return bool(p.get("url")) and (p.get("url_verified") is not False or p.get("url_status") == "unverifiable")


def few_links(products: list[dict]) -> bool:
    """링크 있는 상품이 절반 미만이면 True → 같은 검색 안에서 링크만 한 번 더 찾는다."""
    return bool(products) and sum(has_link(p) for p in products) * 2 < len(products)


# 결과 0개일 때 사용자에게 보여 줄 문구 (AI가 쓴 "페이지를 열어 확인하지 못해서…" 같은 문구 대신)
EMPTY_NOTE_COND = "조건에 맞는 상품을 못 찾았어요. 조건을 조금 넓혀 보세요"
EMPTY_NOTE = "상품을 못 찾았어요. 검색어를 조금 바꿔 보세요"

DEV_WORDS = re.compile(r"(?<![a-z])(?:null|none|undefined|nan|n/a|url|urls|json|true|false)(?![a-z])", re.I)   # 한글이 바로 붙어도 잡음 ("null이에요")
NO_LINK_NOTE = "상품 링크를 찾지 못했어요"


def clean_notes(data: dict) -> None:
    """요약 줄(notes)에 null·URL 같은 개발 용어가 있으면 쉬운 말로: 링크 얘기면 '상품 링크를 찾지 못했어요', 아니면 뺌."""
    notes = data.get("notes")
    if not isinstance(notes, str) or not DEV_WORDS.search(notes):
        return
    products = data.get("products") or []
    data["notes"] = NO_LINK_NOTE if products and not all(has_link(p) for p in products) else None


STEP_LABELS = {"cache": "캐시", "search": "AI 검색", "links": "링크 확인", "retry": "링크 재검색", "finalize": "정리"}


def log_steps(q: str, timings: dict) -> None:
    app.logger.info("검색 단계 시간 [%s] %s", q, " · ".join(f"{STEP_LABELS[k]} {v / 1000:.1f}초" for k, v in timings.items()))


def perform_search(q: str, c: str, path: Path, engine: str, step=None, job: Job | None = None,
                   timings: dict | None = None) -> dict:
    """새 검색 본체: 엔진 검색 → 링크 검증(실패한 링크는 비움, 재검색 없음) → 문구 정리 → 캐시 저장.
    step(단계, 글자, done, total)로 진행 상황을 알린다. 예외(시간 초과·엔진 오류·취소)는 호출한 쪽에서 처리."""
    step = step or (lambda *a, **k: None)
    check = job.check if job else (lambda: None)
    timings = timings if timings is not None else {}
    started = time.time()
    t = time.time()
    step("search", "AI가 웹 검색 중")
    data = run_search(q, c, engine, job)
    timings["search"] = (time.time() - t) * 1000
    check()
    products = data.get("products") or []
    t = time.time()
    step("links", "링크 확인 중", 0, len(products))
    # 링크마다 실제 접속해서 확인 → 실패하면 링크 없음 (다시 찾지 않음)
    verify_links(products, on_progress=lambda d, n: step("links", "링크 확인 중", d, n))
    timings["links"] = (time.time() - t) * 1000
    check()
    # 링크를 못 찾은 상품은 다시 찾지 않음 (재검색은 1~5분 걸려 검색이 느려짐) → 화면에서 바로 "쇼핑몰에서 찾기"
    if any(not has_link(p) for p in products):
        stats.bump("link_retry_skipped")
    t = time.time()
    step("finalize", "결과 정리 중")
    polish_result(data)   # 추천 이유 끝맺음을 "~해요/~예요"로
    clean_notes(data)
    data["link_retry"] = 0   # 링크 재검색 안 함 (예전 결과와 같은 칸 유지)
    data["engine"] = engine
    if engine == "gemini":
        data["engine_model"] = gemini_model()
    data["query"] = q
    data["condition"] = c or None
    data["searched_at"] = now_kst()
    data["elapsed_sec"] = round(time.time() - started, 1)
    if data.get("products"):
        save_cache(path, data)
    else:   # 0개: 캐시(DB·파일)에 저장하지 않음 → 최근 검색에 안 남고, 다시 검색하면 새로 찾음. 횟수도 차감 안 함(라우트)
        data["notes"] = EMPTY_NOTE_COND if c else EMPTY_NOTE
        data["empty"] = True
    data.pop("cost_usd", None)
    timings["finalize"] = (time.time() - t) * 1000
    return data


def write_json_atomic(path: Path, data: dict) -> None:
    """임시 파일에 다 쓴 뒤 os.replace로 바꿔치기: 쓰다가 서버가 멈춰도 원래 파일이 잘린 채 남지 않음."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")   # .json으로 끝나지 않아 /history 목록에 안 잡힘
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def cache_quality(data: dict | None) -> tuple[int, int, int]:
    """(별점 수 + 링크 수, 별점 있는 상품 수, 링크 있는 상품 수). 같은 검색어를 덮어쓸지 비교할 때."""
    products = (data or {}).get("products") or []
    rated = sum(1 for p in products if isinstance(p, dict) and isinstance(p.get("rating"), (int, float)))
    linked = sum(1 for p in products if isinstance(p, dict) and p.get("url"))
    return rated + linked, rated, linked


def save_cache(path: Path, data: dict) -> None:
    """검색 결과 저장: DB(search_cache) + 파일(DB 실패 때 쓸 예비).
    같은 검색어가 DB에 있으면 별점·링크가 같거나 더 많을 때만 덮어씀 (내 PC·Render 결과가 서로 덮어쓰지 않게)."""
    write_json_atomic(path, data)
    if SEARCH_CACHE_DB:
        try:
            old = cache_db.get(path.stem)
        except members.MemberError as e:
            app.logger.warning("search_cache compare failed (saving new): %s", e)
            old = None
        if old and cache_quality(old)[0] > cache_quality(data)[0]:
            app.logger.info("search_cache kept better result: %s (기존 %s > 새 %s)",
                            path.stem, cache_quality(old)[0], cache_quality(data)[0])
            return
        try:
            cache_db.put(path.stem, data)
        except members.MemberError as e:
            app.logger.warning("search_cache save failed (file only): %s", e)


def read_cache(path: Path) -> dict | None:
    """저장된 검색 결과. DB에서 읽고, DB가 실패하면 파일에서. 없거나 깨졌거나 상품 0개면 None
    (예전에 저장된 0개 결과는 없는 것으로: 공유 링크 404, 다시 검색하면 새로 찾음)."""
    data = None
    if SEARCH_CACHE_DB:
        try:
            data = cache_db.get(path.stem)
        except members.MemberError as e:
            app.logger.warning("search_cache read failed (using file): %s", e)
            data = read_cache_file(path)
    else:
        data = read_cache_file(path)
    return data if data and data.get("products") else None


def read_cache_file(path: Path) -> dict | None:
    """파일 캐시. 없거나 깨졌으면(잘린 JSON 등) None → 저장된 결과 없음으로 처리."""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        app.logger.warning("broken cache ignored: %s", path.name)
        return None
    return data if isinstance(data, dict) else None


def touch_recent(path: Path, data: dict) -> None:
    """저장된 결과로 다시 검색함: 최근 검색 순서를 맨 앞으로 (recent_at). 검색 시각(searched_at)은 그대로."""
    recent = now_kst()
    if SEARCH_CACHE_DB:
        try:
            cache_db.touch(path.stem, recent)
            data["recent_at"] = recent
        except members.MemberError as e:
            app.logger.warning("search_cache touch failed: %s", e)
        if not path.exists():   # 재시작 뒤라 예비 파일이 없으면 DB만으로 충분
            return
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["recent_at"] = recent
        write_json_atomic(path, raw)
        data["recent_at"] = raw["recent_at"]
    except (OSError, ValueError):
        app.logger.warning("recent_at update failed: %s", path.name)


def read_query():
    """q·c를 읽어서 검사. (q, c, 오류 응답 또는 None)"""
    q = (request.args.get("q") or "").strip()
    c = " ".join((request.args.get("c") or "").split())  # 원하는 조건 (선택)
    if not q:
        return q, c, (jsonify(error="검색어(q)를 입력하세요."), 400)
    if len(q) > 100:
        return q, c, (jsonify(error="검색어가 너무 길어요 (100자 이하)."), 400)
    if len(c) > 100:
        return q, c, (jsonify(error="조건이 너무 길어요 (100자 이하)."), 400)
    return q, c, None


def query_lock(path: Path) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(path.name, threading.Lock())


# ---------- 라우트 ----------

@app.after_request
def cors(resp):
    # GitHub Pages(heejintv.github.io)에서 온 요청만 허용. 다른 사이트는 브라우저가 차단
    # 예외: 내 PC에서 연 관리자 화면(localhost:5000)이 보고서 만들기·승인만 Render로 보냄 (토큰 헤더, 쿠키 없음)
    origin = request.headers.get("Origin")
    if origin == ALLOWED_ORIGIN or (origin in DEV_ORIGINS and request.path in REMOTE_REPORT_PATHS):
        resp.headers["Access-Control-Allow-Origin"] = origin
        # ngrok 무료 도메인의 경고 페이지를 건너뛰는 헤더를 브라우저가 보낼 수 있게 허용
        # Content-Type: 챗봇(/chat)이 JSON을 POST로 보냄, Authorization: 챗봇에 Supabase 로그인 토큰을 같이 보냄
        resp.headers["Access-Control-Allow-Headers"] = "ngrok-skip-browser-warning, Content-Type, Authorization"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE"   # DELETE: 관심 키워드 삭제
        resp.headers["Access-Control-Max-Age"] = "600"
        # GitHub Pages(공개 사이트)에서 http://localhost:5000 을 부를 때 크롬이 요구하는 헤더
        if request.headers.get("Access-Control-Request-Private-Network") == "true":
            resp.headers["Access-Control-Allow-Private-Network"] = "true"
    resp.headers["Vary"] = "Origin"
    return resp


# ---------- 오류도 JSON으로 (HTML 오류 페이지 대신. 화면은 data.error를 그대로 보여 줌) ----------

@app.errorhandler(404)
def not_found(e):
    return jsonify(error="요청 주소를 찾지 못했어요."), 404


@app.errorhandler(405)
def method_not_allowed(e):
    resp = jsonify(error="허용되지 않는 요청 방식이에요.")
    resp.status_code = 405
    allowed = getattr(e, "valid_methods", None)
    if allowed:
        resp.headers["Allow"] = ", ".join(allowed)
    return resp


@app.errorhandler(500)
def server_error(e):
    app.logger.error("500 %s %s: %s", request.method, request.path,
                     claude_errors.mask(str(getattr(e, "original_exception", e))))
    return jsonify(error="서버 오류가 났어요."), 500


@app.get("/health")
def health():
    # report: 이 서버에서 보고서를 만들 수 있는지 (내 PC에 Python 3.12가 없으면 관리자 화면이 Render로 보냄)
    return jsonify(ok=True, report=report_crew.available(), **limit_info())


@app.get("/")
def index():
    return send_from_directory(BASE_DIR, "index.html")


@app.get("/status.html")
def status_page():
    return send_from_directory(BASE_DIR, "status.html")


@app.get("/admin.html")
def admin_page():
    """화면 틀만 보냄 (데이터는 없음). 숫자는 /admin/stats가 admin에게만 줌."""
    return send_from_directory(BASE_DIR, "admin.html")


@app.get("/stats")
def stats_api():
    """모니터링 요약. 검색 API와 같은 CORS 규칙 + 허용하지 않은 출처는 거절."""
    origin = request.headers.get("Origin")
    if origin and origin not in LOCAL_ORIGINS:
        return jsonify(error="허용되지 않은 출처예요."), 403
    return jsonify(stats.summary())


@app.get("/config.js")
def config_js():
    return send_from_directory(BASE_DIR, "config.js")


@app.get("/intent.js")
def intent_js():
    return send_from_directory(BASE_DIR, "intent.js")


@app.get("/demo/<path:name>")
def demo_files(name):
    return send_from_directory(BASE_DIR / "demo", name)


HISTORY_ID = re.compile(r"^[0-9a-f]{32}$")


@app.get("/history")
def history():
    """최근 검색 목록 (최근 검색 순). DB(search_cache)에서 읽고, DB가 실패하면 cache/ 파일에서. 형식은 demo/index.json과 같다."""
    if SEARCH_CACHE_DB:
        try:
            return jsonify([{
                "query": r.get("query"),
                "condition": r.get("condition"),
                "file": f"{r.get('key')}.json",
                "searched_at": kst_text(r.get("searched_at")),
                "recent_at": kst_text(r.get("recent_at")) or kst_text(r.get("searched_at")),
                "count": r.get("product_count") or 0,
            } for r in cache_db.recent(30) if r.get("query") and HISTORY_ID.match(str(r.get("key")))])
        except members.MemberError as e:
            app.logger.warning("search_cache list failed (using files): %s", e)
    items = []
    for f in CACHE_DIR.glob("*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not data.get("query") or not isinstance(data.get("products"), list):
            continue
        if not data["products"]:   # 0개 결과는 조건이 있어도 목록에서 뺌
            continue
        searched = kst_text(data.get("searched_at"))
        recent = kst_text(data.get("recent_at")) or searched   # 저장된 결과로 다시 검색한 시각 (없으면 처음 검색 시각)
        items.append({
            "query": data["query"],
            "condition": data.get("condition"),
            "file": f.name,
            "searched_at": searched,
            "recent_at": recent,
            "count": len(data["products"]),
            "order": parse_time(recent).timestamp() if recent else 0,
        })
    items.sort(key=lambda m: m["order"], reverse=True)
    for m in items:
        m.pop("order")
    return jsonify(items[:30])


@app.get("/history/<name>")
def history_item(name):
    """저장된 검색 결과 하나. claude를 실행하지 않고 횟수도 차감하지 않는다."""
    key = name.removesuffix(".json")
    raw = read_cache(CACHE_DIR / f"{key}.json") if HISTORY_ID.match(key) else None
    if raw is None:
        return jsonify(error="저장된 검색 결과가 없어요."), 404
    data = polish_result(raw)
    data.pop("cost_usd", None)
    data.update(cached=True, **limit_info())
    return jsonify(data)


@app.get("/cached")
def cached():
    """공유 링크용: 검색어+조건의 저장된 결과만 돌려준다. 없으면 404 (새 검색은 절대 하지 않고 횟수도 차감 안 함)."""
    q = (request.args.get("q") or "").strip()
    c = " ".join((request.args.get("c") or "").split())
    if not q or len(q) > 100 or len(c) > 100:
        return jsonify(error="검색어를 확인해 주세요."), 400
    raw = read_cache(cache_path(q, c))
    if raw is None:
        return jsonify(error="저장된 결과가 없어요.", **limit_info()), 404
    data = polish_result(raw)
    data.pop("cost_usd", None)
    data.update(cached=True, **limit_info())
    return jsonify(data)


@app.get("/search")
def search():
    """새 검색 (회원 전용). 로그인 확인과 하루 한도 확인을 claude 실행 전에 한다."""
    origin = request.headers.get("Origin")
    if origin and origin not in LOCAL_ORIGINS:
        return jsonify(error="허용되지 않은 출처예요."), 403
    user, err = login_user()
    if err:
        return err
    q, c, err = read_query()
    if err:
        return err
    try:
        unlimited = is_unlimited(user)
    except members.MemberError as e:
        app.logger.warning("role check failed: %s", e)
        return jsonify(error=MEMBER_DOWN), 503
    path = cache_path(q, c)
    lock = query_lock(path)

    t0 = time.time()
    timings = {}
    record = lambda **kw: stats.record_request("search", (time.time() - t0) * 1000, query=q, **kw)  # noqa: E731
    done = lambda status, **kw: finish(user, "search", status, t0, query=q, exempt=unlimited, **kw)  # noqa: E731
    with lock:
        timings["cache"] = (time.time() - t0) * 1000
        raw = read_cache(path)   # 깨진 캐시는 None → 새로 검색해서 덮어씀
        if raw is not None:  # 캐시된 결과는 횟수 차감 없음
            data = polish_result(raw)   # 예전 캐시의 "~있음" 같은 끝맺음 다듬기
            touch_recent(path, data)
            data.pop("cost_usd", None)
            data.update(cached=True, **quota_info(unlimited, "search", None))
            record(cached=True)
            done("cached", engine=data.get("engine"))
            return jsonify(data)

        ticket, err = reserve(user, "search", unlimited)
        if err:
            if err[1] == 429:
                record(limited=True)
                done("limited")
            return err
        left = ticket.remaining if ticket else None

        engine = search_engine()
        try:
            data = perform_search(q, c, path, engine, timings=timings)
        except subprocess.TimeoutExpired:
            record(ok=False, code=504)
            done("timeout", engine=engine, ticket=ticket, error_kind="timeout")
            return jsonify(error=f"검색 시간이 {CLAUDE_TIMEOUT}초를 넘었어요. 다시 시도해 주세요."), 504
        except EngineError as e:  # 엔진(Gemini·claude) 한도 초과·로그인 오류 등은 이유를 화면에 보여줌
            app.logger.warning("search engine failed: %s (%s)", claude_errors.mask(str(e)), claude_errors.mask(str(e.__cause__)))
            record(ok=False, code=e.code)
            done("error", engine=engine, ticket=ticket, error_kind=claude_errors.error_kind(e))
            return jsonify(error=str(e)), 502
        except Exception as e:  # 실패한 결과는 캐시에 저장하지 않음
            app.logger.exception("search failed")
            record(ok=False)
            done("error", engine=engine, ticket=ticket, error_kind=claude_errors.error_kind(e))
            return jsonify(error="검색 중 오류가 났어요. 서버 로그를 확인하세요."), 502
        empty = not data.get("products")   # 0개: 횟수 차감 안 함 (status "empty"는 count_today에 안 셈)
        data.update(cached=False, **quota_info(unlimited, "search", left + 1 if empty and left is not None else left))
        log_steps(q, timings)
        record(steps=timings)
        done("empty" if empty else "ok", engine=engine, ticket=ticket, tokens=data.get("tokens"))
        return jsonify(data)


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.get("/search/stream")
def search_stream():
    """새 검색의 진행 단계를 실시간으로 보낸다 (Server-Sent Events).
    이벤트: start{id} → step{step, label, done, total} … → result{검색 결과} | error{error, status} | cancelled
    단계: cache(캐시 확인) → search(AI가 웹 검색 중) → links(링크 확인 중 3/5) → finalize(결과 정리 중)
    취소: POST /search/cancel/<id> 또는 연결을 끊으면 claude를 멈추고 하루 횟수에서 빼지 않는다.
    회원 전용: 로그인·등급 확인은 스트림을 열기 전에 (실패하면 JSON 401/503)."""
    origin = request.headers.get("Origin")
    if origin and origin not in LOCAL_ORIGINS:
        return jsonify(error="허용되지 않은 출처예요."), 403
    user, err = login_user()
    if err:
        return err
    q, c, err = read_query()
    if err:
        return err
    # 요청 정보가 필요한 판단은 여기서 (작업 스레드에는 request가 없음)
    try:
        unlimited = is_unlimited(user)
    except members.MemberError as e:
        app.logger.warning("role check failed: %s", e)
        return jsonify(error=MEMBER_DOWN), 503
    path = cache_path(q, c)
    job = Job()
    _jobs[job.id] = job

    def step(name, label, done=None, total=None):
        job.emit("step", {"step": name, "label": label, "done": done, "total": total})

    def worker():
        t0 = time.time()
        record = lambda **kw: stats.record_request("search", (time.time() - t0) * 1000, query=q, **kw)  # noqa: E731
        ticket = None
        engine = None
        tokens = None
        kind = None        # 실패 종류 (usage_logs.error_kind)
        status = "error"   # 사용 기록에 남길 결과 (ok·cached·limited·cancelled·timeout·error)
        timings = {}
        try:
            with query_lock(path):
                timings["cache"] = (time.time() - t0) * 1000
                step("cache", "캐시 확인")
                raw = read_cache(path)   # 깨진 캐시는 None → 새로 검색해서 덮어씀
                if raw is not None:
                    data = polish_result(raw)
                    touch_recent(path, data)   # 최근 검색 맨 앞으로
                    data.pop("cost_usd", None)
                    data.update(cached=True, **quota_info(unlimited, "search", None))
                    record(cached=True)
                    status, engine = "cached", data.get("engine")
                    job.emit("result", data)
                    return
                if job.cancel.is_set():
                    raise Cancelled()
                left = None
                if not unlimited:
                    try:
                        ticket = take_quota(user["id"], "search")   # Supabase 오류면 MemberError
                    except members.LimitReached as e:
                        record(limited=True)
                        status = "limited"
                        job.emit("error", {**limit_body("search", e.scope), "status": 429})
                        return
                    left = ticket.remaining
                engine = search_engine()
                data = perform_search(q, c, path, engine, step, job, timings)
                empty = not data.get("products")   # 0개: 횟수 차감 안 함
                data.update(cached=False, **quota_info(unlimited, "search", left + 1 if empty and left is not None else left))
                log_steps(q, timings)
                record(steps=timings)
                status = "empty" if empty else "ok"
                tokens = data.get("tokens")
                job.emit("result", data)
        except Cancelled:
            status = "cancelled"   # 취소된 검색은 status가 ok가 아니라 하루 횟수에 안 셈
            job.emit("cancelled", {"refunded": ticket is not None})
        except members.MemberError as e:
            kind = claude_errors.error_kind(e)
            app.logger.warning("quota check failed: %s", e)
            job.emit("error", {"error": MEMBER_DOWN, "status": 503})
        except subprocess.TimeoutExpired:
            record(ok=False, code=504)
            status = kind = "timeout"
            job.emit("error", {"error": f"검색 시간이 {CLAUDE_TIMEOUT}초를 넘었어요. 다시 시도해 주세요.", "status": 504})
        except EngineError as e:
            app.logger.warning("search engine failed: %s (%s)", claude_errors.mask(str(e)), claude_errors.mask(str(e.__cause__)))
            record(ok=False, code=e.code)
            kind = claude_errors.error_kind(e)
            job.emit("error", {"error": str(e), "status": 502})
        except Exception as e:
            app.logger.exception("search stream failed")
            record(ok=False)
            kind = claude_errors.error_kind(e)
            job.emit("error", {"error": "검색 중 오류가 났어요. 서버 로그를 확인하세요.", "status": 502})
        finally:
            finish(user, "search", status, t0, query=q, engine=engine, ticket=ticket, exempt=unlimited, tokens=tokens,
                   error_kind=kind)
            job.emit(None)   # 끝 표시
            _jobs.pop(job.id, None)

    threading.Thread(target=worker, daemon=True).start()

    def generate():
        finished = False
        try:
            yield sse("start", {"id": job.id})
            while True:
                try:
                    item = job.events.get(timeout=1)
                except queue.Empty:
                    yield ": ping\n\n"   # 연결 유지 + 끊겼는지 확인
                    continue
                if item is None:
                    finished = True
                    return
                yield sse(*item)
        finally:
            if not finished:   # 브라우저가 연결을 끊음 → 검색 취소
                job.cancel.set()

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/search/cancel/<job_id>")
def search_cancel(job_id):
    """진행 중인 스트림 검색 취소."""
    origin = request.headers.get("Origin")
    if origin and origin not in LOCAL_ORIGINS:
        return jsonify(error="허용되지 않은 출처예요."), 403
    job = _jobs.get(job_id)
    if job:
        job.cancel.set()
    return jsonify(ok=bool(job))


@app.post("/chat")
def chat_api():
    """상담 챗봇. 받은 검색 결과 안에서만 답한다 (웹 검색 안 함)."""
    # 다른 사이트가 몰래 보내는 요청 막기: 허용한 출처만, JSON만 받음
    # (JSON POST는 브라우저가 CORS 사전 확인을 하므로 허용 안 된 사이트는 요청 자체가 안 옴)
    origin = request.headers.get("Origin")
    if origin and origin not in LOCAL_ORIGINS:
        return jsonify(error="허용되지 않은 출처예요."), 403
    # 로그인 확인: Gemini를 부르기 전에 막는다. 확인된 사용자는 g.user_id에 넣어 둠
    user, err = login_user()
    if err:
        return err
    if not request.is_json:
        return jsonify(error="JSON으로 보내 주세요."), 415
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(error="요청 형식이 잘못됐어요."), 400

    question = " ".join(str(body.get("question") or "").split())
    if not question:
        return jsonify(error="질문을 입력하세요."), 400
    if len(question) > chat.MAX_QUESTION:
        return jsonify(error=f"질문이 너무 길어요 ({chat.MAX_QUESTION}자 이하)."), 400
    compare = body.get("mode") == "compare"   # 찜 목록 1:1 비교: 두 상품만 받아서 답함
    if compare:
        results = chat.clean_compare(body.get("results"))
        if results is None:
            return jsonify(error="비교할 상품 2개를 보내주세요."), 400
        history = []   # 비교 질문은 이전 대화와 섞지 않음
    else:
        results = chat.clean_results(body.get("results"))
        if results is None:
            return jsonify(error="먼저 상품을 검색해주세요."), 400
        history = chat.clean_history(body.get("history"))

    kind = "compare" if compare else "chat"
    t0 = time.time()
    record = lambda **kw: stats.record_request(kind, (time.time() - t0) * 1000, **kw)  # noqa: E731
    # 사용 기록의 query에는 질문 원문(300자까지)을 남김 (서비스 개선용, 로그인 창에서 안내)
    topic = question
    try:
        unlimited = is_unlimited(user)
    except members.MemberError as e:
        app.logger.warning("role check failed: %s", e)
        return jsonify(error=MEMBER_DOWN), 503
    ticket, err = reserve(user, "chat", unlimited)
    if err:
        if err[1] == 429:
            record(limited=True)
            finish(user, kind, "limited", t0, query=topic, exempt=unlimited)
        return err
    info = quota_info(unlimited, "chat", ticket.remaining if ticket else None)

    try:
        out = chat.answer(question, results, history, compare)
    except EngineError as e:
        app.logger.warning("chat failed: %s (%s)", claude_errors.mask(str(e)), claude_errors.mask(str(e.__cause__)))
        status = 503 if str(e) == chat.BUSY_MESSAGE else 502
        record(ok=False, code=e.code)
        finish(user, kind, "error", t0, query=topic, engine=chat.chat_engine(), ticket=ticket, exempt=unlimited)
        return jsonify(error=str(e), **info), status
    except Exception:
        app.logger.exception("chat failed")
        record(ok=False)
        finish(user, kind, "error", t0, query=topic, engine=chat.chat_engine(), ticket=ticket, exempt=unlimited)
        return jsonify(error="답변 중 오류가 났어요. 잠시 후 다시 시도해주세요.", **info), 502
    if out.get("reasons_fixed"):
        app.logger.info("chat compare: 이유 %d줄을 일반 장점 문장으로 바꿈", out["reasons_fixed"])
    if out["fallback"]:
        app.logger.info("chat: gemini busy → claude로 재시도함")
    record()
    finish(user, kind, "ok", t0, query=topic, engine=out.get("engine") or chat.chat_engine(),
           ticket=ticket, exempt=unlimited, tokens=out.get("tokens"))
    return jsonify(**out, **info)


def _member_post():
    """⚡ API 공통 검사: 출처 → 로그인 → JSON. (사용자, 본문, None) 또는 (None, None, 오류 응답)."""
    origin = request.headers.get("Origin")
    if origin and origin not in LOCAL_ORIGINS:
        return None, None, (jsonify(error="허용되지 않은 출처예요."), 403)
    user, err = login_user()
    if err:
        return None, None, err
    if not request.is_json:
        return None, None, (jsonify(error="JSON으로 보내 주세요."), 415)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return None, None, (jsonify(error="요청 형식이 잘못됐어요."), 400)
    return user, body, None


@app.post("/chat/action/step")
def chat_action_step():
    """⚡ 명령 한 걸음 (LangGraph, react_graph.py). 서버가 대화 상태를 체크포인트(MemorySaver)로 들고 있음.
    - 새 명령: {sentence, recent, results, query, favorites, removed} → 상담 하루 한도 1회, cmd(thread_id) 발급
    - 이어 가기: {cmd, resume} → Command(resume=resume)로 멈췄던 노드(wait_client·approve)부터
    응답: {"type": "interrupt", "pending": {kind, call, product?}} (화면이 실행·승인) 또는 {"type": "text", "text"} (끝)
          + trail(지난 노드 순서), effects(AI 비교 창 열기 등)"""
    user, body, err = _member_post()
    if err:
        return err
    cmd = body.get("cmd")
    first = not cmd
    t0 = time.time()
    record = lambda **kw: stats.record_request("chat", (time.time() - t0) * 1000, **kw)  # noqa: E731
    ticket, info, unlimited, topic = None, {}, False, None
    if first:
        sentence = " ".join(str(body.get("sentence") or "").split())
        if not sentence:
            return jsonify(error="문장을 입력하세요."), 400
        if len(sentence) > actions.MAX_SENTENCE:
            return jsonify(error=f"문장이 너무 길어요 ({actions.MAX_SENTENCE}자 이하)."), 400
        topic = "[실행] " + sentence
        try:
            unlimited = is_unlimited(user)
        except members.MemberError as e:
            app.logger.warning("role check failed: %s", e)
            return jsonify(error=MEMBER_DOWN), 503
        ticket, err = reserve(user, "chat", unlimited)   # 명령 하나에 상담 1회
        if err:
            if err[1] == 429:
                record(limited=True)
                finish(user, "chat", "limited", t0, query=topic, exempt=unlimited)
            return err
        info = quota_info(unlimited, "chat", ticket.remaining if ticket else None)
        cmd = actions.commands.start(user["id"])
        inp = react_graph.initial_state(sentence, user["id"], body.get("recent"), body.get("results"), body.get("query"),
                                        body.get("favorites"), body.get("removed"), DAILY_LIMIT)
    else:
        why = actions.commands.check(cmd, user["id"])
        if why:
            return jsonify(error=why, stop=True), 403
        try:
            inp = react_graph.resume(react_graph.clean_resume(body.get("resume")))
        except ValueError as e:
            return jsonify(error=str(e)), 400
    try:
        out = react_graph.run(inp, cmd)
    except Exception as e:
        app.logger.warning("chat action step failed: %s (%s)", claude_errors.mask(str(e)),
                           claude_errors.mask(str(getattr(e, "__cause__", None))))
        tools = react_graph.tools_of(cmd)
        actions.commands.drop(cmd)
        if first:
            record(ok=False, code=getattr(e, "code", None))
            finish(user, "chat", "error", t0, query=topic, engine="gemini", ticket=ticket, exempt=unlimited,
                   outcome="error", tools=tools)
        else:
            finish_action(cmd, "error", tools)
        return jsonify(error=actions.FAIL_MESSAGE, stop=True, **info), 502
    tools = out.pop("tools", [])
    outcome = out.pop("outcome", None)   # 끝났을 때만 있음
    if first:
        record()
        log_id = secrets.token_hex(8)
        thread = finish(user, "chat", "ok", t0, query=topic, engine="gemini", ticket=ticket, exempt=unlimited,
                        tokens=out["tokens"] or None, outcome=outcome or "waiting", log_id=log_id, tools=tools)
        if not outcome:   # 화면을 기다림: 끝날 때 outcome을 고침
            _action_logs[cmd] = (log_id, thread)
            while len(_action_logs) > MAX_ACTION_LOGS:
                _action_logs.pop(next(iter(_action_logs)), None)
    elif outcome:
        finish_action(cmd, outcome, tools)
    if out.pop("done"):
        actions.commands.drop(cmd)   # 체크포인트도 지움
    out.pop("tokens", None)
    return jsonify(**out, cmd=cmd, **info)


@app.get("/me")
def me():
    """로그인한 사람의 등급과 오늘 남은 횟수 (헤더의 "오늘 검색 3/5")."""
    origin = request.headers.get("Origin")
    if origin and origin not in LOCAL_ORIGINS:
        return jsonify(error="허용되지 않은 출처예요."), 403
    user, err = login_user()
    if err:
        return err
    try:
        role = members.get_role(user["id"])
        unlimited = is_local_request() or role == "admin"
        out = {"email": user["email"], "role": role, "unlimited": unlimited}
        for kind, limit in LIMITS.items():
            used = members.quota.used(user["id"], kind)
            out[kind] = {"used": used, "limit": None if unlimited else limit,
                         "remaining": None if unlimited else max(0, limit - used)}
        if not unlimited:   # 서버 전체 새 검색이 다 떨어졌는지 (헤더에 "오늘 검색 소진")
            g_used = members.quota.used(None, "search")
            out["global_search"] = {"used": g_used, "limit": GLOBAL_SEARCH_LIMIT,
                                    "remaining": max(0, GLOBAL_SEARCH_LIMIT - g_used)}
    except members.MemberError as e:
        app.logger.warning("me failed: %s", e)
        return jsonify(error=MEMBER_DOWN), 503
    return jsonify(out)


# ---------- 관심 상품 핫딜 알림 (watch.py) ----------
# n8n용: GET /watch/keywords, POST /watch/alerts — 헤더 X-Watch-Token = 환경변수 WATCH_CRON_TOKEN
# 로그인 사용자용: /watch/my/keywords (목록·추가·삭제), /watch/my/alerts (목록·읽음·삭제)
# 삭제는 본인 것만 (모든 조회·수정에 user_id=eq.<로그인한 사람>), 알림은 deleted_at만 채움 (같은 글로 다시 안 생김)

WATCH_TOKEN_MIN = 32


def _watch_denied():
    """X-Watch-Token이 WATCH_CRON_TOKEN과 같은지. 설정이 없거나 짧으면 기능을 끔 (503)."""
    want = (os.environ.get("WATCH_CRON_TOKEN") or "").strip().encode()
    if len(want) < WATCH_TOKEN_MIN:
        return jsonify(error="핫딜 알림이 설정되지 않았어요."), 503
    got = request.headers.get("X-Watch-Token", "").strip().encode("utf-8", "replace")
    if not hmac.compare_digest(got, want):
        return jsonify(error="권한이 없어요."), 401
    return None


def _watch_user():
    """출처·로그인 확인 → (사용자, None) 또는 (None, 오류 응답)."""
    origin = request.headers.get("Origin")
    if origin and origin not in LOCAL_ORIGINS:
        return None, (jsonify(error="허용되지 않은 출처예요."), 403)
    return login_user()


def _watch_call(fn):
    """watch 함수 실행: 입력 오류는 400, Supabase 오류는 503."""
    try:
        return fn(), None
    except watch.WatchError as e:
        return None, (jsonify(error=str(e)), 400)
    except members.MemberError as e:
        app.logger.warning("watch failed: %s", e)
        return None, (jsonify(error=MEMBER_DOWN), 503)


@app.get("/watch/keywords")
def watch_all_keywords():
    """n8n용: 모든 사용자의 관심 키워드 (중복 없이, user_id·이메일 없이)."""
    denied = _watch_denied()
    if denied:
        return denied
    kws, err = _watch_call(watch.all_keywords)
    return err or jsonify(keywords=kws)


@app.post("/watch/alerts")
def watch_post_alert():
    """n8n용: {keyword, title, link, posted_at} → 그 키워드를 등록한 사용자마다 알림 저장."""
    denied = _watch_denied()
    if denied:
        return denied
    out, err = _watch_call(lambda: watch.save_alert(watch.clean_alert(request.get_json(silent=True))))
    if err:
        return err
    try:   # 읽은 지·지운 지 30일 지난 알림 정리 (실패해도 알림 저장 결과는 그대로)
        out["purged"] = watch.purge_old()
    except members.MemberError as e:
        app.logger.warning("watch purge failed: %s", e)
    return jsonify(ok=True, **out)


@app.get("/watch/my/keywords")
def watch_my_keywords():
    user, err = _watch_user()
    if err:
        return err
    rows, err = _watch_call(lambda: watch.list_keywords(user["id"]))
    return err or jsonify(keywords=rows, max=watch.MAX_KEYWORDS)


@app.post("/watch/my/keywords")
def watch_add_keyword():
    user, err = _watch_user()
    if err:
        return err
    body = request.get_json(silent=True)
    out, err = _watch_call(lambda: watch.add_keyword(user["id"], (body or {}).get("keyword") if isinstance(body, dict) else None))
    if err:
        return err
    row, added = out
    return jsonify(ok=True, keyword=row, added=added), (201 if added else 200)


@app.get("/watch/my/keywords/<int:keyword_id>/alerts")
def watch_keyword_alert_count(keyword_id):
    """키워드 삭제 확인용: 그 키워드의 (지우지 않은) 내 알림 수."""
    user, err = _watch_user()
    if err:
        return err
    kw, err = _watch_call(lambda: watch.get_keyword(user["id"], keyword_id))
    if err:
        return err
    if not kw:
        return jsonify(error="키워드를 찾지 못했어요."), 404
    n, err = _watch_call(lambda: watch.count_alerts(user["id"], keyword=kw["keyword"]))
    return err or jsonify(keyword=kw["keyword"], count=n)


@app.delete("/watch/my/keywords/<int:keyword_id>")
def watch_remove_keyword(keyword_id):
    """?with_alerts=1이면 그 키워드의 내 알림도 같이 지움 ([같이 지우기]), 없으면 알림은 남김."""
    user, err = _watch_user()
    if err:
        return err
    with_alerts = request.args.get("with_alerts") == "1"
    out, err = _watch_call(lambda: watch.remove_keyword(user["id"], keyword_id=keyword_id, with_alerts=with_alerts))
    if err:
        return err
    n, alerts = out
    return (jsonify(ok=True, removed=n, alerts_removed=alerts), 200) if n else (jsonify(error="키워드를 찾지 못했어요."), 404)


@app.delete("/watch/my/alerts/<int:alert_id>")
def watch_delete_alert(alert_id):
    user, err = _watch_user()
    if err:
        return err
    n, err = _watch_call(lambda: watch.delete_alerts(user["id"], ids=[alert_id]))
    if err:
        return err
    return (jsonify(ok=True, removed=n), 200) if n else (jsonify(error="알림을 찾지 못했어요."), 404)


@app.post("/watch/my/alerts/<int:alert_id>/query")
def watch_alert_query(alert_id):
    """[Pickit으로 비교하기] 검색어: 내 알림 제목 → Gemini로 "브랜드 + 상품 종류" 2~4단어 (같은 제목은 기억).
    아무 문장이나 Gemini로 보내지 못하게 내 알림 id만 받음. 실패하면 query=null → 화면이 규칙으로 정리."""
    user, err = _watch_user()
    if err:
        return err
    alert, err = _watch_call(lambda: watch.get_alert(user["id"], alert_id))
    if err:
        return err
    if not alert:
        return jsonify(error="알림을 찾지 못했어요."), 404
    if alert.get("search_query"):   # 알림을 저장할 때 미리 만들어 둔 검색어
        return jsonify(query=alert["search_query"], cached=True)
    query, cached = watch.short_query(alert["title"])
    if query is None:
        app.logger.info("watch query fallback (alert %s)", alert_id)
    else:
        watch.save_query(user["id"], alert_id, query)
    return jsonify(query=query, cached=cached)


@app.post("/watch/my/alerts/delete-read")
def watch_delete_read():
    """[읽은 알림 지우기]: 내 알림 중 읽은 것 전부."""
    user, err = _watch_user()
    if err:
        return err
    n, err = _watch_call(lambda: watch.delete_alerts(user["id"], read_only=True))
    return err or jsonify(ok=True, removed=n)


@app.get("/watch/my/alerts")
def watch_my_alerts():
    user, err = _watch_user()
    if err:
        return err
    out, err = _watch_call(lambda: watch.list_alerts(user["id"]))
    if err:
        return err
    alerts, unread = out
    return jsonify(alerts=alerts, unread=unread)


@app.post("/watch/my/alerts/read")
def watch_read_alerts():
    """{ids: [1,2]} → 그 알림만, ids가 없으면 안 읽은 알림 전부 읽음 처리."""
    user, err = _watch_user()
    if err:
        return err
    body = request.get_json(silent=True)
    ids = body.get("ids") if isinstance(body, dict) else None
    if ids is not None and (not isinstance(ids, list) or len(ids) > 100
                            or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids)):
        return jsonify(error="ids는 숫자 목록이어야 해요."), 400
    n, err = _watch_call(lambda: watch.mark_read(user["id"], ids or None))
    return err or jsonify(ok=True, updated=n)


def require_admin():
    """출처·토큰 확인 → profiles.role이 admin인지 새로 확인. 통과하면 None, 아니면 오류 응답."""
    origin = request.headers.get("Origin")
    if origin and origin not in LOCAL_ORIGINS:
        return jsonify(error="허용되지 않은 출처예요."), 403
    user, err = login_user()
    if err:
        return err
    try:
        role = members.get_role(user["id"], fresh=True)   # 권한이 막 바뀌었어도 바로 반영
    except members.MemberError as e:
        app.logger.warning("admin role check failed: %s", e)
        return jsonify(error=MEMBER_DOWN), 503
    if role != "admin":
        return jsonify(error="관리자만 볼 수 있어요."), 403
    return None


CHECK_TIMEOUT = 60   # 초. /admin/claude-check의 짧은 claude -p 호출


def _run_check(cmd: list[str], timeout: int) -> tuple[bool, str, str]:
    """명령 하나 실행 → (성공, 원인 종류, stdout). 실패는 가린 끝부분만 로그에 남김."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=BASE_DIR)
    except FileNotFoundError:
        return False, "not_installed", ""
    except subprocess.TimeoutExpired:
        return False, "timeout", ""
    ok = proc.returncode == 0
    if ok and "-p" in cmd:
        try:
            ok = not json.loads(proc.stdout).get("is_error")
        except (json.JSONDecodeError, AttributeError):
            ok = False
    if ok:
        return True, "", proc.stdout
    kind = claude_errors.classify(proc.stderr, proc.stdout)
    app.logger.warning("claude-check 실패 (%s, 코드 %s, 종류 %s) stderr=[%s] stdout=[%s]", cmd[1],
                       proc.returncode, kind, claude_errors.tail(proc.stderr), claude_errors.tail(proc.stdout))
    return False, kind, ""


@app.get("/admin/claude-check")
def admin_claude_check():
    """admin 전용: claude --version + 아주 짧은 claude -p 한 번으로 토큰이 살아 있는지 확인.
    답변 내용은 돌려주지 않고 성공/실패와 원인 종류(auth·limit·timeout·other·not_installed)만."""
    err = require_admin()
    if err:
        return err
    out = {}
    ok, kind, text = _run_check([claude_bin(), "--version"], 15)
    m = re.search(r"\d+\.\d+\.\d+", text)
    out["version"] = {"ok": ok, "error": kind or None, "value": m.group(0) if m else None}
    t = time.time()
    ok, kind, _ = _run_check([claude_bin(), "-p", "OK라고만 답해.", "--tools", "", "--output-format", "json"],
                             CHECK_TIMEOUT) if ok else (False, kind, "")
    out["prompt"] = {"ok": ok, "error": kind or None, "ms": round((time.time() - t) * 1000)}
    out["ok"] = out["version"]["ok"] and out["prompt"]["ok"]
    resp = jsonify(out)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/admin/gemini-check")
def admin_gemini_check():
    """admin 전용: 짧은 Gemini 호출 한 번 → {ok, mode(direct|proxy), model, ms, error(종류), message}. 답변 내용은 안 돌려줌."""
    err = require_admin()
    if err:
        return err
    out = gemini.check()
    if not out["ok"]:
        app.logger.warning("gemini-check 실패 (%s, 종류 %s): %s", out["mode"], out["error"], out["message"])
    resp = jsonify(out)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/admin/shop-check")
def admin_shop_check():
    """admin 전용: 다나와 상품 페이지 하나를 직접/중계(Apps Script)로 열어
    {url, direct: {result, rating_ok, ms}, proxy: {…}, proxy_in_search}. 페이지 내용·비밀값은 안 돌려줌."""
    err = require_admin()
    if err:
        return err
    out = links.shop_check()
    app.logger.info("shop-check 직접 %s · 중계 %s", out["direct"]["result"], out["proxy"]["result"])
    resp = jsonify(out)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/admin/stats")
def admin_stats_api():
    """관리자 대시보드 데이터. 토큰 확인 → profiles.role이 admin인지 새로 확인 → SERVICE 키로 읽어서 정리.
    ?period=today|7d|30d (기본 today), ?q=이메일 일부 (순위·최근 기록에 적용)"""
    err = require_admin()
    if err:
        return err

    period = request.args.get("period") or "today"
    if period not in admin_stats.PERIODS:
        return jsonify(error="기간은 today, 7d, 30d 중 하나예요."), 400
    q = " ".join((request.args.get("q") or "").split())[:100]
    now = datetime.now(admin_stats.KST)
    try:
        rows, truncated = members.usage_since(admin_stats.fetch_start(now, period).isoformat())
        total = members.count_rows("profiles")
    except members.MemberError as e:
        app.logger.warning("admin stats failed: %s", e)
        return jsonify(error=MEMBER_DOWN), 503
    out = admin_stats.build(rows, total, now, period, q, gemini_limit=GEMINI_DAILY_LIMIT,
                            global_limit=GLOBAL_SEARCH_LIMIT, truncated=truncated)
    resp = jsonify(out)
    resp.headers["Cache-Control"] = "no-store"   # 관리자 데이터는 브라우저·중간 서버에 남기지 않음
    return resp


# ---------- 일일 운영 보고서 (admin 전용) ----------
# 초안은 Supabase reports에도 저장 (source: manual·auto)
# 만드는 데 몇 분 걸릴 수 있어 뒤에서 돌리고 화면이 GET으로 상태를 물어봄. 워커가 1개라 메모리에 하나만 둠

REPORT_DIR = stats.LOG_DIR / "reports"   # 승인한 보고서 (Render 무료는 임시 디스크라 재시작하면 사라짐)
BLOCKED = "틀린 숫자가 있어 저장할 수 없어요"
_report_lock = threading.Lock()
NO_DRAFT = "승인할 초안이 없거나 바뀌었어요. 다시 확인해 주세요."
_report: dict = {"state": "none"}        # none | running | draft | approved | error


def _polished(report: dict | None) -> dict | None:
    """보여 줄 때만 AI 요약 끝맺음을 해요체로 (저장된 원문·검증 값은 그대로, 복사본만 바꿈)."""
    draft = (report or {}).get("draft")
    if not isinstance(draft, dict) or not isinstance(draft.get("summary"), list):
        return report
    return {**report, "draft": {**draft, "summary": daily_report.polite_summary(draft["summary"])}}


def _report_response(status: int = 200):
    with _report_lock:
        resp = jsonify(_polished(_report))
    resp.status_code = status
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _build_report(report_id: str, day=None) -> dict:
    """집계 → Crew. day: 집계할 날짜 (None이면 어제, 오늘이면 지금 시각까지). 실패하면 state=error."""
    try:
        now = datetime.now(KST)
        start, end = daily_report.period(now, day)
        rows, truncated = members.usage_between(start, end)
        agg = daily_report.build(rows, daily_report.load_events(start, end), now, truncated, GEMINI_DAILY_LIMIT, day)
        return {"state": "draft", "id": report_id, "aggregates": agg, **report_crew.run(agg)}
    except members.MemberError as e:
        app.logger.warning("report failed: %s", e)
        return {"state": "error", "id": report_id, "error": MEMBER_DOWN, "reason": "db"}
    except EngineError as e:
        app.logger.warning("report failed: %s", e)
        reason = ("crewai" if str(e) == report_crew.UNAVAILABLE else "other" if "report-rules.md" in str(e)
                  else "gemini_location" if e.kind == "location"
                  else "gemini_key" if e.code in (401, 403) or "GEMINI_API_KEY" in str(e) else "gemini")
        return {"state": "error", "id": report_id, "error": str(e), "reason": reason}
    except Exception:
        app.logger.exception("report failed")
        return {"state": "error", "id": report_id, "error": "보고서를 만들지 못했어요. 서버 로그를 확인하세요.",
                "reason": "other"}


def _no_data(out: dict) -> str | None:
    return "no_data" if out["aggregates"].get("no_usage") else None


def _run_day(day=None) -> str:
    return (day or daily_report.yesterday(datetime.now(KST))[0].date()).isoformat()


def _save_report(out: dict, source: str) -> int | None:
    """초안을 Supabase reports에 저장 → None(성공) 또는 오류 코드(모르면 0)."""
    body = {k: v for k, v in out.items() if k not in ("state", "id")}
    try:
        members.save_report(out["id"], out["aggregates"]["date"], source, body)
    except members.MemberError as e:
        app.logger.warning("report save failed: %s", e)
        return e.code or 0
    return None


def _make_report(report_id: str, day=None, save: bool = False) -> None:
    """관리자 화면·명령의 보고서. save: Supabase에도 저장 (실패해도 초안은 화면에 보임)."""
    global _report
    out = _build_report(report_id, day)
    reason = out.pop("reason", None)
    ok, detail = out["state"] == "draft", None
    if ok and daily_report.has_mismatch(out):   # 틀린 숫자가 남은 초안은 보여 주기만 하고 저장·승인 안 함
        ok, reason, out["blocked"] = False, "mismatch", BLOCKED
        detail = daily_report.mismatches(out["checks"], out["aggregates"])
    elif ok and save:
        out["saved"] = _save_report(out, "manual") is None
        reason = "save" if not out["saved"] else _no_data(out)
    if save:   # 관리자 화면에서 만든 것만 실행 로그에 (명령으로 만든 것은 저장하지 않으므로 뺌)
        members.log_run("manual", "ok" if ok else "failed", reason, _run_day(day), *([detail] if detail else []))
    with _report_lock:
        _report = out


@app.get("/admin/report")
def admin_report_get():
    """지금 보고서 상태 (만드는 중·초안·승인됨·오류)."""
    return require_admin() or _report_response()


@app.post("/admin/report")
def admin_report_make():
    """{date?} 보고서 만들기·다시 만들기 (date 기본 어제). 만드는 중이면 409, crewai가 없으면 503."""
    global _report
    err = require_admin()
    if err:
        return err
    body = request.get_json(silent=True)
    try:
        day = daily_report.parse_day(body.get("date") if isinstance(body, dict) else None)
        daily_report.period(datetime.now(KST), day)   # 미래 날짜 거르기
    except ValueError as e:
        return jsonify(error=str(e)), 400
    if not report_crew.available():   # 내 PC Python 3.14 등. 기록을 읽기 전에 안내
        members.log_run("manual", "failed", "crewai", _run_day(day))
        return jsonify(error=report_crew.UNAVAILABLE), 503
    with _report_lock:
        busy = "running" in (_report["state"], _cron["state"])
    if busy:
        members.log_run("manual", "skipped", "busy", _run_day(day))
        return jsonify(error="보고서를 만드는 중이에요. 잠시만 기다려 주세요."), 409
    with _report_lock:
        if "running" in (_report["state"], _cron["state"]):   # 그사이 시작됨
            return jsonify(error="보고서를 만드는 중이에요. 잠시만 기다려 주세요."), 409
        report_id = secrets.token_hex(8)
        _report = {"state": "running", "id": report_id}
    if ASYNC_LOG:
        threading.Thread(target=_make_report, args=(report_id, day, True), daemon=True).start()
    else:
        _make_report(report_id, day, True)
    return _report_response(202)


@app.post("/admin/report/approve")
def admin_report_approve():
    """{id}의 초안을 승인하고 logs/reports/report-날짜[-진행중-시각].json에 저장. 그 사이 다시 만들어졌으면 409.
    메모리의 초안이 아니면 Supabase의 자동 보고서에서 찾아 승인."""
    global _report
    err = require_admin()
    if err:
        return err
    body = request.get_json(silent=True)
    report_id = body.get("id") if isinstance(body, dict) else None
    with _report_lock:
        mine = _report["state"] == "draft" and report_id == _report["id"]
    if not mine:
        return _approve_auto(report_id)
    with _report_lock:
        if _report["state"] != "draft" or report_id != _report["id"]:
            return jsonify(error=NO_DRAFT), 409
        if daily_report.has_mismatch(_report):
            return jsonify(error=BLOCKED), 409
        done = {**_report, "state": "approved", "approved_at": now_kst()}
        try:
            REPORT_DIR.mkdir(parents=True, exist_ok=True)
            agg = done["aggregates"]   # 진행 중(오늘) 보고서는 시각도 붙여 하루 전체 보고서와 섞이지 않게
            at = f"-진행중-{agg['generated_at'][11:16].replace(':', '')}" if agg["label"] else ""
            path = REPORT_DIR / f"report-{agg['date']}{at}.json"
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(done, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)
        except OSError as e:
            app.logger.warning("report save failed: %s", e)
            return jsonify(error="보고서를 저장하지 못했어요."), 500
        _report = done
    if done.get("saved"):
        try:
            members.approve_report(report_id, "manual", done["approved_at"])
        except members.MemberError as e:
            app.logger.warning("report approve save failed: %s", e)
    return _report_response()


def _auto_view(row: dict) -> dict:
    """reports 한 줄 → 화면이 쓰는 보고서 모양."""
    return {**(_polished(row.get("report")) or {}), "state": row["status"], "id": row["id"],
            "created_at": row.get("created_at"), "approved_at": row.get("approved_at")}


def _approve_auto(report_id):
    row = None
    if isinstance(report_id, str) and re.fullmatch(r"[0-9a-f]{16}", report_id):
        try:
            old = members.get_report(report_id)
            if old and old.get("source") == "auto" and daily_report.has_mismatch(old.get("report") or {}):
                return jsonify(error=BLOCKED), 409
            row = members.approve_report(report_id, "auto", now_kst())
        except members.MemberError as e:
            app.logger.warning("report approve failed: %s", e)
            return jsonify(error=MEMBER_DOWN), 503
    if not row:
        return jsonify(error=NO_DRAFT), 409
    resp = jsonify(_auto_view(row))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/admin/report/auto")
def admin_report_auto():
    """오늘 아침 자동 보고서 (어제 날짜, Supabase reports). 없으면 마지막 성공본(stale), 그것도 없으면 state=none."""
    err = require_admin()
    if err:
        return err
    day = daily_report.yesterday(datetime.now(KST))[0].date().isoformat()
    try:
        row = members.auto_report(day)
        if row and daily_report.has_mismatch(row.get("report") or {}):   # 예전에 저장된 불일치 초안은 성공본이 아님
            row = None
        stale = row is None
        if stale:   # 오늘 것이 없으면 마지막 성공본
            row = next((r for r in members.recent_auto_reports() if not daily_report.has_mismatch(r.get("report") or {})), None)
    except members.MemberError as e:
        app.logger.warning("auto report failed: %s", e)
        return jsonify(error="자동 보고서를 불러오지 못했어요. (reports 테이블을 확인하세요)"), 503
    resp = jsonify({**_auto_view(row), "stale": stale} if row else {"state": "none"})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/admin/report/runs")
def admin_report_runs():
    """가장 최근 실행 표시 {auto: {text, warn}, manual: {text, warn}} (report_runs)."""
    err = require_admin()
    if err:
        return err
    now, out = datetime.now(KST), {}
    try:
        for source in ("auto", "manual"):
            latest = members.last_run(source)
            ok = latest if latest and latest.get("status") == "ok" else members.last_run(source, "ok") if latest else None
            out[source] = daily_report.run_summary(latest, ok, now, below=source == "auto")
    except members.MemberError as e:
        app.logger.warning("report runs failed: %s", e)
        return jsonify(error="실행 기록을 불러오지 못했어요. (report_runs 테이블을 확인하세요)"), 503
    return _cron_response(out)


@app.post("/admin/report/evidence")
def admin_report_evidence():
    """{date, key, until?, text?} 근거 숫자를 만든 usage_logs 기록 최대 10건 (개인정보 가림).
    검색어가 접속 로그에 남지 않게 POST 본문으로 받음."""
    err = require_admin()
    if err:
        return err
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    key, text = body.get("key"), body.get("text")
    try:
        day = daily_report.parse_day(body.get("date"))
        if day is None or not isinstance(key, str) or not (text is None or isinstance(text, str)):
            raise ValueError("요청 형식이 잘못됐어요.")
        start, end = daily_report.evidence_period(day, body.get("until"), datetime.now(KST))
        if daily_report._evidence_filter(key, text) is None:
            return _cron_response({"error": "이 숫자는 원본 기록이 없어요 (설정값)."}, 404)
        rows, truncated = members.usage_between(start, end)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    except members.MemberError as e:
        app.logger.warning("report evidence failed: %s", e)
        return jsonify(error=MEMBER_DOWN), 503
    return _cron_response({**daily_report.evidence(rows, key, start, end, text), "truncated": truncated})


# ---------- 매일 자동 보고서 (GitHub Actions → /admin/report/cron) ----------

CRON_TOKEN_MIN = 32
_cron: dict = {"state": "none"}   # none | running | done | error. 보고서 내용은 넣지 않음 (Actions 로그는 공개)


def _cron_denied():
    """X-Report-Cron-Token이 환경변수 REPORT_CRON_TOKEN과 같은지. 설정이 없거나 짧으면 기능을 끔."""
    want = (os.environ.get("REPORT_CRON_TOKEN") or "").strip().encode()
    if len(want) < CRON_TOKEN_MIN:
        return jsonify(error="자동 보고서가 설정되지 않았어요."), 503
    got = request.headers.get("X-Report-Cron-Token", "").strip().encode("utf-8", "replace")
    if not hmac.compare_digest(got, want):
        return jsonify(error="권한이 없어요."), 401
    return None


def _cron_response(body: dict, status: int = 200):
    resp = jsonify(body)
    resp.status_code = status
    resp.headers["Cache-Control"] = "no-store"
    return resp


DENIED_LOG_SEC = 600   # 틀린 토큰 기록은 10분에 한 번만 (아무나 부를 수 있는 주소라 기록이 쌓이지 않게)
_denied_at = float("-inf")


def _log_denied() -> None:
    global _denied_at
    with _report_lock:
        if time.monotonic() - _denied_at < DENIED_LOG_SEC:
            return
        _denied_at = time.monotonic()
    members.log_run("auto", "failed", "token", _run_day())


def _run_cron(day) -> None:
    global _cron
    state, run, detail = "error", ("failed", "other"), []
    try:
        out = _build_report(secrets.token_hex(8), day)
        if out["state"] != "draft":
            run = ("failed", out["reason"])
        elif daily_report.has_mismatch(out):   # 저장하지 않음 → 카드는 지난 성공본 유지
            run = ("failed", "mismatch")
            detail = [daily_report.mismatches(out["checks"], out["aggregates"])]
        else:
            code = _save_report(out, "auto")
            if code in (None, 409):   # 409: 이미 저장돼 있음
                state, run = "done", ("ok", _no_data(out)) if code is None else ("skipped", "exists")
            else:
                run = ("failed", "save")
    finally:
        members.log_run("auto", *run, day.isoformat(), *detail)
        with _report_lock:
            _cron = {"state": state, "date": day.isoformat()}


@app.get("/admin/report/cron")
def admin_report_cron_state():
    """자동 보고서 진행 상태만 (내용 없음)."""
    denied = _cron_denied()
    if denied:
        return denied
    with _report_lock:
        return _cron_response(dict(_cron))


@app.post("/admin/report/cron")
def admin_report_cron():
    """어제 보고서를 뒤에서 만들어 Supabase에 저장. 이미 있으면 200, 만드는 중이면 202, 수동으로 만드는 중이면 409."""
    global _cron
    denied = _cron_denied()
    if denied:
        _log_denied()
        return denied
    if not report_crew.available():
        members.log_run("auto", "failed", "crewai", _run_day())
        return jsonify(error=report_crew.UNAVAILABLE), 503
    day = daily_report.yesterday(datetime.now(KST))[0].date()
    try:
        if members.auto_report(day.isoformat()):
            members.log_run("auto", "skipped", "exists", day.isoformat())
            return _cron_response({"state": "done", "date": day.isoformat()})
    except members.MemberError as e:   # 저장할 곳이 없으면 Gemini를 쓰기 전에 멈춤
        app.logger.warning("cron report failed: %s", e)
        members.log_run("auto", "failed", "db", day.isoformat())
        return jsonify(error=MEMBER_DOWN), 503
    with _report_lock:
        busy = "cron" if _cron["state"] == "running" else "manual" if _report["state"] == "running" else None
        if not busy:
            _cron = {"state": "running", "date": day.isoformat()}
    if busy:
        members.log_run("auto", "skipped", "busy", day.isoformat())
        return _cron_response({"state": "running", "date": day.isoformat()}, 202) if busy == "cron" \
            else _cron_response({"state": "busy"}, 409)
    if ASYNC_LOG:
        threading.Thread(target=_run_cron, args=(day,), daemon=True).start()
    else:
        _run_cron(day)
    with _report_lock:
        return _cron_response(dict(_cron), 202)


if __name__ == "__main__":
    # 127.0.0.1에서만 받음. 외부 공개는 ngrok 터널이 대신 연결해 줌
    # threaded=True: 검색 하나가 오래 걸려도 다른 요청을 동시에 처리
    # use_reloader=True: .py 파일이 바뀌면 서버 자동 재시작 (.env도 감시)
    # debug=False: 외부에 공개 중이라 디버그 모드(브라우저에서 코드 실행 가능한 디버거)는 끔
    env_file = BASE_DIR / ".env"
    app.run(host="127.0.0.1", port=5000, threaded=True, debug=False,
            use_reloader=True, extra_files=[str(env_file)] if env_file.exists() else None)

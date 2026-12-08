"""Pickit 개발용 MCP 서버 (내 PC 로컬, 읽기 전용, stdio).

Claude Code가 프로젝트 .mcp.json으로 실행한다: .venv/bin/python mcp_server.py
- Supabase 키는 이 서버가 .env에서 직접 읽고 요청 헤더에만 쓴다. 도구 결과·로그에 절대 넣지 않는다
- Supabase는 조회(GET = select)만 한다. insert·update·delete 없음 (_select 하나로만 읽음)
- 이메일은 읽지 않고, user_id는 짧은 가명(사용자#abc123)으로만 보여 준다. 검색어·명령은 개인정보를 가리고 앞 30자만
- AI(Gemini·Claude) 호출 없음
- Render API는 로그 조회(GET /v1/services/{id}, GET /v1/logs)만. 재배포·설정 변경 등 다른 API는 부르지 않는다.
  RENDER_API_KEY·RENDER_SERVICE_ID는 .env에서 읽어 요청에만 쓰고, 결과에는 넣지 않는다 (로그 내용의 키·이메일도 가림)
- stdio 방식이라 표준 출력(print)에는 아무것도 쓰지 않는다 (MCP 메시지가 깨짐)
- MCP로 도구가 불릴 때마다 logs/mcp_calls.log에 한 줄: 시각(KST)·도구 이름·결과 건수·"MCP 경유".
  인자·결과 내용·키·개인정보는 기록하지 않는다 (logs/는 .gitignore)
"""

import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

BASE_DIR = Path(__file__).resolve().parent
TEXT_MAX = 30
LOG_MAX = 50
OFFSET_MAX = 100_000
RUN_MAX = 50
FAV_MAX = 50
RENDER_LOG_MAX = 100       # Render /v1/logs 한 번에 최대 100건
RENDER_MINUTES_MAX = 1440  # 최근 하루까지
RENDER_MSG_MAX = 500
RENDER_API = "https://api.render.com/v1"
HTTP_TIMEOUT = 40   # Render 무료 서버는 깨어나는 데 30초쯤 걸림
ACTIONS = ("search", "chat", "compare")
STATUSES = ("ok", "empty", "cached", "limited", "cancelled", "timeout", "error")   # empty: 결과 0개 (횟수 차감 없음)


def load_env(path: Path) -> None:
    """.env의 KEY=VALUE를 환경변수로 (이미 있는 값은 그대로). app.load_env와 같은 규칙. 값은 어디에도 출력하지 않음."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


load_env(BASE_DIR / ".env")   # 아래 모듈이 불러올 때 DATA_DIR 등을 읽으므로 먼저

import claude_errors  # noqa: E402
import daily_report  # noqa: E402
import members  # noqa: E402
from admin_stats import KST  # noqa: E402

CALL_LOG = BASE_DIR / "logs" / "mcp_calls.log"


def _result_count(result) -> str:
    """결과 건수만 (내용은 기록 안 함). 목록 도구는 count, 한 건짜리 도구는 1건/0건, 실패는 오류."""
    if not isinstance(result, dict) or not result.get("ok"):
        return "결과 0건(오류)"
    if isinstance(result.get("count"), int):
        return f"결과 {result['count']}건"
    if "report" in result:
        return f"결과 {1 if result['report'] else 0}건"
    return "결과 1건"


def log_call(name: str, result) -> None:
    """호출 로그 한 줄. 기록 실패는 도구 결과에 영향 주지 않음 (print 금지: stdio가 깨짐)."""
    line = f"{datetime.now(KST):%Y-%m-%d %H:%M:%S} KST | {name} | {_result_count(result)} | MCP 경유\n"
    try:
        CALL_LOG.parent.mkdir(parents=True, exist_ok=True)
        with CALL_LOG.open("a", encoding="utf-8") as f:
            f.write(line)
    except (OSError, ValueError):
        pass


class LoggedFastMCP(FastMCP):
    """MCP 요청(tools/call)으로 들어온 호출만 기록. 파이썬에서 함수를 직접 부르면 기록하지 않음."""

    async def call_tool(self, name, arguments):
        tool = self._tool_manager.get_tool(name)
        try:
            raw = await self._tool_manager.call_tool(name, arguments, context=self.get_context())
        except Exception:
            log_call(str(name)[:50] if tool else "알 수 없는 도구", None)
            raise
        log_call(name, raw)
        return tool.fn_metadata.convert_result(raw)


mcp = LoggedFastMCP("pickit")
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WEB_READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
FAIL_KIND_IDS = tuple(f"search.fail_{k}" for k in daily_report.FAIL_KINDS)


# ---------- 공통 ----------

def _select(table: str, params: dict) -> list[dict]:
    """Supabase 조회(GET)만. 이 파일에서 Supabase를 부르는 곳은 여기(와 members.usage_between의 GET)뿐."""
    _, raw = members._request("GET", table, params)
    return members._rows(raw)


def _select_first_ok(table: str, columns: list[str], params: dict) -> list[dict]:
    """새 열이 아직 없는 DB에서도 동작하게, 열 목록을 차례로 시도 (members._first_ok와 같은 방식)."""
    return members._first_ok(columns, lambda c: _select(table, {**params, "select": c}))


def _fail(e: Exception) -> dict:
    """오류 결과. MemberError 문구에는 키·응답 본문이 없음 (members._request가 만든 짧은 문구)."""
    if isinstance(e, members.MemberError):
        return {"ok": False, "error": str(e)}
    if isinstance(e, ValueError):
        return {"ok": False, "error": str(e)}
    return {"ok": False, "error": f"처리하지 못했어요 ({type(e).__name__})"}


def _clamp(n, low: int, high: int, default: int) -> int:
    try:
        return max(low, min(high, int(n)))
    except (TypeError, ValueError):
        return default


def _alias(user_id) -> str | None:
    """user_id 대신 보여 줄 짧은 가명 (같은 사람인지만 구별)."""
    if not user_id:
        return None
    return "사용자#" + hashlib.sha256(str(user_id).encode()).hexdigest()[:6]


def _short(text) -> str:
    """개인정보(이메일·전화·링크·키)를 가리고 앞 30자만."""
    return daily_report.mask_text(text)[:TEXT_MAX]


def _metric_map(agg: dict) -> dict:
    return {m["id"]: m for m in agg.get("metrics") or [] if isinstance(m, dict) and "id" in m}


def _value(metrics: dict, mid: str):
    return (metrics.get(mid) or {}).get("value")


# ---------- 도구 ----------

@mcp.tool(annotations=READ_ONLY)
def get_usage_stats(date: str = "") -> dict:
    """그 날짜(KST, 2026-11-19 모양) 하루 사용 통계. 비우면 어제. 오늘이면 지금 시각까지.
    검색 수·성공·실패·실패율·실패 종류별 수·⚡ 명령 수·새 검색 평균 시간. 일일 보고서 집계 함수를 그대로 씀 (AI 호출 없음).
    실패 종류는 usage_logs error_kind, 없으면 이 PC의 logs/stats-*.json으로 보충."""
    try:
        day = daily_report.parse_day(date)
        now = datetime.now(KST)
        start, end = daily_report.period(now, day)
        rows, truncated = members.usage_between(start, end)
        limit = int(os.environ.get("GEMINI_DAILY_LIMIT") or "0")
        agg = daily_report.build(rows, daily_report.load_events(start, end), now, truncated, limit, day)
    except Exception as e:  # noqa: BLE001 — 도구는 항상 결과로 돌려줌
        return _fail(e)
    m = _metric_map(agg)
    return {
        "ok": True,
        "date": agg["date"],
        "label": agg.get("label"),
        "searches": _value(m, "search.total"),
        "search_ok": _value(m, "search.ok"),
        "search_cached": _value(m, "search.cached"),
        "search_failed": _value(m, "search.failed"),
        "fail_rate_pct": _value(m, "search.fail_rate"),
        "fail_kinds": {daily_report.FAIL_KINDS[mid.removeprefix("search.fail_")]: _value(m, mid) for mid in FAIL_KIND_IDS},
        "commands": _value(m, "action.total"),
        "commands_failed": _value(m, "action.failed"),
        "avg_search_sec": _value(m, "search.avg_sec"),
        "anomalies": [a["text"] for a in agg.get("anomalies") or [] if a.get("triggered")],
        "notes": agg.get("notes") or [],
    }


def _day_range(start: str, end: str) -> tuple[datetime | None, datetime | None]:
    """KST 날짜(2026-11-19 모양) 범위 → [start 00:00, end 다음날 00:00). 비우면 그쪽은 제한 없음."""
    s, e = daily_report.parse_day(start or ""), daily_report.parse_day(end or "")
    if s and e and s > e:
        raise ValueError("start가 end보다 늦어요.")
    to_dt = lambda d: datetime(d.year, d.month, d.day, tzinfo=KST)   # noqa: E731
    return (to_dt(s) if s else None), (to_dt(e) + timedelta(days=1) if e else None)


@mcp.tool(annotations=READ_ONLY)
def list_recent_logs(limit: int = 20, action: str | None = None, status: str | None = None,
                     start: str = "", end: str = "", offset: int = 0) -> dict:
    """사용 기록(usage_logs) 최신순, 한 번에 최대 50건.
    action: search | chat | compare (⚡ 명령은 chat 중 kind="⚡"). status: ok | cached | limited | cancelled | timeout | error.
    start·end: KST 날짜(2026-11-19 모양, 둘 다 그날 포함). 비우면 제한 없음.
    offset: 건너뛸 건수(페이지). 50건 넘게 보려면 결과의 next_offset을 다음 offset으로 다시 부름 (null이면 끝).
    이메일은 읽지 않고 user_id는 가명, 검색어·명령은 개인정보를 가린 앞 30자만."""
    try:
        since, until = _day_range(start, end)
    except ValueError as e:
        return _fail(e)
    if action and action not in ACTIONS:
        return {"ok": False, "error": f"action은 {', '.join(ACTIONS)} 중 하나예요."}
    if status and status not in STATUSES:
        return {"ok": False, "error": f"status는 {', '.join(STATUSES)} 중 하나예요."}
    n = _clamp(limit, 1, LOG_MAX, 20)
    skip = _clamp(offset, 0, OFFSET_MAX, 0)
    params = {"order": "created_at.desc,id.desc", "limit": str(n)}   # id로 순서를 고정해 페이지가 겹치지 않게
    if skip:
        params["offset"] = str(skip)
    rng = [f"created_at.gte.{since.isoformat()}"] if since else []
    rng += [f"created_at.lt.{until.isoformat()}"] if until else []
    if rng:
        params["and"] = f"({','.join(rng)})"
    if action:
        params["action"] = f"eq.{action}"
    if status:
        params["status"] = f"eq.{status}"
    base = "id,created_at,user_id,action,status,query,engine,duration_ms"   # email은 읽지 않음
    try:
        rows = _select_first_ok("usage_logs", [base + ",outcome,error_kind", base], params)
    except Exception as e:  # noqa: BLE001
        return _fail(e)
    out = []
    for r in rows[:n]:
        q = str(r.get("query") or "")
        cmd = q.startswith(daily_report.ACTION_PREFIX)
        out.append({
            "id": r.get("id"), "at": r.get("created_at"), "user": _alias(r.get("user_id")),
            "action": r.get("action"), "kind": "⚡" if cmd else r.get("action"), "status": r.get("status"),
            "text": _short(q[len(daily_report.ACTION_PREFIX):] if cmd else q),
            "engine": r.get("engine"), "duration_ms": r.get("duration_ms"),
            "outcome": r.get("outcome"), "error_kind": r.get("error_kind"),
        })
    more = len(rows) >= n   # 꽉 찼으면 다음 페이지가 있을 수 있음 (딱 n건이면 다음 호출이 0건)
    return {"ok": True, "count": len(out), "offset": skip, "next_offset": skip + len(out) if more else None,
            "start": start or None, "end": end or None, "logs": out}


@mcp.tool(annotations=READ_ONLY)
def get_latest_report() -> dict:
    """가장 최근 일일 보고서(reports) 1건 요약: 날짜·상태(draft/approved)·만든 방식·숫자 카드·이상 징후."""
    try:
        rows = _select("reports", {"select": "id,date,status,source,created_at,approved_at,report",
                                   "order": "created_at.desc", "limit": "1"})
    except Exception as e:  # noqa: BLE001
        return _fail(e)
    if not rows:
        return {"ok": True, "report": None, "message": "저장된 보고서가 없어요."}
    row = rows[0]
    body = row.get("report") if isinstance(row.get("report"), dict) else {}
    agg = body.get("aggregates") if isinstance(body.get("aggregates"), dict) else {}
    m = _metric_map(agg)
    cards = [{"label": m[c]["label"], "value": m[c]["value"], "unit": m[c]["unit"]}
             for c in agg.get("cards") or daily_report.CARDS if c in m]
    draft = body.get("draft") if isinstance(body.get("draft"), dict) else {}
    return {
        "ok": True,
        "report": {
            "date": row.get("date"), "status": row.get("status"), "source": row.get("source"),
            "created_at": row.get("created_at"), "approved_at": row.get("approved_at"),
            "label": agg.get("label"), "cards": cards,
            "anomalies": [a["text"] for a in agg.get("anomalies") or [] if isinstance(a, dict) and a.get("triggered")],
            "draft_anomalies": [daily_report.mask_text(x) for x in draft.get("anomalies") or [] if isinstance(x, str)],
            "verdict": body.get("verdict"),
        },
    }


@mcp.tool(annotations=READ_ONLY)
def list_report_runs(limit: int = 10) -> dict:
    """최근 보고서 실행 기록(report_runs) 최신순, 최대 50건: 시각·방식(auto/manual)·결과(성공/실패/건너뜀)·이유."""
    n = _clamp(limit, 1, RUN_MAX, 10)
    params = {"or": "(reason.is.null,reason.neq.practice)", "order": "id.desc", "limit": str(n)}
    try:
        rows = _select_first_ok("report_runs", ["id,at,source,status,reason,report_date,detail",
                                                "id,at,source,status,reason,report_date"], params)
    except Exception as e:  # noqa: BLE001
        return _fail(e)
    runs = [{
        "at": r.get("at"), "source": r.get("source"), "report_date": r.get("report_date"),
        "status": daily_report.RUN_STATUS.get(r.get("status"), r.get("status")),
        "reason": daily_report.RUN_REASONS.get(r.get("reason"), r.get("reason")) if r.get("reason") else None,
        "mismatches": len(r["detail"]) if isinstance(r.get("detail"), list) else None,
    } for r in rows[:n]]
    return {"ok": True, "count": len(runs), "runs": runs}


def _my_user_id() -> str:
    """내(관리자) 계정 id: PICKIT_MY_USER_ID 환경변수, 없으면 profiles에서 admin이 한 명일 때 그 계정."""
    mine = (os.environ.get("PICKIT_MY_USER_ID") or "").strip()
    if mine:
        return mine
    admins = _select("profiles", {"select": "id", "role": "eq.admin", "limit": "2"})
    if len(admins) != 1:
        raise ValueError("관리자 계정이 한 명이 아니에요. .env에 PICKIT_MY_USER_ID를 적어 주세요."
                         if admins else "관리자 계정을 찾지 못했어요.")
    return str(admins[0]["id"])


@mcp.tool(annotations=READ_ONLY)
def list_my_recent_favorites(limit: int = 10) -> dict:
    """관리자(내) 계정의 최근 찜만 최신순, 최대 50건: 상품명·가격·찜한 시각. 다른 사람의 찜은 읽지 않음."""
    n = _clamp(limit, 1, FAV_MAX, 10)
    try:
        uid = _my_user_id()
        rows = _select("favorites", {"select": "item,created_at", "user_id": f"eq.{uid}",
                                     "order": "created_at.desc", "limit": str(n)})
    except Exception as e:  # noqa: BLE001
        return _fail(e)
    favs = []
    for r in rows[:n]:
        item = r.get("item") if isinstance(r.get("item"), dict) else {}
        price = item.get("price")
        favs.append({"name": f"{item.get('brand') or ''} {item.get('model') or ''}".strip() or None,
                     "price": price if isinstance(price, (int, float)) else None,
                     "currency": item.get("currency"), "saved_at": r.get("created_at")})
    return {"ok": True, "count": len(favs), "favorites": favs}


def _render_url() -> str:
    """Render 주소: PICKIT_RENDER_URL 환경변수, 없으면 config.js의 RENDER_URL (공개 주소)."""
    url = (os.environ.get("PICKIT_RENDER_URL") or "").strip()
    if not url:
        m = re.search(r'RENDER_URL:\s*"([^"]*)"', (BASE_DIR / "config.js").read_text(encoding="utf-8"))
        url = m.group(1) if m else ""
    if not url.startswith("https://"):
        raise ValueError("Render 주소가 없어요 (config.js RENDER_URL).")
    return url.rstrip("/")


def _get_json(url: str):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "pickit-dev-mcp"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            return {"ok": True, "status": resp.status, "data": json.loads(resp.read().decode("utf-8") or "null")}
    except urllib.error.HTTPError as e:
        return {"ok": False, "status": e.code, "error": f"HTTP {e.code}"}
    except (urllib.error.URLError, TimeoutError, OSError):
        return {"ok": False, "status": None, "error": "연결하지 못했어요 (서버가 깨어나는 중이면 잠시 뒤 다시)"}
    except ValueError:
        return {"ok": False, "status": None, "error": "JSON이 아닌 응답이에요"}


@mcp.tool(annotations=WEB_READ)
def get_server_health() -> dict:
    """배포 서버(Render)의 공개 정보: /health(한도 설정)와 /stats(모니터링 요약). 로그인 없이 누구나 보는 값만."""
    try:
        base = _render_url()
    except Exception as e:  # noqa: BLE001
        return _fail(e)
    return {"ok": True, "url": base, "health": _get_json(base + "/health"), "stats": _get_json(base + "/stats")}


# ---------- Render 로그 (조회만) ----------

_URL_QUERY = re.compile(r"(https?://[^\s?#\"']+)[?#][^\s\"']*")   # 링크의 ?쿼리는 토큰이 들어 있을 수 있어 통째로 가림


def _render_conf() -> tuple[str, str]:
    key = (os.environ.get("RENDER_API_KEY") or "").strip()
    sid = (os.environ.get("RENDER_SERVICE_ID") or "").strip()
    missing = [n for n, v in (("RENDER_API_KEY", key), ("RENDER_SERVICE_ID", sid)) if not v]
    if missing:
        raise ValueError(f".env에 {', '.join(missing)}가 없어요.")
    return key, sid


def _render_get(path: str, params: list[tuple[str, str]] | None = None):
    """Render API 조회(GET)만. 이 파일에서 Render API를 부르는 곳은 여기뿐. 키는 Authorization 헤더에만."""
    key, _ = _render_conf()
    url = RENDER_API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, method="GET", headers={
        "Accept": "application/json", "Authorization": f"Bearer {key}", "User-Agent": "pickit-dev-mcp"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as e:   # 응답 본문은 읽지 않음
        hint = {401: " (API 키 확인)", 403: " (권한 없음)", 404: " (서비스 ID 확인)", 429: " (요청이 너무 많아요)"}.get(e.code, "")
        raise ValueError(f"Render API 오류 HTTP {e.code}{hint}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ValueError("Render API에 연결하지 못했어요.") from None
    except ValueError:
        raise ValueError("Render API 응답이 JSON이 아니에요.") from None


def _render_mask(text) -> str:
    """로그 한 줄에서 키·토큰·이메일·전화번호·링크 쿼리를 가리고 앞 500자만."""
    text = " ".join(str(text or "").split())
    for name in ("RENDER_API_KEY", "RENDER_SERVICE_ID", "PICKIT_MY_USER_ID"):
        value = (os.environ.get(name) or "").strip()
        if len(value) >= 6:
            text = text.replace(value, "***")
    text = _URL_QUERY.sub(r"\1?***", text)
    text = claude_errors.mask(text)
    for pat, rep in daily_report._PII[1:]:   # [0]은 링크 전체 가리기라 제외 (쿼리는 위에서 가림)
        text = pat.sub(rep, text)
    return text[:RENDER_MSG_MAX]


def _label(log: dict, name: str):
    for lab in log.get("labels") or []:
        if isinstance(lab, dict) and lab.get("name") == name:
            return lab.get("value")
    return None


@mcp.tool(annotations=WEB_READ)
def search_render_logs(keyword: str = "", minutes: int = 60, limit: int = 30) -> dict:
    """Render의 pickit 서비스 로그를 최근 minutes분(최대 1440) 안에서 keyword로 검색해 최신순 최대 limit건(최대 100):
    시각·레벨·종류·내용. 키워드를 비우면 전체. 내용의 키·토큰·이메일·전화번호는 가리고 앞 500자만.
    Render API는 조회만 함 (재배포·설정 변경 없음)."""
    keyword = " ".join(str(keyword or "").split())[:100]
    mins = _clamp(minutes, 1, RENDER_MINUTES_MAX, 60)
    n = _clamp(limit, 1, RENDER_LOG_MAX, 30)
    try:
        _, sid = _render_conf()
        owner = (_render_get(f"/services/{urllib.parse.quote(sid, safe='')}") or {}).get("ownerId")
        if not owner:
            raise ValueError("Render 서비스 정보에서 소유자를 찾지 못했어요.")
        end = datetime.now(timezone.utc)
        params = [("ownerId", owner), ("resource", sid), ("direction", "backward"), ("limit", str(n)),
                  ("startTime", (end - timedelta(minutes=mins)).isoformat()), ("endTime", end.isoformat())]
        if keyword:
            params.append(("text", keyword))
        data = _render_get("/logs", params) or {}
    except Exception as e:  # noqa: BLE001
        return _fail(e)
    logs = [{"at": x.get("timestamp"), "level": _label(x, "level"), "type": _label(x, "type"),
             "message": _render_mask(x.get("message"))}
            for x in (data.get("logs") or [])[:n] if isinstance(x, dict)]
    return {"ok": True, "keyword": keyword, "minutes": mins, "count": len(logs),
            "has_more": bool(data.get("hasMore")), "logs": logs}


if __name__ == "__main__":
    mcp.run()   # stdio

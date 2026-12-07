"""관심 상품 핫딜 알림 — watch_keywords(관심 키워드)·watch_alerts(알림)를 서버의 SERVICE 키로 읽고 쓴다.

흐름: n8n(내 PC)이 GET /watch/keywords로 키워드 목록을 받아 뽐뿌 RSS를 감시
  → 제목에 키워드가 있으면 POST /watch/alerts {keyword, title, link, posted_at}
  → 그 키워드를 등록한 사용자마다 watch_alerts에 한 줄씩 저장 ((user_id, link) 중복은 무시)
- 키워드는 공백을 하나로, 소문자로 맞춰 저장·비교한다 ("핑크  필통" = "핑크 필통")
- 한 사람당 키워드 최대 MAX_KEYWORDS개
- n8n에 주는 키워드 목록에는 user_id·이메일을 넣지 않는다
- 테스트에서는 members._request를 가짜로 바꾼다
"""

import json
import urllib.parse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import members

MAX_KEYWORDS = 5
KEYWORD_MIN, KEYWORD_MAX = 2, 30
TITLE_MAX = 300
LINK_MAX = 1000
ALERT_LIST = 50           # 내 알림 목록 최대 개수 (최신순)
ALL_KEYWORDS_MAX = 5000   # n8n에 주는 키워드 행 수 상한


class WatchError(Exception):
    """사용자에게 그대로 보여 줄 입력 오류 (400)."""


def norm_keyword(raw) -> str:
    """키워드 정리 → 공백 하나, 소문자. 너무 짧거나 길면 WatchError."""
    kw = " ".join(str(raw or "").split()).lower()
    if len(kw) < KEYWORD_MIN:
        raise WatchError(f"키워드는 {KEYWORD_MIN}자 이상 적어 주세요.")
    if len(kw) > KEYWORD_MAX:
        raise WatchError(f"키워드는 {KEYWORD_MAX}자 이하로 적어 주세요.")
    return kw


def _json(raw) -> list:
    data = json.loads((raw or b"[]").decode("utf-8") or "[]")
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


# ---------- 내 키워드 ----------

def list_keywords(user_id: str) -> list[dict]:
    _, raw = members._request("GET", "watch_keywords", {
        "select": "id,keyword,created_at", "user_id": f"eq.{user_id}", "order": "created_at.asc"})
    return _json(raw)


def add_keyword(user_id: str, raw_keyword) -> tuple[dict, bool]:
    """키워드 추가 → (행, 새로 추가했는지). 이미 있으면 (기존 행, False). 5개가 넘으면 WatchError."""
    kw = norm_keyword(raw_keyword)
    rows = list_keywords(user_id)
    for r in rows:
        if r.get("keyword") == kw:
            return r, False
    if len(rows) >= MAX_KEYWORDS:
        raise WatchError(f"관심 키워드는 최대 {MAX_KEYWORDS}개까지예요. 하나를 지우고 추가해 주세요.")
    _, raw = members._request("POST", "watch_keywords", body={"user_id": user_id, "keyword": kw},
                              extra={"Prefer": "return=representation"})
    out = _json(raw)
    return (out[0] if out else {"keyword": kw}), True


def remove_keyword(user_id: str, keyword_id=None, keyword=None) -> int:
    """내 키워드 지우기 (id 또는 키워드 글자로). 지운 개수."""
    params = {"user_id": f"eq.{user_id}"}
    if keyword_id is not None:
        params["id"] = f"eq.{int(keyword_id)}"
    else:
        params["keyword"] = f"eq.{norm_keyword(keyword)}"
    _, raw = members._request("DELETE", "watch_keywords", params, extra={"Prefer": "return=representation"})
    return len(_json(raw))


# ---------- 내 알림 ----------

def list_alerts(user_id: str, limit: int = ALERT_LIST) -> tuple[list[dict], int]:
    """(최신 알림 목록, 안 읽은 알림 수)."""
    _, raw = members._request("GET", "watch_alerts", {
        "select": "id,keyword,title,link,posted_at,created_at,read_at", "user_id": f"eq.{user_id}",
        "order": "created_at.desc", "limit": str(limit)})
    headers, _ = members._request("GET", "watch_alerts", {
        "select": "id", "user_id": f"eq.{user_id}", "read_at": "is.null", "limit": "1"},
        extra={"Prefer": "count=exact"})
    return _json(raw), members.parse_count(headers.get("Content-Range"))


def mark_read(user_id: str, ids=None) -> int:
    """알림 읽음 처리 (ids가 없으면 안 읽은 것 전부). 바꾼 개수."""
    params = {"user_id": f"eq.{user_id}", "read_at": "is.null"}
    if ids:
        params["id"] = "in.(" + ",".join(str(int(i)) for i in ids) + ")"
    now = datetime.now(timezone.utc).isoformat()
    _, raw = members._request("PATCH", "watch_alerts", params, body={"read_at": now},
                              extra={"Prefer": "return=representation"})
    return len(_json(raw))


# ---------- n8n용 ----------

def all_keywords() -> list[str]:
    """모든 사용자의 키워드 (중복 없이, 가나다순). user_id는 읽지 않음."""
    rows, _ = members.select_rows("watch_keywords", {"select": "keyword", "order": "keyword.asc"},
                                  max_rows=ALL_KEYWORDS_MAX)
    return sorted({r["keyword"] for r in rows if isinstance(r.get("keyword"), str) and r["keyword"]})


def parse_posted(raw) -> str | None:
    """RSS pubDate(RFC 822)나 ISO 시각 → ISO 문자열 (UTC). 못 읽으면 None."""
    s = str(raw or "").strip()
    if not s:
        return None
    dt = None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = parsedate_to_datetime(s)
        except (TypeError, ValueError, IndexError):
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def clean_alert(body) -> dict:
    """n8n이 보낸 알림 {keyword, title, link, posted_at} 검사·정리. 잘못되면 WatchError."""
    if not isinstance(body, dict):
        raise WatchError("요청 형식이 잘못됐어요.")
    kw = norm_keyword(body.get("keyword"))
    title = " ".join(str(body.get("title") or "").split())[:TITLE_MAX]
    if not title:
        raise WatchError("title이 빠졌어요.")
    link = str(body.get("link") or "").strip()
    parts = urllib.parse.urlsplit(link)
    if parts.scheme not in ("http", "https") or not parts.netloc or len(link) > LINK_MAX:
        raise WatchError("link는 http(s) 주소여야 해요.")
    return {"keyword": kw, "title": title, "link": link, "posted_at": parse_posted(body.get("posted_at"))}


def save_alert(alert: dict) -> dict:
    """그 키워드를 등록한 사용자마다 알림 저장. {users: 대상 수, saved: 새로 저장한 수}."""
    rows, _ = members.select_rows("watch_keywords", {"select": "user_id", "keyword": f"eq.{alert['keyword']}"})
    users = sorted({r["user_id"] for r in rows if r.get("user_id")})
    if not users:
        return {"users": 0, "saved": 0}
    _, raw = members._request(
        "POST", "watch_alerts", {"on_conflict": "user_id,link"},
        body=[{**alert, "user_id": u} for u in users],
        extra={"Prefer": "resolution=ignore-duplicates,return=representation"})
    return {"users": len(users), "saved": len(_json(raw))}

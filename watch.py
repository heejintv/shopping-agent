"""관심 상품 핫딜 알림 — watch_keywords(관심 키워드)·watch_alerts(알림)를 서버의 SERVICE 키로 읽고 쓴다.

흐름: n8n(내 PC)이 GET /watch/keywords로 키워드 목록을 받아 뽐뿌 RSS를 감시
  → 제목에 키워드가 있으면 POST /watch/alerts {keyword, title, link, posted_at}
  → 그 키워드를 등록한 사용자마다 watch_alerts에 한 줄씩 저장 ((user_id, link) 중복은 무시)
- 키워드는 공백을 하나로, 소문자로 맞춰 저장·비교한다 ("핑크  필통" = "핑크 필통")
- 한 사람당 키워드 최대 MAX_KEYWORDS개
- 알림 삭제는 deleted_at만 채움(소프트 삭제) → (user_id, link) 중복 금지가 남아서 같은 글로 다시 알림이 안 생김
- /watch/alerts 처리 때 읽은 지(또는 지운 지) PURGE_DAYS일 지난 행은 실제로 지움.
  그 뒤 같은 글이 다시 와도 생기지 않게 MAX_POST_AGE_DAYS일보다 오래된 글은 받지 않음
- n8n에 주는 키워드 목록에는 user_id·이메일을 넣지 않는다
- 테스트에서는 members._request를 가짜로 바꾼다
"""

import json
import urllib.parse
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import members

MAX_KEYWORDS = 5
KEYWORD_MIN, KEYWORD_MAX = 2, 30
TITLE_MAX = 300
LINK_MAX = 1000
ALERT_LIST = 50           # 내 알림 목록 최대 개수 (최신순)
ALL_KEYWORDS_MAX = 5000   # n8n에 주는 키워드 행 수 상한
PURGE_DAYS = 30           # 읽은 지·지운 지 이만큼 지나면 실제로 삭제
MAX_POST_AGE_DAYS = 7     # 이보다 오래된 핫딜 글은 알림을 만들지 않음 (PURGE_DAYS보다 짧아야 지운 글이 안 살아남)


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


def get_keyword(user_id: str, keyword_id: int) -> dict | None:
    _, raw = members._request("GET", "watch_keywords", {
        "select": "id,keyword", "user_id": f"eq.{user_id}", "id": f"eq.{int(keyword_id)}", "limit": "1"})
    rows = _json(raw)
    return rows[0] if rows else None


def remove_keyword(user_id: str, keyword_id=None, keyword=None, with_alerts: bool = False) -> tuple[int, int]:
    """내 키워드 지우기 (id 또는 키워드 글자로). (지운 키워드 수, 같이 지운 알림 수).
    with_alerts=True면 그 키워드의 내 알림도 지움 (소프트 삭제)."""
    params = {"user_id": f"eq.{user_id}"}
    if keyword_id is not None:
        params["id"] = f"eq.{int(keyword_id)}"
    else:
        params["keyword"] = f"eq.{norm_keyword(keyword)}"
    _, raw = members._request("DELETE", "watch_keywords", params, extra={"Prefer": "return=representation"})
    gone = _json(raw)
    alerts = 0
    if gone and with_alerts:
        alerts = delete_alerts(user_id, keyword=gone[0].get("keyword"))
    return len(gone), alerts


# ---------- 내 알림 ----------

def list_alerts(user_id: str, limit: int = ALERT_LIST) -> tuple[list[dict], int]:
    """(최신 알림 목록, 안 읽은 알림 수)."""
    _, raw = members._request("GET", "watch_alerts", {
        "select": "id,keyword,title,link,posted_at,created_at,read_at", "user_id": f"eq.{user_id}",
        "deleted_at": "is.null", "order": "created_at.desc", "limit": str(limit)})
    return _json(raw), count_alerts(user_id, unread=True)


def count_alerts(user_id: str, keyword: str | None = None, unread: bool = False) -> int:
    """지우지 않은 내 알림 수 (키워드별·안 읽은 것만)."""
    params = {"select": "id", "user_id": f"eq.{user_id}", "deleted_at": "is.null", "limit": "1"}
    if keyword is not None:
        params["keyword"] = f"eq.{keyword}"
    if unread:
        params["read_at"] = "is.null"
    headers, _ = members._request("GET", "watch_alerts", params, extra={"Prefer": "count=exact"})
    return members.parse_count(headers.get("Content-Range"))


def delete_alerts(user_id: str, ids=None, keyword: str | None = None, read_only: bool = False) -> int:
    """내 알림 지우기 (소프트 삭제: deleted_at). ids·keyword·읽은 것만 중 하나로. 지운 개수."""
    params = {"user_id": f"eq.{user_id}", "deleted_at": "is.null"}
    if ids is not None:
        params["id"] = "in.(" + ",".join(str(int(i)) for i in ids) + ")"
    elif keyword is not None:
        params["keyword"] = f"eq.{keyword}"
    elif read_only:
        params["read_at"] = "not.is.null"
    else:
        raise WatchError("지울 알림을 정해 주세요.")
    now = datetime.now(timezone.utc).isoformat()
    _, raw = members._request("PATCH", "watch_alerts", params, body={"deleted_at": now},
                              extra={"Prefer": "return=representation"})
    return len(_json(raw))


def purge_old(now: datetime | None = None) -> int:
    """읽은 지 또는 지운 지 PURGE_DAYS일 지난 알림을 실제로 삭제 (모든 사용자). 지운 행 수."""
    cut = ((now or datetime.now(timezone.utc)) - timedelta(days=PURGE_DAYS)).isoformat()
    n = 0
    for col in ("read_at", "deleted_at"):
        _, raw = members._request("DELETE", "watch_alerts", {col: f"lt.{cut}"}, extra={"Prefer": "return=representation"})
        n += len(_json(raw))
    return n


def mark_read(user_id: str, ids=None) -> int:
    """알림 읽음 처리 (ids가 없으면 안 읽은 것 전부). 바꾼 개수."""
    params = {"user_id": f"eq.{user_id}", "read_at": "is.null", "deleted_at": "is.null"}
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


def too_old(posted_at: str | None, now: datetime | None = None) -> bool:
    if not posted_at:
        return False
    when = datetime.fromisoformat(posted_at)
    return when < (now or datetime.now(timezone.utc)) - timedelta(days=MAX_POST_AGE_DAYS)


def save_alert(alert: dict) -> dict:
    """그 키워드를 등록한 사용자마다 알림 저장. {users: 대상 수, saved: 새로 저장한 수}.
    지운 알림도 행은 남아 있어서 (user_id, link) 중복으로 다시 생기지 않음."""
    if too_old(alert.get("posted_at")):
        return {"users": 0, "saved": 0, "old": True}
    rows, _ = members.select_rows("watch_keywords", {"select": "user_id", "keyword": f"eq.{alert['keyword']}"})
    users = sorted({r["user_id"] for r in rows if r.get("user_id")})
    if not users:
        return {"users": 0, "saved": 0}
    _, raw = members._request(
        "POST", "watch_alerts", {"on_conflict": "user_id,link"},
        body=[{**alert, "user_id": u} for u in users],
        extra={"Prefer": "resolution=ignore-duplicates,return=representation"})
    return {"users": len(users), "saved": len(_json(raw))}

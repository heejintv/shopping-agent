"""핫딜 알림 감시 (n8n 흐름과 같음) — GitHub Actions가 15분마다 실행. 표준 라이브러리만 사용.

1) Render 깨우기: GET /health (잠들어 있으면 재시도)
2) GET /watch/keywords (헤더 X-Watch-Token) → 모든 사용자의 관심 키워드
3) 뽐뿌 RSS 읽기 → 최근 LOOKBACK_MIN분 안의 글만 "새 글"
4) 제목을 소문자·공백 하나로 정리해서 키워드가 들어 있는 글만
5) POST /watch/alerts {keyword, title, link, posted_at} (같은 글은 서버가 한 번만 저장)

로그에는 건수만 남긴다 (토큰·제목·링크·키워드 내용은 출력하지 않음).
환경변수: WATCH_CRON_TOKEN(필수), BASE_URL, RSS_URL, LOOKBACK_MIN, WAKE_TRIES, WAKE_WAIT_SEC
종료 코드: 0 = 정상(보낼 글이 없어도), 1 = 실패 (토큰 없음·서버 응답 없음·RSS 막힘 등)
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

BASE_URL = "https://pickit-31qt.onrender.com"
RSS_URL = "http://www.ppomppu.co.kr/rss.php?id=ppomppu"
UA = "Mozilla/5.0 (compatible; pickit-hotdeal-watch/1.0)"
TIMEOUT = 60        # 초 (Render가 깨는 데 최대 1분)
MAX_ALERTS = 100    # 한 번에 보내는 최대 알림 수

urlopen = urllib.request.urlopen   # 테스트에서 가짜로 바꿈
sleep = time.sleep


class Stop(Exception):
    """이 이유를 로그에 남기고 종료 (코드 1)."""


def log(msg: str) -> None:
    print(msg, flush=True)


def norm(s) -> str:
    return " ".join(str(s or "").split()).lower()


def http(method: str, url: str, token: str | None = None, body=None, timeout: int = TIMEOUT) -> tuple[int, bytes]:
    """(상태 코드, 본문). 네트워크 오류는 (0, b"")."""
    headers = {"User-Agent": UA, "Accept": "application/json, application/rss+xml, application/xml, */*"}
    data = None
    if token:
        headers["X-Watch-Token"] = token
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, b""


def wake(base: str, tries: int, wait: float) -> None:
    for i in range(1, tries + 1):
        code, _ = http("GET", base + "/health")
        if code == 200:
            log(f"서버 깨우기: 성공 ({i}번째 시도)")
            return
        log(f"서버 깨우기: 응답 {code or '없음'} ({i}/{tries})")
        if i < tries:
            sleep(wait)
    raise Stop("Render 서버가 응답하지 않아요.")


def get_keywords(base: str, token: str) -> list[str]:
    code, raw = http("GET", base + "/watch/keywords", token)
    if code in (401, 403):
        raise Stop("토큰이 맞지 않아요. GitHub Secrets와 Render의 WATCH_CRON_TOKEN 값을 확인하세요.")
    if code == 503:
        raise Stop("서버에 WATCH_CRON_TOKEN이 없거나 DB에 연결할 수 없어요 (503).")
    if code != 200:
        raise Stop(f"키워드 목록을 받지 못했어요 (응답 {code or '없음'}).")
    try:
        kws = json.loads(raw.decode("utf-8")).get("keywords") or []
    except (ValueError, AttributeError):
        raise Stop("키워드 목록 응답을 읽을 수 없어요.") from None
    return sorted({norm(k) for k in kws if isinstance(k, str) and norm(k)})


def decode_xml(raw: bytes) -> str:
    """XML 선언의 encoding(뽐뿌는 euc-kr)으로 풀고 선언은 지움 (ElementTree가 euc-kr을 모름)."""
    head = raw[:200].decode("ascii", "replace")
    m = re.search(r'encoding=["\']([\w.-]+)["\']', head)
    enc = (m.group(1) if m else "utf-8").lower()
    if enc in ("euc-kr", "ks_c_5601-1987", "cp949"):
        enc = "cp949"   # euc-kr의 확장 (뽐뿌 제목의 특수 글자까지)
    text = raw.decode(enc, "replace")
    return re.sub(r"^\s*<\?xml[^>]*\?>", "", text, count=1)


def read_rss(url: str) -> list[dict]:
    code, raw = http("GET", url, timeout=30)
    if code != 200:
        why = {0: "연결 실패", 403: "403 접근 거부 (GitHub 서버 IP가 막혔을 수 있어요)", 429: "429 요청이 너무 많아요"}
        raise Stop(f"뽐뿌 RSS를 읽지 못했어요: {why.get(code, f'응답 {code}')}")
    try:
        root = ET.fromstring(decode_xml(raw))
    except (ET.ParseError, LookupError):
        raise Stop("뽐뿌 RSS 형식을 읽을 수 없어요 (차단 안내 페이지일 수 있어요).") from None
    items = []
    for it in root.iter("item"):
        title = " ".join((it.findtext("title") or "").split())
        link = (it.findtext("link") or "").strip()
        if title and link.startswith(("http://", "https://")):
            items.append({"title": title, "link": link, "posted_at": (it.findtext("pubDate") or "").strip()})
    return items


def posted_time(s: str) -> datetime | None:
    try:
        dt = parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def recent(items: list[dict], minutes: int, now: datetime) -> list[dict]:
    """최근 minutes분 안의 글 (시각을 못 읽으면 포함 — 서버가 중복을 거름)."""
    since = now - timedelta(minutes=minutes)
    out = []
    for it in items:
        t = posted_time(it["posted_at"])
        if t is None or t >= since:
            out.append(it)
    return out


def match(items: list[dict], keywords: list[str]) -> list[dict]:
    """키워드가 제목(소문자·공백 정리)에 들어 있는 글 → 보낼 알림 목록 (글 하나가 여러 키워드에 맞으면 각각)."""
    out = []
    for it in items:
        t = norm(it["title"])
        for kw in keywords:
            if kw in t:
                out.append({"keyword": kw, "title": it["title"], "link": it["link"], "posted_at": it["posted_at"]})
    return out[:MAX_ALERTS]


def send(base: str, token: str, alerts: list[dict]) -> tuple[int, int]:
    """(보낸 수, 새로 저장된 알림 수). 실패하면 한 번 더."""
    sent = saved = 0
    for a in alerts:
        for attempt in (1, 2):
            code, raw = http("POST", base + "/watch/alerts", token, a)
            if code == 200:
                sent += 1
                try:
                    saved += int(json.loads(raw.decode("utf-8")).get("saved") or 0)
                except (ValueError, AttributeError, TypeError):
                    pass
                break
            if code in (401, 403):
                raise Stop("알림 전송 중 토큰이 거부됐어요.")
            if code == 400 or attempt == 2:
                break
            sleep(5)
    return sent, saved


def main(env=None) -> int:
    env = os.environ if env is None else env
    token = (env.get("WATCH_CRON_TOKEN") or "").strip()
    base = (env.get("BASE_URL") or BASE_URL).rstrip("/")
    try:
        if not token:
            raise Stop("WATCH_CRON_TOKEN이 없어요 (GitHub Secrets에 넣어 주세요).")
        wake(base, int(env.get("WAKE_TRIES") or 3), float(env.get("WAKE_WAIT_SEC") or 30))
        keywords = get_keywords(base, token)
        log(f"키워드 {len(keywords)}개")
        if not keywords:
            log("등록된 키워드가 없어서 끝냈어요.")
            return 0
        items = read_rss(env.get("RSS_URL") or RSS_URL)
        fresh = recent(items, int(env.get("LOOKBACK_MIN") or 120), datetime.now(timezone.utc))
        alerts = match(fresh, keywords)
        log(f"RSS 글 {len(items)}개, 새 글 {len(fresh)}개, 키워드 맞는 글 {len(alerts)}개")
        sent, saved = send(base, token, alerts)
        log(f"전송 {sent}개 (새로 저장된 알림 {saved}개)")
        if sent < len(alerts):
            raise Stop(f"알림 {len(alerts) - sent}개를 보내지 못했어요.")
        return 0
    except Stop as e:
        log(f"::error::{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())

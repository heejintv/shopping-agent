"""검색 결과 캐시를 Supabase search_cache 표에 저장·읽기 (Render 재시작에도 남게).

- 최근 검색은 누구나 보는 공개 목록이라 사용자 이메일·user_id는 넣지 않는다 (표에 그런 칸이 없음).
- 서버만 SERVICE 키로 읽고 쓴다 (표는 RLS 켜짐 + anon·authenticated 권한 없음).
- 실패하면 members.MemberError → app.py가 파일 캐시(cache/)로 대신한다.
마이그레이션: supabase/migrations/20261210_search_cache.sql
"""

import members

TABLE = "search_cache"
LIST_LIMIT = 30


def row_of(key: str, data: dict) -> dict:
    """저장할 한 줄. 검색어·조건·결과 JSON·시각만 (사용자 정보 없음)."""
    products = data.get("products")
    searched = data.get("searched_at")
    return {
        "key": key,
        "query": data.get("query"),
        "condition": data.get("condition") or None,
        "result": data,
        "product_count": len(products) if isinstance(products, list) else 0,
        "searched_at": searched,
        "recent_at": data.get("recent_at") or searched,
    }


def put(key: str, data: dict) -> None:
    """같은 key(검색어+조건)가 있으면 덮어씀."""
    members._request("POST", TABLE, {"on_conflict": "key"}, body=row_of(key, data),
                     extra={"Prefer": "resolution=merge-duplicates,return=minimal"})


def insert_missing(rows: list[dict]) -> None:
    """여러 줄을 한 번에 넣되 이미 있는 key는 건너뜀 (덮어쓰지 않음). 여러 번·여러 워커가 불러도 안전."""
    if rows:
        members._request("POST", TABLE, {"on_conflict": "key"}, body=rows,
                         extra={"Prefer": "resolution=ignore-duplicates,return=minimal"})


def get(key: str) -> dict | None:
    """저장된 결과 JSON (recent_at은 표의 값으로). 없으면 None."""
    _, raw = members._request("GET", TABLE, {"select": "result,recent_at", "key": f"eq.{key}", "limit": "1"})
    rows = members._rows(raw)
    if not rows or not isinstance(rows[0].get("result"), dict):
        return None
    data = rows[0]["result"]
    if rows[0].get("recent_at"):
        data["recent_at"] = rows[0]["recent_at"]
    return data


def touch(key: str, recent_at: str) -> None:
    """저장된 결과로 다시 검색함: 최근 검색 순서만 맨 앞으로."""
    members._request("PATCH", TABLE, {"key": f"eq.{key}"}, body={"recent_at": recent_at},
                     extra={"Prefer": "return=minimal"})


def recent(limit: int = LIST_LIMIT) -> list[dict]:
    """최근 검색 목록 (결과 JSON 없이). 상품이 0개이고 조건도 없는 것은 뺌."""
    _, raw = members._request("GET", TABLE, {
        "select": "key,query,condition,searched_at,recent_at,product_count",
        "or": "(product_count.gt.0,condition.not.is.null)",
        "order": "recent_at.desc",
        "limit": str(limit),
    })
    return members._rows(raw)


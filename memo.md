# Pickit 최근 30일 기록 메모 (2026-11-07 ~ 2026-12-06, KST)

작성: 2026-12-07. 오늘(12/07)은 하루가 끝나지 않아 뺐어요.
데이터는 모두 pickit MCP 서버(stdio)를 거쳐 꺼냈고(호출 33번, `logs/mcp_calls.log`에 기록), 숫자는 아래 Python 코드로 계산했어요.

| 도구 | 호출 | 받은 건수 |
|---|---|---|
| `get_usage_stats(date)` | 30번 (날짜마다 1번) | 30일 모두 성공, 오류 0 |
| `list_report_runs(limit=50)` | 1번 | 33건 중 기간 안 30건 |
| `list_recent_logs(action="chat", start, end, limit=50, offset)` | 2번 (페이지 2개) | 기간 안 chat 99건(중복 없음) 중 ⚡ 69건 |

## 1. 사실과 근거

### 날짜별 검색 수·실패율·새 검색 평균 시간 (`get_usage_stats` 30일)

사용 기록이 있는 날은 30일 중 **3일**(11/20, 11/21, 11/23)뿐이에요. 나머지 27일은 검색·⚡ 명령이 모두 0건이에요.

| 날짜 | 검색 수 | 실패 | 실패율 | 새 검색 평균 시간 | ⚡ 명령 |
|---|---|---|---|---|---|
| 11/20 | 7 | 2 | 33.3% | 65.4초 | 0 |
| 11/21 | 2 | 1 | 50.0% | 값 없음 | 0 |
| 11/23 | 28 | 3 | 11.5% | 59.6초 | 69 |
| **30일 합계** | **37** | **6** | **17.6%** | — | **69** |

- 실패율 = 실패 ÷ (성공 + 캐시 + 실패). 30일 합계는 6 ÷ 34예요(11/23의 검색 2건은 이 세 상태가 아니라 분모에서 빠짐).
- 새 검색 평균 시간은 값이 있는 날이 2일뿐이에요: 65.4초(11/20) → 59.6초(11/23), **5.8초(8.9%) 줄었어요**.

### 실패 종류별 건수 (`get_usage_stats`의 fail_kinds 30일 합)

- 기타(원인 로그 없음 포함): **6건** — 검색 실패 6건 전부
- 로그인·토큰, AI 사용량 한도, 시간 초과, AI 서버 장애, Gemini 위치 차단, 회원 DB 연결: 각 0건

### ⚡ 잘 안 된 명령 종류별 건수 (`list_recent_logs` ⚡ 69건 전부)

- 30일 동안 ⚡ 명령은 69회(11/23 하루)이고, `status=error·timeout`인 실패는 0회예요(`get_usage_stats`).
- 날짜 범위와 페이지로 11/23 09:41~17:25 KST의 ⚡ **69건을 모두** 받았어요. `get_usage_stats`의 69회와 같아요.
- 잘 안 된 명령은 **3건**(69건 중 4.3%)이고 모두 11/23이에요. 처음 계산(35건 표본)과 같아요. 새로 받은 34건 중에는 잘 안 된 명령이 없어요.

| 결과 | 건수 |
|---|---|
| 승인 카드 취소 | **2** |
| 검색 확인에서 취소 | **1** |
| 오류·검사 거부·되물음 후 취소·할 수 없다는 답변·반복 한도 초과 | 각 0 |
| (참고) 성공 `ok` | 6 |
| (참고) 도중에 떠났거나 진행 중 `waiting` | 2 |
| (참고) 결과 종류(outcome) 없음 | **58** (69건 중 84.1%) |

### 보고서 실행 기록 (`list_report_runs` 기간 안 30건)

- 처음 기록은 11/23 16:16 KST, 마지막 기록은 12/06 14:00 KST예요.
- 자동(auto) 24건: 성공 8 · **실패 15** · 건너뜀 1. 수동(manual) 6건: 모두 성공이에요.
- 실패 15건의 이유는 모두 **"Gemini 오류"**예요. 성공 8건(자동)의 이유는 "자료 없음", 건너뜀 1건은 "이미 있음"이에요.
- 보고서 날짜별로 보면 11/24~11/30 자동 실행은 날마다 1번 성공했어요. **12/02~12/05는 자동 실행이 모두 실패**했어요(12/02 3번, 12/03 6번, 12/04 3번, 12/05 3번).
- 자동 실행의 실패율은 15 ÷ 24 = **62.5%**예요.

## 2. 모르는 것

- **검색 실패 6건의 실제 원인: 모름.** 6건 모두 "기타(원인 로그 없음 포함)"로 잡혀 있어서 원인 종류가 기록되지 않았어요.
- **11/23 검색 2건의 상태: 모름.** 성공·캐시·실패가 아닌 2건이 한도(limited)인지 취소(cancelled)인지 이 도구 결과로는 구분할 수 없어요.
- **결과 종류가 비어 있는 ⚡ 58건이 실제로 잘 됐는지: 모름.** ⚡ 69건 중 84.1%라서, 잘 안 된 명령 3건은 실제보다 적게 잡혔을 수 있어요. 새로 받은 34건(09:41~10:56 KST)은 모두 결과 종류가 비어 있어요. 왜 비었는지(그 시각에 기록 기능이 없었는지 등)도 모름이에요.
- **11/21의 새 검색 평균 시간: 모름.** 값이 없어요(새로 검색해서 성공한 기록이 없는 것으로 보이지만 확인하지 않았어요).
- **11/20 이전과 11/24~12/06에 사용이 0건인 이유: 모름.** 실제로 안 쓴 것인지 기록이 빠진 것인지 이 기록만으로는 알 수 없어요.
- **11/23 16:16 이전의 보고서 실행 기록, 보고서 날짜 12/01의 실행 기록: 모름.** 기간 안에 해당 기록이 없어요.
- **"Gemini 오류" 15건의 세부 원인** — 출처에 따라 달라요.
  - MCP 기록(`list_report_runs`): **모름.** 실행 기록에는 "Gemini 오류"까지만 있고 "Gemini 위치 차단"처럼 자세한 이유는 없어요.
  - 사람 확인: **12/07 Render 로그로 위치 차단 확인(사람 확인).** 이 메모의 계산·도구 결과에서 나온 내용이 아니에요.
- **12/06 보고서(12/07 아침 자동 실행)의 결과:** 기간 밖이라 이 메모에 넣지 않았어요.

## 3. 다음 확인·개선

**가장 효과가 큰 패턴: 12/02~12/05 자동 보고서 실행 실패 15건 (모두 "Gemini 오류")**

이유
- **규모가 가장 커요.** 15건으로 30일 동안 생긴 문제 중 가장 많아요(검색 실패 6건, 잘 안 된 ⚡ 3건). 자동 실행 24건 중 62.5%예요.
- **원인이 하나로 모여 있어요.** 15건이 모두 같은 이유여서, 원인 하나를 고치면 자동 실패가 0건이 될 수 있어요. 검색 실패 6건은 원인이 기록되지 않아서 지금은 고칠 대상을 정할 수 없어요.
- **4일 연속 보고서가 하나도 만들어지지 않았어요.** 같은 날 여러 번 다시 시도했지만(최대 하루 6번) 모두 실패해 보고서가 비었어요.

다음 확인
1. 12/07 이후 자동 실행이 성공하는지 `list_report_runs`로 확인해요(Gemini 중계가 12/07에 추가됨).
2. 실패 이유를 "Gemini 오류"보다 자세히(위치 차단·키·한도) 남기는지 확인해요.
3. 그다음은 검색 실패의 `error_kind` 기록이에요. 6건이 모두 "기타"라서 원인부터 남겨야 개선할 수 있어요.
4. ⚡ 결과 종류(outcome)가 69건 중 58건 비어 있어요. 새 ⚡ 기록에 outcome이 빠짐없이 남는지 확인해요.

---

## 계산에 쓴 Python 코드

프로젝트 폴더에서 `.venv/bin/python memo_calc.py`로 실행해요. 결과는 JSON으로 출력되고, 위 숫자는 그 출력에서 옮겼어요.

```python
"""pickit MCP(stdio)로 최근 30일 기록을 꺼내 계산. 실행: .venv/bin/python memo_calc.py (프로젝트 폴더에서)"""

import asyncio
import json
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path.cwd()
END = date(2026, 12, 6)                       # 어제(KST)까지, 오늘은 하루가 안 끝나서 뺌
DAYS = [END - timedelta(days=i) for i in range(29, -1, -1)]   # 11/07 ~ 12/06 (30일)
BAD = {"error": "오류", "rejected": "검사(validate) 거부", "ask_cancelled": "되물음 후 취소",
       "approve_cancelled": "승인 카드 취소", "cannot": "할 수 없다는 답변",
       "search_cancelled": "검색 확인에서 취소", "too_many": "반복 한도 초과"}   # daily_report.BAD_OUTCOMES와 같음
KST = timezone(timedelta(hours=9))
START_AT = datetime.combine(DAYS[0], time(), KST)                    # 11/07 00:00 KST
END_AT = datetime.combine(END + timedelta(days=1), time(), KST)      # 12/07 00:00 KST (미포함)


def in_period(at) -> bool:
    try:
        return START_AT <= datetime.fromisoformat(str(at)) < END_AT
    except ValueError:
        return False


def as_dict(res) -> dict:
    if res.isError:
        return {"ok": False, "error": " ".join(getattr(c, "text", "") for c in res.content)[:200]}
    return json.loads(res.content[0].text)


async def fetch():
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "mcp_server.py")], cwd=str(ROOT))
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        call = lambda name, args: s.call_tool(name, args)   # noqa: E731
        stats = {d.isoformat(): as_dict(await call("get_usage_stats", {"date": d.isoformat()})) for d in DAYS}
        runs = as_dict(await call("list_report_runs", {"limit": 50}))
        logs, off, pages = [], 0, 0
        while off is not None:   # 기간 안 chat 기록을 50건씩 끝까지 (next_offset이 null이면 끝)
            page = as_dict(await call("list_recent_logs", {"action": "chat", "limit": 50, "offset": off,
                                                           "start": DAYS[0].isoformat(), "end": END.isoformat()}))
            if not page.get("ok"):
                raise RuntimeError(f"list_recent_logs 실패: {page.get('error')}")
            logs += page["logs"]
            off, pages = page["next_offset"], pages + 1
        chats = {"count": len(logs), "pages": pages, "logs": logs}
    return stats, runs, chats


def calc(stats, runs, chats):
    out = {"days": [], "fail_kinds": Counter(), "tool_errors": []}
    for day, st in stats.items():
        if not st.get("ok"):
            out["tool_errors"].append((day, st.get("error")))
            continue
        ok, failed = (st.get("search_ok") or 0) + (st.get("search_cached") or 0), st.get("search_failed") or 0
        out["days"].append({"date": day, "searches": st.get("searches") or 0, "failed": failed,
                            "fail_rate": round(failed / (ok + failed) * 100, 1) if ok + failed else None,
                            "avg_sec": st.get("avg_search_sec"), "commands": st.get("commands") or 0,
                            "commands_failed": st.get("commands_failed") or 0})
        out["fail_kinds"].update({k: v for k, v in (st.get("fail_kinds") or {}).items() if v})
    d = out["days"]
    out["total_searches"] = sum(x["searches"] for x in d)
    out["total_failed"] = sum(x["failed"] for x in d)
    out["active_days"] = [x["date"] for x in d if x["searches"] or x["commands"]]
    timed = [x for x in d if x["avg_sec"] is not None]
    out["avg_sec_first_last"] = (timed[0], timed[-1]) if timed else None
    out["total_commands"] = sum(x["commands"] for x in d)
    out["total_commands_failed"] = sum(x["commands_failed"] for x in d)

    logs = chats.get("logs") or []
    cmds = [x for x in logs if x.get("kind") == "⚡" and in_period(x.get("at"))]
    result = lambda x: "error" if x.get("status") in ("error", "timeout") else x.get("outcome")   # noqa: E731
    out["cmd_sample"] = {"logs": chats.get("count"), "pages": chats.get("pages"),
                         "unique_ids": len({x.get("id") for x in logs}), "after_period": sum(1 for x in logs if not in_period(x.get("at"))),
                         "cmds": len(cmds), "newest": max((x["at"] for x in cmds), default=None),
                         "oldest": min((x["at"] for x in cmds), default=None),
                         "no_outcome_ok": sum(1 for x in cmds if x.get("status") == "ok" and not x.get("outcome"))}
    out["bad_cmds"] = Counter(BAD[result(x)] for x in cmds if result(x) in BAD)
    out["bad_cmds_by_day"] = Counter(datetime.fromisoformat(x["at"]).astimezone(KST).date().isoformat()
                                     for x in cmds if result(x) in BAD)
    out["cmd_results"] = Counter(str(result(x)) for x in cmds)

    rr = [x for x in runs.get("runs") or [] if in_period(x.get("at"))]
    out["runs"] = {"count": len(rr), "fetched": runs.get("count"),
                   "by_status": Counter(f"{x['source']}·{x['status']}" for x in rr),
                   "reasons": Counter(x["reason"] for x in rr if x.get("reason")),
                   "by_report_date": Counter(f"{x.get('report_date')} {x['source']}·{x['status']}" for x in rr),
                   "newest": max((x["at"] for x in rr), default=None),
                   "oldest": min((x["at"] for x in rr), default=None)}
    return out


if __name__ == "__main__":
    print(json.dumps(calc(*asyncio.run(fetch())), ensure_ascii=False, indent=1, default=str))
```

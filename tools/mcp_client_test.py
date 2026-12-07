"""pickit MCP 서버(mcp_server.py)에 stdio 클라이언트로 접속해 보는 작은 테스트.

1) tools/list로 도구 목록 출력
2) get_latest_report, list_report_runs(limit=3) 호출 → 요약만 출력 (키·개인정보 없음)
3) 실행 전후 logs/mcp_calls.log 줄 수 비교 → "MCP 경유 로그 +N줄"

실행 (프로젝트 폴더에서): .venv/bin/python tools/mcp_client_test.py
"""

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "mcp_server.py"
CALL_LOG = ROOT / "logs" / "mcp_calls.log"


def count_lines(path: Path = CALL_LOG) -> int:
    if not path.exists():
        return 0
    with path.open(encoding="utf-8") as f:
        return sum(1 for _ in f)


def result_dict(res) -> dict:
    """도구 결과(CallToolResult) → dict. structuredContent가 있으면 그것, 없으면 text를 JSON으로."""
    if res.isError:
        text = " ".join(getattr(c, "text", "") for c in res.content)
        return {"ok": False, "error": text[:200]}
    if isinstance(res.structuredContent, dict):
        data = res.structuredContent
        return data.get("result", data) if set(data) == {"result"} else data
    for c in res.content:
        try:
            return json.loads(getattr(c, "text", ""))
        except ValueError:
            continue
    return {"ok": False, "error": "결과를 읽지 못했어요"}


def summarize_report(r: dict) -> str:
    if not r.get("ok"):
        return f"실패: {r.get('error')}"
    rep = r.get("report")
    if not rep:
        return "저장된 보고서 없음"
    cards = ", ".join(f"{c['label']} {c['value']}{c.get('unit') or ''}" for c in rep.get("cards") or [])
    return (f"{rep.get('date')} · {rep.get('status')} · {rep.get('source')} · 이상 징후 {len(rep.get('anomalies') or [])}건"
            + (f"\n    {cards}" if cards else ""))


def summarize_runs(r: dict) -> str:
    if not r.get("ok"):
        return f"실패: {r.get('error')}"
    lines = [f"{r.get('count', 0)}건"]
    for run in r.get("runs") or []:
        reason = f" ({run['reason']})" if run.get("reason") else ""
        lines.append(f"    {run.get('at')} · {run.get('source')} · {run.get('report_date')} · {run.get('status')}{reason}")
    return "\n".join(lines)


async def run() -> int:
    before = count_lines()
    params = StdioServerParameters(command=sys.executable, args=[str(SERVER)], cwd=str(ROOT))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            print(f"[tools/list] 도구 {len(tools)}개")
            for t in tools:
                print(f"  - {t.name}")
            report = result_dict(await session.call_tool("get_latest_report", {}))
            print(f"[get_latest_report] {summarize_report(report)}")
            runs = result_dict(await session.call_tool("list_report_runs", {"limit": 3}))
            print(f"[list_report_runs limit=3] {summarize_runs(runs)}")
    after = count_lines()
    print(f"MCP 경유 로그 +{after - before}줄 ({CALL_LOG.relative_to(ROOT)})")
    return 0 if after - before == 2 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))

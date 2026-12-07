"""Gemini API 검색 엔진 (SEARCH_ENGINE=gemini 일 때 사용).

Google 검색 연동(grounding) + URL 읽기 도구를 켜고 Gemini에게 JSON으로 답하게 한 뒤,
app.py의 JSON 스키마에 맞게 값을 정리해서 claude -p 결과와 똑같은 모양으로 돌려준다.
(검색 도구와 응답 스키마 강제를 같이 못 쓰는 모델이 있어서, 텍스트로 받은 JSON을 직접 검사·정리함)

환경변수: GEMINI_API_KEY (직접 호출할 때 필수), GEMINI_MODEL (기본 gemini-3.5-flash-lite)
중계: GEMINI_PROXY_URL이 있으면 Gemini API 대신 Google Apps Script(proxy/gemini_proxy.gs)로 같은 요청 본문을 보낸다.
      서버 위치(국가) 때문에 Gemini가 막힐 때 쓴다. GEMINI_PROXY_SECRET 필수, 이때 GEMINI_API_KEY는 Apps Script에만 둔다.
상담 챗봇(chat.py)은 검색 도구 없이 답변만 받는 chat_gemini()를 쓴다.
"""

import base64
import json
import os
import re
import threading
import time
import typing

DEFAULT_MODEL = "gemini-3.5-flash-lite"  # 2.5 계열은 새 사용자에게 막혀 있음(404)


class EngineError(Exception):
    """화면에 그대로 보여줄 수 있는 오류 메시지. code는 API 상태 코드(429, 503 등, 모르면 None)."""

    def __init__(self, message: str, code: int | None = None, kind: str | None = None):
        super().__init__(message)
        self.code = code
        self.kind = kind   # 상태 코드로 못 나누는 원인 (예: "location" = 서버 위치 차단)


def model_name() -> str:
    return os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL


# ---------- 응답 JSON 추출·정리 ----------

def extract_json(text: str) -> dict:
    """답변 텍스트에서 JSON 객체를 꺼낸다 (```json 코드 블록이나 앞뒤 설명 문장 허용)."""
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    candidates = [m.group(1)] if m else []
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start:end + 1])
    for c in candidates:
        try:
            data = json.loads(c)
            if isinstance(data, dict):
                return data
        except ValueError:
            continue
    raise EngineError("Gemini 응답에서 JSON을 찾지 못했어요. 다시 시도해 주세요.")


def _types(schema: dict) -> list[str]:
    t = schema.get("type", [])
    return t if isinstance(t, list) else [t]


def coerce(value, schema: dict):
    """스키마 모양으로 값을 맞춘다. 맞출 수 없으면 null(허용 시) 또는 빈 값."""
    types_ = _types(schema)
    nullable = "null" in types_
    if value is None and nullable:
        return None
    if "object" in types_:
        if not isinstance(value, dict):
            return None if nullable else coerce({}, schema)
        props = schema.get("properties", {})
        out = {k: coerce(value.get(k), sub) for k, sub in props.items()}
        if nullable and any(out.get(k) in (None, "") for k in schema.get("required", [])
                            if "string" in _types(props.get(k, {}))):
            return None  # 추천(pick)처럼 필수 글자 값이 비면 통째로 null
        return out
    if "array" in types_:
        items = value if isinstance(value, list) else []
        items = [coerce(v, schema.get("items", {})) for v in items]
        items = [v for v in items if v not in (None, "")]
        return items[: schema.get("maxItems", len(items))]
    if "number" in types_ or "integer" in types_:
        if isinstance(value, bool):
            value = None
        elif isinstance(value, str):  # "129,000원" → 129000
            digits = re.sub(r"[^0-9.]", "", value)
            value = float(digits) if digits.replace(".", "", 1).isdigit() else None
        if isinstance(value, (int, float)):
            if "integer" in types_ or float(value).is_integer():
                return int(value)
            return value
        return None if nullable else 0
    if "string" in types_:
        if value is None or isinstance(value, (dict, list)):
            text = None
        else:
            text = str(value).strip() or None
        if text is not None and "enum" in schema and text not in schema["enum"]:
            text = None
        if text is None:
            return None if nullable else (schema["enum"][len(schema["enum"]) // 2] if "enum" in schema else "")
        return text
    return value


# ---------- 호출 ----------

JSON_INSTRUCTION = """

답변은 설명 없이 아래 JSON 스키마에 맞는 JSON 객체 하나만 출력해. 모르는 값은 null.
{schema}
"""


LOCATION_RE = re.compile(r"location is not supported|unsupported (user )?location", re.I)


def _friendly_error(e: Exception) -> EngineError:
    if isinstance(e, EngineError):   # 중계에서 이미 정리한 오류
        return e
    err = _friendly_message(e)
    err.code = getattr(e, "code", None)
    return err


def _friendly_message(e: Exception) -> EngineError:
    from google.genai import errors
    if isinstance(e, errors.APIError):
        code = e.code
        if code == 429:
            return EngineError("Gemini API 사용 한도를 초과했어요. 잠시 후(또는 내일) 다시 시도하세요.")
        if code in (401, 403):
            return EngineError("Gemini API 키가 올바르지 않거나 권한이 없어요. GEMINI_API_KEY를 확인하세요.")
        if LOCATION_RE.search(e.message or ""):
            return EngineError("이 서버 위치(국가)에서는 Gemini API를 쓸 수 없어요. GEMINI_PROXY_URL(중계) 설정을 확인하세요.",
                               kind="location")
        if code == 400:
            return EngineError(f"Gemini 요청이 거절됐어요: {e.message or '잘못된 요청'}")
        if code == 404:
            return EngineError(f"Gemini 모델 '{model_name()}'을(를) 찾을 수 없어요. GEMINI_MODEL을 확인하세요.")
        if code and code >= 500:
            return EngineError("Gemini 서버에 일시적인 문제가 있어요. 잠시 후 다시 시도하세요.")
        return EngineError(f"Gemini API 오류 ({code}): {e.message or ''}".strip())
    name = type(e).__name__.lower()
    if "timeout" in name:
        return EngineError("Gemini 응답 시간이 너무 오래 걸렸어요. 다시 시도해 주세요.")
    if proxy_url() and ("connect" in name or "network" in name):
        return EngineError("Gemini 중계(Apps Script)에 연결하지 못했어요. GEMINI_PROXY_URL을 확인하세요.")
    return EngineError(f"Gemini 호출 실패: {type(e).__name__}")


def proxy_url() -> str:
    return (os.environ.get("GEMINI_PROXY_URL") or "").strip()


def mode() -> str:
    """"proxy"(Apps Script 중계) 또는 "direct"(Gemini API 직접)."""
    return "proxy" if proxy_url() else "direct"


# ---------- 중계 (Google Apps Script) ----------

def _rest_contents(contents) -> list:
    if isinstance(contents, str):
        return [{"role": "user", "parts": [{"text": contents}]}]
    return [c.model_dump(mode="json", by_alias=True, exclude_none=True) for c in contents]


def rest_body(contents, config) -> dict:
    """SDK의 generate_content(contents, config) → Gemini REST generateContent 요청 본문 (camelCase, 바이트는 base64)."""
    cfg = config.model_dump(mode="json", by_alias=True, exclude_none=True) if config is not None else {}
    for k in ("automaticFunctionCalling", "httpOptions", "shouldReturnHttpResponse"):   # SDK에서만 쓰는 값
        cfg.pop(k, None)
    body = {"contents": _rest_contents(contents)}
    si = cfg.pop("systemInstruction", None)
    if si:
        body["systemInstruction"] = {"parts": [{"text": si}]} if isinstance(si, str) else si
    for k in ("tools", "toolConfig", "safetySettings", "cachedContent", "labels"):
        if k in cfg:
            body[k] = cfg.pop(k)
    if cfg:
        body["generationConfig"] = cfg
    return body


_diag = threading.local()   # 마지막 중계 응답 정보 (관리자 연결 확인용, 요청 스레드마다 따로)


def last_proxy_diag() -> dict | None:
    return getattr(_diag, "last", None)


def _sub_model(ann):
    """필드 타입(Optional·list 포함)에서 pydantic 모델 클래스를 찾는다. dict 값은 그대로 둠(함수 인자 등)."""
    import pydantic
    if isinstance(ann, type):
        return ann if issubclass(ann, pydantic.BaseModel) else None
    if typing.get_origin(ann) is dict:
        return None
    for a in typing.get_args(ann):
        m = _sub_model(a)
        if m:
            return m
    return None


def strip_unknown(cls, data):
    """SDK 모델이 모르는 필드를 지운다. genai 모델은 extra='forbid'라 Gemini가 새 필드를 보내면 ValidationError가 남
    (SDK도 직접 호출할 때 같은 방식으로 지움)."""
    if isinstance(data, list):
        return [strip_unknown(cls, d) for d in data]
    if not isinstance(data, dict):
        return data
    fields = {}
    for name, f in cls.model_fields.items():
        fields[name] = fields[f.alias or name] = f
    out = {}
    for k, v in data.items():
        f = fields.get(k)
        if f is not None:
            m = _sub_model(f.annotation)
            out[k] = strip_unknown(m, v) if m else v
    return out


def _preview(text: str) -> str:
    """응답 앞 300자 (키·비밀값은 가린 뒤 자름)."""
    import claude_errors
    return claude_errors.mask((text or "")[:2000])[:300]


class _ProxyModels:
    def __init__(self, url: str, secret: str, timeout: int):
        self.url, self.secret, self.timeout = url, secret, timeout

    def generate_content(self, model: str, contents, config=None):
        """genai Client.models.generate_content와 같은 모양으로 받아 Apps Script에 POST → GenerateContentResponse.
        Apps Script는 HTTP 상태 코드를 못 바꿔서 {"status": Gemini 상태 코드, "body": Gemini 응답 JSON}으로 받는다.
        비밀값은 본문에 넣음 (Apps Script doPost는 요청 헤더를 읽을 수 없음)."""
        import httpx
        from google.genai import errors, types
        payload = {"secret": self.secret, "model": model, "request": rest_body(contents, config)}
        # Apps Script는 302로 결과 주소로 보냄 → 따라가야 함 (httpx는 POST→GET으로 바꿔서 따라감)
        resp = httpx.post(self.url, json=payload, timeout=self.timeout, follow_redirects=True)
        _diag.last = {"http_status": resp.status_code, "content_type": resp.headers.get("content-type"),
                      "redirects": len(resp.history), "final_host": resp.url.host if resp.history else None,
                      "preview": _preview(resp.text)}
        try:
            out = resp.json()
        except ValueError:
            out = None
        if not isinstance(out, dict) or "status" not in out:
            raise EngineError(f"Gemini 중계(Apps Script) 응답이 올바르지 않아요 (HTTP {resp.status_code}). "
                              "배포 주소와 '모든 사용자' 접근 설정을 확인하세요.", resp.status_code if resp.status_code >= 400 else 502,
                              kind="other")
        status, body = int(out.get("status") or 0), out.get("body")
        err = (body or {}).get("error") if isinstance(body, dict) else None
        if status == 401 and isinstance(err, dict) and err.get("status") == "PROXY_UNAUTHORIZED":
            raise EngineError("Gemini 중계 비밀값이 맞지 않아요. GEMINI_PROXY_SECRET과 스크립트 속성을 확인하세요.", 401)
        if status != 200:
            cls = errors.ServerError if status >= 500 else errors.ClientError
            raise cls(status, body if isinstance(body, dict) else {"error": {"code": status, "message": str(body)[:300]}})
        try:
            return types.GenerateContentResponse.model_validate_json(
                json.dumps(strip_unknown(types.GenerateContentResponse, body)))
        except ValueError as e:   # pydantic ValidationError도 ValueError
            raise EngineError("Gemini 중계 응답을 해석하지 못했어요 (형식 오류). 관리자 연결 확인의 응답 앞부분을 보세요.",
                              kind="other") from e


class _ProxyClient:
    def __init__(self, url: str, secret: str, timeout: int):
        self.models = _ProxyModels(url, secret, timeout)


def _client(timeout: int):
    url = proxy_url()
    if url:
        secret = os.environ.get("GEMINI_PROXY_SECRET")
        if not secret:
            raise EngineError("GEMINI_PROXY_SECRET 환경변수가 설정되지 않았어요 (GEMINI_PROXY_URL을 쓸 때 필수).")
        try:
            from google.genai import types
        except ImportError:
            raise EngineError("google-genai 패키지가 없어요. pip install -r requirements.txt 를 실행하세요.")
        return _ProxyClient(url, secret, timeout), types
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise EngineError("GEMINI_API_KEY 환경변수가 설정되지 않았어요.")
    try:
        from google import genai
        from google.genai import types
    except ImportError:
        raise EngineError("google-genai 패키지가 없어요. pip install -r requirements.txt 를 실행하세요.")
    return genai.Client(api_key=key, http_options=types.HttpOptions(timeout=timeout * 1000)), types


def chat_gemini(system: str, prompt: str, timeout: int, usage: dict | None = None, json_mode: bool = False) -> str:
    """도구 없이(웹 검색 안 함) 답변 텍스트만 받는다. 실패하면 EngineError(code 포함).
    usage에 dict를 넘기면 사용 토큰 수를 usage["tokens"]에 넣어 준다 (응답에 있을 때만).
    json_mode: 응답을 JSON 형식으로 강제 (response_mime_type)."""
    client, types = _client(timeout)
    config = types.GenerateContentConfig(system_instruction=system, temperature=0.4,
                                         **({"response_mime_type": "application/json"} if json_mode else {}))
    try:
        resp = client.models.generate_content(model=model_name(), contents=prompt, config=config)
    except Exception as e:
        raise _friendly_error(e) from e
    text = (resp.text or "").strip()
    if not text:
        raise EngineError("Gemini가 빈 답변을 보냈어요. 다시 시도해 주세요.")
    if usage is not None:
        meta = getattr(resp, "usage_metadata", None)
        usage["tokens"] = getattr(meta, "total_token_count", None) if meta else None
    return text


def call_gemini(prompt: str, schema: dict, timeout: int) -> dict:
    """Gemini + Google 검색으로 답을 받아 schema 모양의 dict로 돌려준다. 실패하면 EngineError."""
    client, types = _client(timeout)
    config = types.GenerateContentConfig(
        tools=[types.Tool(google_search=types.GoogleSearch()),   # Google 검색 연동
               types.Tool(url_context=types.UrlContext())],      # 웹페이지 읽기
        temperature=0.2,
    )
    full_prompt = prompt + JSON_INSTRUCTION.format(schema=json.dumps(schema, ensure_ascii=False))
    try:
        resp = client.models.generate_content(model=model_name(), contents=full_prompt, config=config)
    except Exception as e:
        raise _friendly_error(e) from e

    text = resp.text or ""
    if not text.strip():
        reason = resp.candidates[0].finish_reason if resp.candidates else "응답 없음"
        raise EngineError(f"Gemini가 빈 답변을 보냈어요 ({reason}). 다시 시도해 주세요.")
    data = coerce(extract_json(text), schema)
    usage = resp.usage_metadata
    data["cost_usd"] = None  # 토큰 단가가 모델마다 달라 계산하지 않음 (토큰 수만 기록)
    data["tokens"] = getattr(usage, "total_token_count", None) if usage else None
    return data




def _to_contents(contents: list[dict], types) -> list:
    """actions.clean_contents()가 검사한 [{role, parts}] → genai Content 목록 (thoughtSignature는 base64 → bytes)."""
    out = []
    for turn in contents:
        part = turn["parts"][0]
        if "text" in part:
            p = types.Part(text=part["text"])
        elif "functionCall" in part:
            fc = part["functionCall"]
            sig = part.get("thoughtSignature")
            p = types.Part(function_call=types.FunctionCall(name=fc["name"], args=fc["args"]),
                           thought_signature=base64.b64decode(sig) if sig else None)
        else:
            fr = part["functionResponse"]
            p = types.Part(function_response=types.FunctionResponse(name=fr["name"], response=fr["response"]))
        out.append(types.Content(role=turn["role"], parts=[p]))
    return out


def step_call(system: str, contents: list[dict], tools: dict, timeout: int, usage: dict | None = None) -> dict:
    """Function Calling 한 번 (함수는 실행하지 않음). tools = {이름: (설명, JSON 스키마 또는 None, ...)}.
    → {"type": "call", "name", "args", "signature"(base64 또는 None)} 또는 {"type": "text", "text"(빈 문자열일 수 있음)}.
    호출이 실패하면 EngineError."""
    client, types = _client(timeout)
    decls = [types.FunctionDeclaration(name=n, description=t[0], parameters_json_schema=t[1]) if t[1]
             else types.FunctionDeclaration(name=n, description=t[0]) for n, t in tools.items()]
    config = types.GenerateContentConfig(
        system_instruction=system, temperature=0,
        tools=[types.Tool(function_declarations=decls)],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),   # 실행은 화면에서
        tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="AUTO")),
    )
    try:
        resp = client.models.generate_content(model=model_name(), contents=_to_contents(contents, types), config=config)
    except Exception as e:
        raise _friendly_error(e) from e
    if usage is not None:
        meta = getattr(resp, "usage_metadata", None)
        usage["tokens"] = getattr(meta, "total_token_count", None) if meta else None
    cand = (getattr(resp, "candidates", None) or [None])[0]
    parts = (getattr(getattr(cand, "content", None), "parts", None) or []) if cand else []
    texts = []
    for part in parts:
        if getattr(part, "thought", False):
            continue
        fc = getattr(part, "function_call", None)
        if fc:   # 여러 개를 골라도 첫 번째만 (한 단계씩)
            sig = getattr(part, "thought_signature", None)
            return {"type": "call", "name": fc.name, "args": dict(fc.args or {}),
                    "signature": base64.b64encode(sig).decode() if sig else None}
        if getattr(part, "text", None):
            texts.append(part.text)
    # 최종 답이 비어 있어도 오류로 보지 않음 (화면이 실행 결과로 대신 안내)
    return {"type": "text", "text": "".join(texts).strip()}


def check(timeout: int = 30) -> dict:
    """관리자 "Gemini 연결 확인": 아주 짧은 호출 한 번 → {ok, mode, model, ms, error(종류), message, proxy}."""
    import claude_errors
    _diag.last = None
    t = time.time()
    out = {"mode": mode(), "model": model_name()}
    try:
        chat_gemini("짧게 답해.", "OK라고만 답해.", timeout)
        out.update(ok=True, error=None, message=None)
    except EngineError as e:
        out.update(ok=False, error=claude_errors.error_kind(e), message=str(e))
    out["ms"] = round((time.time() - t) * 1000)
    out["proxy"] = last_proxy_diag() if out["mode"] == "proxy" else None   # HTTP 상태·Content-Type·리다이렉트·응답 앞부분
    return out

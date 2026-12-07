/**
 * Gemini API 중계 (Google Apps Script 웹 앱).
 *
 * Render 서버 위치가 Gemini에서 막혀("User location is not supported") Google 서버를 거쳐 호출한다.
 * 서버(gemini.py)가 보내는 본문: {"secret": 비밀값, "model": 모델 이름, "request": generateContent 요청 본문}
 * 돌려주는 본문: {"status": Gemini 상태 코드, "body": Gemini 응답 JSON}
 *   (Apps Script는 HTTP 상태 코드를 바꿀 수 없어서 항상 200으로 보내고 실제 코드는 status에 담음)
 *
 * 스크립트 속성 (프로젝트 설정 → 스크립트 속성):
 *   GEMINI_API_KEY      Gemini API 키 (코드에 쓰지 않음)
 *   GEMINI_PROXY_SECRET Render 환경변수 GEMINI_PROXY_SECRET과 같은 값
 */

var GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models/";

function doPost(e) {
  var props = PropertiesService.getScriptProperties();
  var req;
  try {
    req = JSON.parse(e.postData.contents);
  } catch (err) {
    return reply_(400, error_(400, "요청 본문이 JSON이 아니에요.", "INVALID_ARGUMENT"));
  }

  var secret = props.getProperty("GEMINI_PROXY_SECRET");
  if (!secret || !req || !same_(String(req.secret || ""), secret)) {
    return reply_(401, error_(401, "proxy secret mismatch", "PROXY_UNAUTHORIZED"));
  }
  var key = props.getProperty("GEMINI_API_KEY");
  if (!key) {
    return reply_(500, error_(500, "스크립트 속성에 GEMINI_API_KEY가 없어요.", "PROXY_NO_KEY"));
  }
  var model = String(req.model || "");
  if (!/^[A-Za-z0-9._-]+$/.test(model) || typeof req.request !== "object" || req.request === null) {
    return reply_(400, error_(400, "모델 이름 또는 요청 본문이 올바르지 않아요.", "INVALID_ARGUMENT"));
  }

  var res;
  try {
    res = UrlFetchApp.fetch(GEMINI_BASE + model + ":generateContent", {
      method: "post",
      contentType: "application/json",
      headers: { "x-goog-api-key": key },
      payload: JSON.stringify(req.request),
      muteHttpExceptions: true,   // 4xx·5xx도 예외 없이 상태 코드와 본문을 그대로 받음
    });
  } catch (err) {
    return reply_(502, error_(502, "Gemini 호출 실패: " + String(err).slice(0, 200), "PROXY_FETCH_FAILED"));
  }

  var code = res.getResponseCode();
  var text = res.getContentText();
  var body;
  try {
    body = JSON.parse(text);
  } catch (err) {
    body = error_(code, text.slice(0, 500), "NON_JSON");
  }
  return reply_(code, body);
}

function doGet() {
  return reply_(405, error_(405, "POST만 받아요.", "METHOD_NOT_ALLOWED"));
}

function reply_(status, body) {
  return ContentService.createTextOutput(JSON.stringify({ status: status, body: body }))
    .setMimeType(ContentService.MimeType.JSON);
}

function error_(code, message, status) {
  return { error: { code: code, message: message, status: status } };
}

// 길이가 같으면 끝까지 비교 (응답 시간으로 비밀값을 추측하기 어렵게)
function same_(a, b) {
  if (a.length !== b.length) return false;
  var diff = 0;
  for (var i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

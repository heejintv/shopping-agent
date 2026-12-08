/**
 * Gemini API 중계 + 쇼핑몰 페이지 가져오기 (Google Apps Script 웹 앱).
 *
 * Render 서버 위치가 Gemini에서 막혀("User location is not supported") Google 서버를 거쳐 호출한다.
 * 서버(gemini.py)가 보내는 본문: {"secret": 비밀값, "model": 모델 이름, "request": generateContent 요청 본문}
 * 돌려주는 본문: {"status": Gemini 상태 코드, "body": Gemini 응답 JSON}
 *   (Apps Script는 HTTP 상태 코드를 바꿀 수 없어서 항상 200으로 보내고 실제 코드는 status에 담음)
 *
 * 페이지 가져오기 (links.py): {"secret": 비밀값, "action": "fetch", "url": 상품 페이지 주소}
 *   Render IP로 다나와 등이 403일 때 Google 서버에서 대신 연다. 비밀값이 맞을 때만, GET만, PAGE_DOMAINS만
 *   (리다이렉트도 한 번씩 도메인 확인), 응답은 앞부분 PAGE_MAX_CHARS 글자만.
 *   돌려주는 본문: {"status": 페이지 상태 코드, "body": {"status_code", "content_type", "url", "html"}}
 *
 * 스크립트 속성 (프로젝트 설정 → 스크립트 속성):
 *   GEMINI_API_KEY      Gemini API 키 (코드에 쓰지 않음)
 *   GEMINI_PROXY_SECRET Render 환경변수 GEMINI_PROXY_SECRET과 같은 값
 */

var GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models/";
// 페이지 가져오기를 허용하는 쇼핑몰 (links.py PROXY_DOMAINS와 같게). 이 도메인과 그 하위 도메인만
var PAGE_DOMAINS = ["danawa.com", "gmarket.co.kr", "auction.co.kr", "11st.co.kr", "ssg.com", "lotteon.com", "coupang.com", "compuzone.co.kr"];
var PAGE_MAX_CHARS = 400000;   // 별점 JSON-LD·제목을 읽을 만큼만 (links.py MAX_BYTES와 같은 크기)
var PAGE_MAX_REDIRECTS = 3;
var PAGE_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36";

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
  if (req.action === "fetch") {
    return fetchPage_(String(req.url || ""));   // 쇼핑몰 페이지 가져오기 (Gemini 키 필요 없음)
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

// 허용한 쇼핑몰 주소만 GET으로 열고, 리다이렉트는 직접 따라가며 도메인을 다시 확인
function fetchPage_(url) {
  var current = url;
  for (var hop = 0; hop <= PAGE_MAX_REDIRECTS; hop++) {
    if (!allowedUrl_(current)) {
      return reply_(403, error_(403, "허용하지 않은 주소예요.", "PROXY_URL_NOT_ALLOWED"));
    }
    var res;
    try {
      res = UrlFetchApp.fetch(current, {
        method: "get",
        followRedirects: false,
        muteHttpExceptions: true,
        headers: { "User-Agent": PAGE_UA, "Accept": "text/html,*/*;q=0.8", "Accept-Language": "ko-KR,ko;q=0.9" },
      });
    } catch (err) {
      return reply_(502, error_(502, "페이지 가져오기 실패: " + String(err).slice(0, 200), "PROXY_FETCH_FAILED"));
    }
    var code = res.getResponseCode();
    if (code >= 300 && code < 400) {
      var loc = header_(res, "Location");
      if (!loc) return reply_(code, page_(code, "", current, ""));
      current = absolute_(current, String(loc));
      continue;
    }
    var type = String(header_(res, "Content-Type") || "");
    var html = !type || /html/i.test(type) ? res.getContentText().slice(0, PAGE_MAX_CHARS) : "";
    return reply_(code, page_(code, type, current, html));
  }
  return reply_(508, error_(508, "리다이렉트가 너무 많아요.", "PROXY_TOO_MANY_REDIRECTS"));
}

function page_(code, type, url, html) {
  return { status_code: code, content_type: type, url: url, html: html };
}

function allowedUrl_(url) {
  var m = /^https?:\/\/([^\/?#:@\s]+)(?::\d+)?(?:[\/?#]|$)/i.exec(url);
  if (!m) return false;
  var host = m[1].toLowerCase();
  return PAGE_DOMAINS.some(function (d) { return host === d || host.slice(-(d.length + 1)) === "." + d; });
}

function absolute_(base, loc) {
  if (/^https?:\/\//i.test(loc)) return loc;
  if (loc.indexOf("//") === 0) return "https:" + loc;
  var origin = /^https?:\/\/[^\/?#]+/i.exec(base)[0];
  return origin + (loc.charAt(0) === "/" ? loc : "/" + loc);
}

function header_(res, name) {
  var headers = res.getHeaders() || {};
  for (var k in headers) {
    if (k.toLowerCase() === name.toLowerCase()) return headers[k];
  }
  return null;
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

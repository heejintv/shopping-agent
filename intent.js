// 챗봇 글자 도우미 (index.html이 <script src="intent.js">로 쓰고, tests/test_intent.py가 node로 불러 테스트함)
// - isActionCommand: 입력이 "행동 명령"(⚡)인지 "상담 질문"(/chat)인지 키워드로만 판단 (Gemini 호출 없음)
// - josa: 받침에 맞게 조사 붙이기 ("로지텍 K295" + 을/를 → "로지텍 K295를")
// - matchOption: ⚡ ask_user 선택지 중 입력과 맞는 것 (없으면 null → 새 명령으로 처리)
// - dealQueryWithin: 검색어를 최대 ms 기다리고, 늦거나 실패하면 대신 쓸 값 (한 번만 결과)
// - dealShort: Gemini 검색어가 없을 때 쓰는 짧은 검색어 (수식어·맛·색을 빼고 뒤쪽 2단어, 브랜드면 브랜드 + 마지막 단어)
// - dealQuery: 핫딜 게시글 제목 → {query(검색어), condition(용량·수량·모델 코드), price(핫딜가)} (AI 없이 규칙으로)
// - matchOptions: 여러 개 선택 입력 ("1, 3", "1번이랑 3번", "테팔이랑 리빙센스") → 맞는 선택지들
(function (root) {
  // 질문이면 상담: 물음표 또는 '어때/할까/만해' 같은 의견을 묻는 말
  const QUESTION = /[?？]|어때|어떄|할까|만해|만한가|괜찮|나을까|좋을까|될까|뭐가|어느|어떤/;
  // 행동 명령 키워드 (찜·저장·담기·빼기·삭제·검색·목록 보기·로그아웃)
  const ACTION = new RegExp([
    "찜",
    "저장",
    "담아",
    "빼\\s*(줘|주세요|줄래|라|기|$)",   // "삼성 빼고 추천해줘"의 '빼고'는 행동 아님
    "삭제",
    "지워",
    "검색\\s*해",
    "찾아\\s*(줘|주세요|봐|$)",
    "목록\\s*(보여|열어|봐)",
    "로그아웃",
    "알림\\s*(걸|등록|추가|해제|꺼|끄|취소|빼|삭제|지워|목록|보여)",   // 관심 상품 핫딜 알림 ("핑크 필통 알림 걸어줘")
    "관심\\s*키워드",
  ].join("|"));

  // 비교 명령은 물음표가 있어도 ⚡ (예: "버즈 비교해줘", "버즈 프로 vs 버즈 FE", "둘 중 뭐가 나아?")
  const COMPARE = /비교|(^|[^a-z])vs\.?([^a-z]|$)|뭐가\s*(더\s*)?(나아|낫|좋을지)/i;

  function isActionCommand(text) {
    const t = String(text || "").trim();
    if (!t) return false;
    if (COMPARE.test(t)) return true;
    if (QUESTION.test(t)) return false;
    return ACTION.test(t);
  }

  // 마지막 글자의 받침: 0 = 없음, 8 = ㄹ, 그 외 = 있음. 한글이 아니면 읽는 소리로 (숫자 2→이, 영어 m→엠)
  const DIGIT = { 0: 1, 1: 8, 2: 0, 3: 1, 4: 0, 5: 0, 6: 1, 7: 8, 8: 8, 9: 0 };   // 영·일·이·삼·사·오·육·칠·팔·구
  const LETTER = { l: 8, m: 1, n: 1, r: 8 };   // 엘·엠·엔·알 (나머지 영어 이름은 받침 없음으로)
  function finalConsonant(word) {
    const t = String(word || "").replace(/[\s"'“”‘’)\]}>.,!?…]+$/u, "");
    const ch = t.slice(-1);
    if (!ch) return 0;
    const code = ch.charCodeAt(0);
    if (code >= 0xac00 && code <= 0xd7a3) return (code - 0xac00) % 28;
    if (/\d/.test(ch)) return DIGIT[ch];
    return LETTER[ch.toLowerCase()] || 0;
  }
  const PAIRS = { "을/를": ["을", "를"], "은/는": ["은", "는"], "이/가": ["이", "가"], "과/와": ["과", "와"], "으로/로": ["으로", "로"] };
  function josa(word, pair) {
    const [withB, without] = PAIRS[pair] || PAIRS["을/를"];
    const f = finalConsonant(word);
    const useWith = pair === "으로/로" ? f !== 0 && f !== 8 : f !== 0;   // ㄹ 받침은 "로"
    return String(word) + (useWith ? withB : without);
  }

  // 선택지 "2. 로지텍 Pebble" ↔ 입력 "2", "2번", "두 번째", "Pebble", "로지텍 pebble" 등
  const ORDINAL = { 첫: 1, 한: 1, 두: 2, 둘: 2, 세: 3, 셋: 3, 네: 4, 넷: 4, 다섯: 5, 여섯: 6 };
  const squash = s => String(s || "").toLowerCase().replace(/[\s"'“”‘’.,!?~·()\[\]-]+/g, "");
  function matchOption(text, options) {
    const list = Array.isArray(options) ? options.filter(o => typeof o === "string" && o.trim()) : [];
    const t = String(text || "").trim();
    if (!t || !list.length) return null;
    // 번호로 고름: "2", "2번", "2번째", "두 번째", "둘째"
    const m = t.match(/^(\d+)\s*(번째|번|째)?(?:\s*(?:거|것|요|으로|로|할게|할래|선택))*\s*[.!]?$/)
      || t.match(/^(첫|한|두|둘|세|셋|네|넷|다섯|여섯)\s*(번째|째|번)(?:\s*(?:거|것|요|으로|로|할게|할래|선택))*\s*[.!]?$/);
    if (m) {
      const n = /^\d+$/.test(m[1]) ? Number(m[1]) : ORDINAL[m[1]];
      const byPrefix = list.find(o => new RegExp(`^\\s*${n}\\s*[.)번:]`).test(o));
      return byPrefix || list[n - 1] || null;
    }
    // 이름으로 고름: 입력과 선택지 이름(앞 번호 뺀 것)이 같거나, 한쪽이 다른 쪽을 포함 (2글자 이상)
    const tt = squash(t);
    const name = o => squash(o.replace(/^\s*\d+\s*[.)번:]\s*/, ""));
    const exact = tt && list.find(o => name(o) === tt || squash(o) === tt);   // "네"처럼 짧아도 똑같으면 답
    if (exact) return exact;
    if (tt.length < 2) return null;
    const hits = list.filter(o => name(o).includes(tt) || (name(o).length >= 2 && tt.includes(name(o))));
    return hits.length === 1 ? hits[0] : null;   // 여러 개에 걸리면 애매하니 답으로 안 봄
  }

  // 여러 개: 쉼표·"이랑/랑/하고/와/과/및/그리고/and/&"로 나눠 각각 matchOption. "1 3"처럼 숫자만 띄어 써도 됨
  const SPLIT = /\s*(?:[,，、/&+]|\s(?:그리고|및|and)\s|(?:이랑|랑|하고|와|과)(?=\s|$)|\s(?=\d))\s*/i;
  function matchOptions(text, options) {
    const t = String(text || "").trim();
    if (!t) return [];
    const parts = t.split(SPLIT).map(x => x.trim()).filter(Boolean);
    const found = [];
    for (const part of parts.length > 1 ? parts : [t]) {
      const m = matchOption(part, options);
      if (m && !found.includes(m)) found.push(m);
    }
    if (!found.length && parts.length > 1) {   // 나눠서 안 맞으면 통째로 한 번 (이름에 "과"가 들어간 경우 등)
      const m = matchOption(t, options);
      if (m) found.push(m);
    }
    return found;
  }

  // 핫딜 제목 정리: "[롯데온] 그린비아 … 200ml 24팩 (24,500원/무료)" → 검색어 "그린비아 …", 조건 "200ml, 24팩", 가격 "24,500원"
  const SHOP = /^\s*(?:\[[^\]]*\]\s*)+/;                       // 맨 앞 [쇼핑몰명] (여러 개여도)
  const TAIL = /\s*\(([^()]*)\)\s*$/;                             // 맨 뒤 (가격/배송)
  const NOT_ALNUM = "(?![A-Za-z0-9])";
  const AMOUNT = new RegExp(
    "(?<![A-Za-z0-9.])(?:\\d+\\s*\\+\\s*\\d+" +             // 2+1
    "|\\d+(?:[.,]\\d+)?\\s*(?:ml|mL|ML|l|L|kg|KG|Kg|g|G|mg|매|개입|개|팩|입|병|캔|봉|박스|포|롤|구|장|ea|EA|매입|족|켤레|리터|미리)" +
    "(?:\\s*[xX×*]\\s*\\d+)?)" + NOT_ALNUM, "g");             // 500ml x 24
  const MODEL = /(?<![A-Za-z0-9])(?=[A-Za-z0-9-]*[A-Za-z])(?=[A-Za-z0-9-]*\d)[A-Za-z0-9][A-Za-z0-9-]{3,}(?![A-Za-z0-9])/g;   // MUVFT421
  const squeeze = s => String(s || "").replace(/\s+/g, " ").replace(/^[\s,/·-]+|[\s,/·-]+$/g, "");
  function dealQuery(title) {
    const noShop = squeeze(String(title || "").replace(SHOP, ""));
    let rest = noShop, price = "";
    const tail = rest.match(TAIL);
    if (tail) {
      price = (tail[1].match(/\d[\d,]*\s*원/) || [""])[0].replace(/\s+/g, "");
      rest = rest.slice(0, tail.index);
    }
    const found = [];
    rest = rest.replace(AMOUNT, m => { found.push(m.replace(/\s+/g, " ")); return " "; });
    rest = rest.replace(MODEL, m => { found.push(m); return " "; });
    const query = squeeze(rest);
    if (query.replace(/\s/g, "").length <= 2) return { query: noShop.slice(0, 100), condition: "", price };   // 너무 짧으면 쇼핑몰명만 뺀 제목
    return { query: query.slice(0, 100), condition: found.join(", ").slice(0, 100), price };
  }

  // Gemini 검색어를 못 받았을 때: 규칙으로 정리한 검색어(dealQuery)에서 원산지·수식어와 ○○맛·○○색을 빼고
  //   - 첫 단어가 브랜드처럼 보이면(영문 또는 알려진 브랜드) → 브랜드 + 마지막 단어 ("밀레 … 티셔츠" → "밀레 티셔츠")
  //   - 아니면 뒤쪽 2단어 ("국내산 전라도식 총각김치" → "전라도식 총각김치")
  const DEAL_MODIFIERS = new Set(("국내산 국산 수입 수입산 외국산 정품 정식 정식수입 병행수입 무료 무료배송 남성 여성 남녀공용 공용 " +
    "남자 여자 아동 유아 키즈 신상 신상품 신제품 특가 초특가 핫딜 최저가 역대급 한정 한정판 단독 당일 당일발송 인기 " +
    "대용량 소용량 새상품 리퍼 리퍼비시 공식 무료반품 신선 국내 해외 해외직구 직구 1+1 2+1").split(" "));
  const DEAL_BRANDS = new Set(("삼성 엘지 애플 로지텍 샤오미 다이슨 필립스 브라운 밀레 노스페이스 나이키 아디다스 뉴발란스 " +
    "휠라 컬럼비아 블랙야크 아이더 코오롱 네파 디스커버리 빈폴 유니클로 무인양품 오뚜기 농심 비비고 풀무원 동원 해태 롯데 " +
    "오리온 빙그레 매일 남양 서울우유 정관장 종근당 쿠쿠 쿠첸 테팔 락앤락 한샘 이케아 앱코 레노버 질레트 도루코 " +
    "유한킴벌리 깨끗한나라 크리넥스 하기스 피죤 다우니 퍼실 아모레 설화수 이니스프리 그린비아 비타민하우스 일동 " +
    "광동 동서 맥심 스타벅스 하림 사조 청정원 백설 종가집 비락 코카콜라 펩시 칠성").split(" "));
  const FLAVOR_COLOR = /.(맛|색)$/;   // 구수한맛·딸기맛·블랙색
  const looksBrand = w => /^[A-Za-z][A-Za-z0-9&.'-]*$/.test(w) || DEAL_BRANDS.has(w);
  function dealShort(title) {
    const words = dealQuery(title).query.split(" ").filter(Boolean);
    const kept = words.filter(w => !DEAL_MODIFIERS.has(w) && !FLAVOR_COLOR.test(w));
    if (!kept.length) return words.slice(0, 2).join(" ");   // 다 빠지면 원래 정리 결과 앞 2단어
    const last = [...kept].reverse().find(w => !/^\d+$/.test(w)) || kept[kept.length - 1];   // "프로 2"의 "2"처럼 숫자만은 건너뜀
    if (kept.length > 2 && looksBrand(kept[0]) && last !== kept[0]) return `${kept[0]} ${last}`;
    return kept.slice(-2).join(" ");
  }

  // 검색어를 최대 ms만큼 기다림: fetchQuery()가 검색어를 주면 {query, source: "gemini"},
  // 시간 초과·실패·빈 값이면 {query: fallback, source: "fallback"}. 결과는 한 번만 (늦게 온 답은 무시)
  function dealQueryWithin(fetchQuery, fallback, ms) {
    return new Promise(resolve => {
      let done = false;
      const finish = (query, source) => { if (!done) { done = true; clearTimeout(timer); resolve({ query, source }); } };
      const timer = setTimeout(() => finish(fallback, "fallback"), ms);
      Promise.resolve().then(fetchQuery).then(
        q => (typeof q === "string" && q.trim() ? finish(q.trim(), "gemini") : finish(fallback, "fallback")),
        () => finish(fallback, "fallback"));
    });
  }

  root.dealQueryWithin = dealQueryWithin;
  root.dealQuery = dealQuery;
  root.dealShort = dealShort;
  root.matchOptions = matchOptions;
  root.isActionCommand = isActionCommand;
  root.josa = josa;
  root.matchOption = matchOption;
  if (typeof module !== "undefined" && module.exports) module.exports = { isActionCommand, josa, matchOption, matchOptions, dealQuery, dealShort, dealQueryWithin };
})(typeof window !== "undefined" ? window : globalThis);

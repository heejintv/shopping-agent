-- 검색 결과 캐시 (최근 검색 목록·공유 링크). Render 무료 서버는 재시작·재배포 때 cache/ 파일이 지워지므로 DB에 보관.
-- 20261209_watch_alerts_search_query.sql 다음에 Supabase SQL Editor에서 Run. 여러 번 실행해도 안전함.
-- 실행 전에도 서버는 동작함 (표가 없으면 파일 캐시로 대신함). 실행하면 그다음 검색부터 DB에 쌓임.
--
-- 최근 검색은 누구나 보는 공개 목록이라 사용자 이메일·user_id 칸은 만들지 않음.
-- 서버(Render)만 SERVICE 키로 읽고 씀 (RLS를 건너뜀). 화면(anon·authenticated)은 직접 읽거나 쓸 수 없음.

create table if not exists public.search_cache (
  key           text primary key check (key ~ '^[0-9a-f]{32}$'),        -- 검색어+조건 해시 (cache/의 파일 이름과 같음)
  query         text not null check (char_length(query) between 1 and 100),
  condition     text check (condition is null or char_length(condition) <= 100),
  result        jsonb not null,                                          -- 검색 결과 JSON 전체
  product_count integer not null default 0 check (product_count >= 0),
  searched_at   timestamptz not null,                                    -- 처음 검색한 시각
  recent_at     timestamptz not null,                                    -- 최근 검색 순서 (저장된 결과로 다시 검색하면 갱신)
  updated_at    timestamptz not null default now()
);
create index if not exists search_cache_recent_idx on public.search_cache (recent_at desc);

alter table public.search_cache enable row level security;
-- 정책을 만들지 않음 → RLS가 켜져 있어 anon·authenticated는 한 줄도 못 봄. 권한도 거둠
revoke all on public.search_cache from anon, authenticated;

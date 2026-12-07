-- 핫딜 [Pickit으로 비교하기] 검색어를 알림과 함께 저장 (서버가 /watch/alerts 처리 때 Gemini로 미리 뽑음).
-- 20261208_watch_alerts_delete.sql 다음에 Supabase SQL Editor에서 Run. 여러 번 실행해도 안전함.
-- 실행 전에도 서버는 이 칸 없이 동작함 (칸이 없다는 400이면 빼고 다시 시도). 실행하면 버튼이 바로 검색어를 넣음.

alter table public.watch_alerts add column if not exists search_query text
  check (search_query is null or char_length(search_query) between 1 and 40);

-- 화면(authenticated)은 읽기만. 쓰기는 서버(SERVICE 키)만이라 update 권한은 그대로 (read_at, deleted_at)

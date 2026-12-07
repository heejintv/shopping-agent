-- 핫딜 알림 정리 (알림 하나 지우기·읽은 알림 지우기·키워드와 같이 지우기·30일 자동 정리).
-- 20261207_watch_alerts.sql 다음에 Supabase SQL Editor에서 Run. 여러 번 실행해도 안전함.
--
-- 지우기 = deleted_at만 채움 (소프트 삭제). 행이 남아 있어서 unique (user_id, link)가 같은 글로 다시 알림이 생기는 걸 막음.
-- 실제 삭제는 서버(SERVICE 키)만: 읽은 지·지운 지 30일 지난 행. 서버는 7일보다 오래된 글은 받지 않아서 지운 글이 다시 살아나지 않음.
-- 화면(authenticated)에는 delete 권한을 주지 않음 → delete 정책은 필요 없음.

alter table public.watch_alerts add column if not exists deleted_at timestamptz;   -- 지운 시각 (null = 보임)

-- 안 읽은 알림 수 (🔔 배지): 지우지 않은 것만
drop index if exists public.watch_alerts_unread_idx;
create index if not exists watch_alerts_unread_idx on public.watch_alerts (user_id) where read_at is null and deleted_at is null;
-- 30일 정리용
create index if not exists watch_alerts_read_at_idx on public.watch_alerts (read_at) where read_at is not null;
create index if not exists watch_alerts_deleted_at_idx on public.watch_alerts (deleted_at) where deleted_at is not null;

-- 본인 것만 수정 (기존 정책 "watch_alerts: 본인만 읽음 표시"가 using·with check 모두 auth.uid() = user_id)
-- 수정할 수 있는 열: read_at, deleted_at 만
revoke update on public.watch_alerts from authenticated;
grant update (read_at, deleted_at) on public.watch_alerts to authenticated;

-- 확인: 아래 결과에 authenticated의 DELETE가 없어야 함
-- select grantee, privilege_type from information_schema.role_table_grants
--  where table_schema = 'public' and table_name = 'watch_alerts' order by grantee, privilege_type;

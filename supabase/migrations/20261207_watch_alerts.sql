-- 관심 상품 핫딜 알림 (watch.py). Supabase 대시보드 → SQL Editor에 붙여 넣고 Run. 여러 번 실행해도 안전함.
-- 서버(Render)는 SERVICE 키로 읽고 쓰므로 RLS를 건너뜀. 아래 정책은 화면(supabase-js)에서 직접 볼 때 본인 것만 보이게.

-- 1) watch_keywords: 사용자가 등록한 관심 키워드 (한 사람당 최대 5개는 서버가 확인)
create table if not exists public.watch_keywords (
  id         bigint generated always as identity primary key,
  user_id    uuid not null default auth.uid() references auth.users (id) on delete cascade,
  keyword    text not null check (char_length(keyword) between 2 and 30),   -- 공백 하나·소문자로 정리된 값
  created_at timestamptz not null default now(),
  unique (user_id, keyword)
);
create index if not exists watch_keywords_keyword_idx on public.watch_keywords (keyword);

alter table public.watch_keywords enable row level security;

drop policy if exists "watch_keywords: 본인만 읽기" on public.watch_keywords;
create policy "watch_keywords: 본인만 읽기"
  on public.watch_keywords for select to authenticated
  using ((select auth.uid()) = user_id);

drop policy if exists "watch_keywords: 본인만 추가" on public.watch_keywords;
create policy "watch_keywords: 본인만 추가"
  on public.watch_keywords for insert to authenticated
  with check ((select auth.uid()) = user_id);

drop policy if exists "watch_keywords: 본인만 삭제" on public.watch_keywords;
create policy "watch_keywords: 본인만 삭제"
  on public.watch_keywords for delete to authenticated
  using ((select auth.uid()) = user_id);

revoke all on public.watch_keywords from anon, authenticated;
grant select, delete on public.watch_keywords to authenticated;
grant insert (user_id, keyword) on public.watch_keywords to authenticated;

-- 2) watch_alerts: n8n이 보낸 핫딜 글을 키워드를 등록한 사용자마다 한 줄씩 (같은 글은 한 번만)
create table if not exists public.watch_alerts (
  id         bigint generated always as identity primary key,
  user_id    uuid not null references auth.users (id) on delete cascade,
  keyword    text not null check (char_length(keyword) between 2 and 30),
  title      text not null check (char_length(title) between 1 and 300),
  link       text not null check (char_length(link) <= 1000 and link ~ '^https?://'),
  posted_at  timestamptz,                -- 핫딜 글이 올라온 시각 (RSS pubDate)
  created_at timestamptz not null default now(),
  read_at    timestamptz,                -- 읽은 시각 (null = 안 읽음)
  unique (user_id, link)
);
create index if not exists watch_alerts_user_created_idx on public.watch_alerts (user_id, created_at desc);
create index if not exists watch_alerts_unread_idx on public.watch_alerts (user_id) where read_at is null;

alter table public.watch_alerts enable row level security;

drop policy if exists "watch_alerts: 본인만 읽기" on public.watch_alerts;
create policy "watch_alerts: 본인만 읽기"
  on public.watch_alerts for select to authenticated
  using ((select auth.uid()) = user_id);

drop policy if exists "watch_alerts: 본인만 읽음 표시" on public.watch_alerts;
create policy "watch_alerts: 본인만 읽음 표시"
  on public.watch_alerts for update to authenticated
  using ((select auth.uid()) = user_id)
  with check ((select auth.uid()) = user_id);

-- 알림 추가는 서버(SERVICE 키)만. 화면은 읽기와 read_at 수정만
revoke all on public.watch_alerts from anon, authenticated;
grant select on public.watch_alerts to authenticated;
grant update (read_at) on public.watch_alerts to authenticated;

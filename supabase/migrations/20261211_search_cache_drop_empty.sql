-- 상품 0개로 저장된 검색 결과 지우기 (예: 12/08 "패딩 / 10만원 이하").
-- 20261210_search_cache.sql 다음에 Supabase SQL Editor에서 Run. 여러 번 실행해도 안전함.
-- 서버는 이제 0개 결과를 저장하지 않고, 이미 있는 0개 결과도 최근 검색·공유 링크에서 빼므로 실행 전에도 화면에는 안 보임.

delete from public.search_cache where product_count = 0;

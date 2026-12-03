-- supabase/tests/course_votes_test.sql
-- Proves the like / dislike rules of migration 0036 (US-207) inside the database itself:
--   1. a guest can read the counts but cannot vote,
--   2. a buyer can like; voting again CHANGES the vote (still one row); 0 takes it back,
--   3. a learner who does not own the course cannot vote (NOT_A_BUYER),
--   4. bad vote values and hidden (draft) courses are refused,
--   5. nobody can write to course_votes directly, or read someone else's vote,
--   6. the counts never say who voted, and my_vote is only MY vote.
--
-- How to run: paste the whole file into the Supabase SQL editor (DEV project only) and click Run.
-- Needs migrations 0035 and 0036. Everything ends with ROLLBACK, so nothing is left behind.
-- Passing = you see "PASS" notices and no ERROR. Any failed check raises an ERROR starting with "FAIL".
--
-- Test users (all rolled back at the end):
--   Buyer A     00000000-0000-4000-8000-0000000000a1   owns the test course
--   Learner B   00000000-0000-4000-8000-0000000000b2   does NOT own it

begin;

-- ---------------------------------------------------------------- helpers (temporary)
-- PASS if running p_sql raises an error that starts with one of the given codes.
create function pg_temp.expect_error(p_label text, p_sql text, p_codes text[])
returns void
language plpgsql
as $$
declare
  v_code text;
begin
  begin
    execute p_sql;
  exception when others then
    foreach v_code in array p_codes loop
      if sqlerrm like v_code || '%' then
        raise notice 'PASS %', p_label;
        return;
      end if;
    end loop;
    raise exception 'FAIL %: unexpected error: %', p_label, sqlerrm;
  end;
  raise exception 'FAIL %: expected an error, but it worked', p_label;
end;
$$;

-- PASS if the query (returning one number) returns exactly p_expected.
create function pg_temp.expect_count(p_label text, p_sql text, p_expected bigint)
returns void
language plpgsql
as $$
declare
  v_count bigint;
begin
  execute p_sql into v_count;
  if v_count is distinct from p_expected then
    raise exception 'FAIL %: expected %, got %', p_label, p_expected, v_count;
  end if;
  raise notice 'PASS %', p_label;
end;
$$;

-- ---------------------------------------------------------------- setup (as postgres)
insert into auth.users (id, email, raw_user_meta_data, aud, role)
values
  ('00000000-0000-4000-8000-0000000000a1', 'test-vote-a@skillforge.test', '{"display_name":"Buyer A"}', 'authenticated', 'authenticated'),
  ('00000000-0000-4000-8000-0000000000b2', 'test-vote-b@skillforge.test', '{"display_name":"Learner B"}', 'authenticated', 'authenticated');

do $$
declare
  v_cat_id    bigint;
  v_course_id bigint;
  v_order_id  bigint;
begin
  insert into public.categories (name, icon, sort_order)
  values ('Test Category (rolled back)', '🧪', 99)
  returning id into v_cat_id;

  insert into public.courses (slug, title, summary, description, category_id, level,
                              duration_hours, price, seats_total, seats_available, is_published)
  values ('test-vote-course', 'Test Vote Course', 'For the test.', 'Used by the test.',
          v_cat_id, 'Beginner', 1, 10.00, 10, 9, true)
  returning id into v_course_id;

  -- A draft course nobody but staff can see.
  insert into public.courses (slug, title, summary, description, category_id, level,
                              duration_hours, price, seats_total, seats_available, is_published)
  values ('test-vote-draft', 'Test Vote Draft', 'For the test.', 'Used by the test.',
          v_cat_id, 'Beginner', 1, 10.00, 10, 10, false);

  -- Buyer A owns the published course through a confirmed order.
  insert into public.orders (user_id, total, idempotency_key)
  values ('00000000-0000-4000-8000-0000000000a1', 10.00, gen_random_uuid())
  returning id into v_order_id;
  insert into public.order_items (order_id, course_id, title_snapshot, unit_price, quantity)
  values (v_order_id, v_course_id, 'Test Vote Course', 10.00, 1);

  raise notice 'PASS setup: courses, buyer and learner created';
end;
$$;

-- ---------------------------------------------------------------- 1. guest
set local role anon;
select set_config('request.jwt.claims', '{"role":"anon"}', true);

select pg_temp.expect_count('1a guest can read the (empty) like count',
  $q$select (public.get_course_votes(
       (select id from public.courses where slug = 'test-vote-course'))->>'like_count')::bigint$q$, 0);
select pg_temp.expect_error('1b guest cannot vote',
  $q$select public.vote_on_course(1, 1)$q$, array['permission denied', 'NOT_SIGNED_IN']);

reset role;

-- ---------------------------------------------------------------- 2. buyer A
set local role authenticated;
select set_config('request.jwt.claims',
  '{"sub":"00000000-0000-4000-8000-0000000000a1","role":"authenticated"}', true);

select public.vote_on_course((select id from public.courses where slug = 'test-vote-course'), 1);
select pg_temp.expect_count('2a A''s like is counted',
  $q$select (public.get_course_votes(
       (select id from public.courses where slug = 'test-vote-course'))->>'like_count')::bigint$q$, 1);
select pg_temp.expect_count('2b my_vote shows A''s own like',
  $q$select (public.get_course_votes(
       (select id from public.courses where slug = 'test-vote-course'))->>'my_vote')::bigint$q$, 1);

select public.vote_on_course((select id from public.courses where slug = 'test-vote-course'), -1);
select pg_temp.expect_count('2c voting again changes the vote (still one row)',
  $q$select count(*) from public.course_votes$q$, 1);
select pg_temp.expect_count('2d it is now a dislike',
  $q$select (public.get_course_votes(
       (select id from public.courses where slug = 'test-vote-course'))->>'dislike_count')::bigint$q$, 1);

-- 4. Bad values and hidden courses.
select pg_temp.expect_error('4a a vote of 5 is refused',
  $q$select public.vote_on_course((select id from public.courses where slug = 'test-vote-course'), 5)$q$,
  array['INVALID_VOTE']);
select pg_temp.expect_error('4b a draft course cannot be voted on',
  $q$select public.vote_on_course(
       (select id from public.courses where slug = 'test-vote-draft'), 1)$q$,
  array['COURSE_NOT_FOUND']);

-- 5. No direct writes, even to your own vote (no INSERT/UPDATE/DELETE grants).
select pg_temp.expect_error('5a direct insert into course_votes is blocked',
  $q$insert into public.course_votes (course_id, user_id, vote)
     values ((select id from public.courses where slug = 'test-vote-course'),
             '00000000-0000-4000-8000-0000000000a1', 1)$q$, array['permission denied']);
select pg_temp.expect_error('5b direct update of course_votes is blocked',
  $q$update public.course_votes set vote = 1$q$, array['permission denied']);

reset role;

-- ---------------------------------------------------------------- 3 + 5 + 6. learner B
set local role authenticated;
select set_config('request.jwt.claims',
  '{"sub":"00000000-0000-4000-8000-0000000000b2","role":"authenticated"}', true);

select pg_temp.expect_error('3a a learner who does not own the course cannot vote',
  $q$select public.vote_on_course((select id from public.courses where slug = 'test-vote-course'), -1)$q$,
  array['NOT_A_BUYER']);
select pg_temp.expect_count('5c B cannot read A''s vote row',
  $q$select count(*) from public.course_votes$q$, 0);
select pg_temp.expect_count('6a B still sees the public count',
  $q$select (public.get_course_votes(
       (select id from public.courses where slug = 'test-vote-course'))->>'dislike_count')::bigint$q$, 1);
select pg_temp.expect_count('6b B''s my_vote is 0 (A''s vote is not B''s)',
  $q$select (public.get_course_votes(
       (select id from public.courses where slug = 'test-vote-course'))->>'my_vote')::bigint$q$, 0);
select pg_temp.expect_count('6c the counts carry no user ids (only 3 keys)',
  $q$select count(*) from jsonb_object_keys(public.get_course_votes(
       (select id from public.courses where slug = 'test-vote-course')))$q$, 3);

reset role;

-- ---------------------------------------------------------------- 2e. A takes the vote back
set local role authenticated;
select set_config('request.jwt.claims',
  '{"sub":"00000000-0000-4000-8000-0000000000a1","role":"authenticated"}', true);

select public.vote_on_course((select id from public.courses where slug = 'test-vote-course'), 0);
select pg_temp.expect_count('2e voting 0 removes A''s vote',
  $q$select count(*) from public.course_votes$q$, 0);

reset role;

rollback;

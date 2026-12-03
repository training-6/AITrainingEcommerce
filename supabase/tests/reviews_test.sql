-- supabase/tests/reviews_test.sql
-- Proves the review rules of migration 0035 (US-206) inside the database itself:
--   1. a guest can read the summary but cannot write a review or vote,
--   2. a buyer can write a review, and writing again EDITS it (one review per course),
--   3. a learner who does not own the course cannot review it (NOT_A_BUYER),
--   4. others can vote helpful / not helpful; nobody can vote on their own review,
--   5. nobody can write to the review tables directly (only through the functions),
--   6. the public review list never returns who wrote a review,
--   7. a customer cannot hide reviews; staff can, and that is written to the audit log,
--   8. a hidden review is gone for others, still visible to its author and to staff,
--      can't be voted on, and editing it does NOT unhide it,
--   9. deleting your review also deletes its votes.
--
-- How to run: paste the whole file into the Supabase SQL editor (DEV project only) and click Run,
-- or: psql "$DEV_DB_URL" -v ON_ERROR_STOP=1 -f supabase/tests/reviews_test.sql
-- Everything happens inside one transaction that ends with ROLLBACK, so nothing is left behind.
-- Passing = you see "PASS" notices and no ERROR. Any failed check raises an ERROR starting with "FAIL".
--
-- Test users (all rolled back at the end):
--   Buyer A     00000000-0000-4000-8000-0000000000a1   owns the test course
--   Learner B   00000000-0000-4000-8000-0000000000b2   does NOT own it
--   Staff       00000000-0000-4000-8000-0000000000c3

begin;

-- ---------------------------------------------------------------- helpers (temporary)
-- PASS if running p_sql raises an error that starts with one of the given codes.
-- "permission denied" counts as a pass when 'permission denied' is listed.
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

-- PASS if the query (a "select count(*) ...") returns exactly p_expected.
create function pg_temp.expect_count(p_label text, p_sql text, p_expected bigint)
returns void
language plpgsql
as $$
declare
  v_count bigint;
begin
  execute p_sql into v_count;
  if v_count <> p_expected then
    raise exception 'FAIL %: expected %, got %', p_label, p_expected, v_count;
  end if;
  raise notice 'PASS %', p_label;
end;
$$;

-- ---------------------------------------------------------------- setup (as postgres)
insert into auth.users (id, email, raw_user_meta_data, aud, role)
values
  ('00000000-0000-4000-8000-0000000000a1', 'test-review-a@skillforge.test', '{"display_name":"Buyer A"}', 'authenticated', 'authenticated'),
  ('00000000-0000-4000-8000-0000000000b2', 'test-review-b@skillforge.test', '{"display_name":"Learner B"}', 'authenticated', 'authenticated'),
  ('00000000-0000-4000-8000-0000000000c3', 'test-review-staff@skillforge.test', '{"display_name":"Staff C"}', 'authenticated', 'authenticated');

-- The SQL editor runs as the database owner, which the profile guard trusts to set a role.
update public.profiles set role = 'staff' where id = '00000000-0000-4000-8000-0000000000c3';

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
  values ('test-review-course', 'Test Review Course', 'For the test.', 'Used by the test.',
          v_cat_id, 'Beginner', 1, 10.00, 10, 9, true)
  returning id into v_course_id;

  -- Buyer A owns the course through a confirmed order (written directly, as place_order would).
  insert into public.orders (user_id, total, idempotency_key)
  values ('00000000-0000-4000-8000-0000000000a1', 10.00, gen_random_uuid())
  returning id into v_order_id;
  insert into public.order_items (order_id, course_id, title_snapshot, unit_price, quantity)
  values (v_order_id, v_course_id, 'Test Review Course', 10.00, 1);

  raise notice 'PASS setup: course, buyer, learner and staff created';
end;
$$;

-- ---------------------------------------------------------------- 1. guest
set local role anon;
select set_config('request.jwt.claims', '{"role":"anon"}', true);

select pg_temp.expect_count('1a guest can read the (empty) summary',
  $q$select (public.get_course_rating_summary(
       (select id from public.courses where slug = 'test-review-course'))->>'review_count')::bigint$q$, 0);
select pg_temp.expect_error('1b guest cannot write a review',
  $q$select public.save_my_review(1, 5, 'hi')$q$, array['permission denied', 'NOT_SIGNED_IN']);
select pg_temp.expect_error('1c guest cannot vote',
  $q$select public.vote_on_review(1, 1)$q$, array['permission denied', 'NOT_SIGNED_IN']);

reset role;

-- ---------------------------------------------------------------- 2. buyer A writes, then edits
set local role authenticated;
select set_config('request.jwt.claims',
  '{"sub":"00000000-0000-4000-8000-0000000000a1","role":"authenticated"}', true);

select public.save_my_review((select id from public.courses where slug = 'test-review-course'), 4, '  Good!  ');
select public.save_my_review((select id from public.courses where slug = 'test-review-course'), 5, 'Great!');

select pg_temp.expect_count('2a writing twice keeps ONE review (the second call edits it)',
  $q$select count(*) from public.course_reviews
      where user_id = '00000000-0000-4000-8000-0000000000a1'$q$, 1);
select pg_temp.expect_count('2b the edit saved the new stars',
  $q$select rating from public.course_reviews
      where user_id = '00000000-0000-4000-8000-0000000000a1'$q$, 5);
select pg_temp.expect_error('2c zero stars is refused',
  $q$select public.save_my_review((select id from public.courses where slug = 'test-review-course'), 0, '')$q$,
  array['INVALID_RATING']);
select pg_temp.expect_error('2d a 1001-character comment is refused',
  $q$select public.save_my_review((select id from public.courses where slug = 'test-review-course'), 3, repeat('a', 1001))$q$,
  array['COMMENT_TOO_LONG']);

-- 5. No direct writes, even to your own review (no INSERT/UPDATE/DELETE grants).
select pg_temp.expect_error('5a direct insert into course_reviews is blocked',
  $q$insert into public.course_reviews (course_id, user_id, rating)
     values ((select id from public.courses where slug = 'test-review-course'),
             '00000000-0000-4000-8000-0000000000a1', 5)$q$, array['permission denied']);
select pg_temp.expect_error('5b a learner cannot unhide or re-rate by direct update',
  $q$update public.course_reviews set is_hidden = false, rating = 1$q$, array['permission denied']);
select pg_temp.expect_error('5c direct insert into review_votes is blocked',
  $q$insert into public.review_votes (review_id, user_id, vote)
     values ((select id from public.course_reviews limit 1), '00000000-0000-4000-8000-0000000000a1', 1)$q$,
  array['permission denied']);

-- 4. You can't vote on your own review.
select pg_temp.expect_error('4a author cannot vote on own review',
  $q$select public.vote_on_review(
       (select id from public.course_reviews where user_id = '00000000-0000-4000-8000-0000000000a1'), 1)$q$,
  array['OWN_REVIEW']);

reset role;

-- ---------------------------------------------------------------- 3 + 4. learner B
set local role authenticated;
select set_config('request.jwt.claims',
  '{"sub":"00000000-0000-4000-8000-0000000000b2","role":"authenticated"}', true);

select pg_temp.expect_error('3a a learner who does not own the course cannot review it',
  $q$select public.save_my_review((select id from public.courses where slug = 'test-review-course'), 1, 'never took it')$q$,
  array['NOT_A_BUYER']);
select pg_temp.expect_count('3b B cannot read A''s raw review row',
  $q$select count(*) from public.course_reviews$q$, 0);

-- B gets A's review id through the PUBLIC list (B can't read the table itself).
select public.vote_on_review(
  (select review_id from public.get_course_reviews(
     (select id from public.courses where slug = 'test-review-course')) limit 1), 1);
select pg_temp.expect_count('4b B''s thumbs up is counted',
  $q$select helpful_count::bigint from public.get_course_reviews(
       (select id from public.courses where slug = 'test-review-course'))$q$, 1);
select public.vote_on_review(
  (select review_id from public.get_course_reviews(
     (select id from public.courses where slug = 'test-review-course')) limit 1), -1);
select pg_temp.expect_count('4c voting again changes the vote (still one vote)',
  $q$select (helpful_count + not_helpful_count)::bigint from public.get_course_reviews(
       (select id from public.courses where slug = 'test-review-course'))$q$, 1);
select pg_temp.expect_count('4d the list shows B''s own vote as -1',
  $q$select my_vote::bigint from public.get_course_reviews(
       (select id from public.courses where slug = 'test-review-course'))$q$, -1);

-- 7. A customer cannot hide reviews.
select pg_temp.expect_error('7a a customer cannot hide a review',
  $q$select public.set_review_hidden(
       (select review_id from public.get_course_reviews(
          (select id from public.courses where slug = 'test-review-course')) limit 1), true)$q$,
  array['NOT_ALLOWED']);

reset role;

-- 6. Anonymous by design: the public list has no column that could identify the author.
do $$
declare
  v_result text := pg_get_function_result('public.get_course_reviews(bigint, integer)'::regprocedure);
begin
  if v_result ~* '(user_id|display_name|email)' then
    raise exception 'FAIL 6 get_course_reviews returns an identifying column: %', v_result;
  end if;
  raise notice 'PASS 6 the public review list never returns who wrote a review';
end;
$$;

-- ---------------------------------------------------------------- 7 + 8. staff hides
set local role authenticated;
select set_config('request.jwt.claims',
  '{"sub":"00000000-0000-4000-8000-0000000000c3","role":"authenticated"}', true);

select public.set_review_hidden(
  (select id from public.course_reviews where user_id = '00000000-0000-4000-8000-0000000000a1'), true);
select pg_temp.expect_count('8a staff still see the hidden review (to unhide it)',
  $q$select count(*) from public.get_course_reviews(
       (select id from public.courses where slug = 'test-review-course')) where is_hidden$q$, 1);

reset role;

select pg_temp.expect_count('7b hiding was written to the audit log',
  $q$select count(*) from public.audit_log
      where action = 'review_hide' and actor_id = '00000000-0000-4000-8000-0000000000c3'$q$, 1);

set local role anon;
select set_config('request.jwt.claims', '{"role":"anon"}', true);
select pg_temp.expect_count('8b a hidden review is left out of the summary',
  $q$select (public.get_course_rating_summary(
       (select id from public.courses where slug = 'test-review-course'))->>'review_count')::bigint$q$, 0);
select pg_temp.expect_count('8c guests do not see a hidden review',
  $q$select count(*) from public.get_course_reviews(
       (select id from public.courses where slug = 'test-review-course'))$q$, 0);
reset role;

set local role authenticated;
select set_config('request.jwt.claims',
  '{"sub":"00000000-0000-4000-8000-0000000000b2","role":"authenticated"}', true);
select pg_temp.expect_count('8d other learners do not see a hidden review',
  $q$select count(*) from public.get_course_reviews(
       (select id from public.courses where slug = 'test-review-course'))$q$, 0);
select pg_temp.expect_error('8e a hidden review cannot be voted on',
  $q$select public.vote_on_review(
       (select review_id from public.get_course_reviews(
          (select id from public.courses where slug = 'test-review-course')) limit 1), 1)$q$,
  array['REVIEW_NOT_FOUND']);
reset role;

set local role authenticated;
select set_config('request.jwt.claims',
  '{"sub":"00000000-0000-4000-8000-0000000000a1","role":"authenticated"}', true);
select pg_temp.expect_count('8f the author still sees their hidden review',
  $q$select count(*) from public.get_course_reviews(
       (select id from public.courses where slug = 'test-review-course')) where is_mine and is_hidden$q$, 1);
select public.save_my_review((select id from public.courses where slug = 'test-review-course'), 5, 'edited');
select pg_temp.expect_count('8g editing a hidden review does NOT unhide it',
  $q$select count(*) from public.course_reviews
      where user_id = '00000000-0000-4000-8000-0000000000a1' and is_hidden$q$, 1);

-- 9. Delete my review: its votes go with it.
select public.delete_my_review((select id from public.courses where slug = 'test-review-course'));
select pg_temp.expect_count('9a my review is deleted',
  $q$select count(*) from public.course_reviews
      where user_id = '00000000-0000-4000-8000-0000000000a1'$q$, 0);
reset role;

select pg_temp.expect_count('9b its votes were deleted too (checked as postgres)',
  $q$select count(*) from public.review_votes
      where user_id = '00000000-0000-4000-8000-0000000000b2'$q$, 0);

rollback;

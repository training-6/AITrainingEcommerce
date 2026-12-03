-- 0035_course_reviews.sql
-- Course reviews (US-206): buyers give 1-5 stars and an optional comment, other signed-in users
-- mark a review "helpful" (thumbs up) or "not helpful" (thumbs down), and staff can hide a review.
--
-- Design choices (explain these to the class):
--   * Only BUYERS may review: you must own the course through a confirmed order. This stops fake
--     reviews, like "verified purchase" on real stores.
--   * Reviews are ANONYMOUS to everyone (some learners are minors). The public functions below
--     never return user_id, name or email; the page shows "Verified learner".
--   * The app never touches these tables directly. It calls the functions at the bottom, which
--     check every rule in the database, so a bypassed page still can't break them (NFR-SEC-05).
--   * No XP or badges for reviewing: rewards would push people to write reviews for points,
--     not to be honest (US-606 ethical gamification).
--
-- A NEW migration on purpose: earlier migrations are already applied, so we never edit them.

-- ---------------------------------------------------------------------------
-- 1) Tables
-- ---------------------------------------------------------------------------
create table public.course_reviews (
  id          bigint generated always as identity primary key,
  -- "cascade": an owner may only delete a course that was never sold (US-710), and a course
  -- with reviews was always sold, so in practice this only cleans up test data.
  course_id   bigint not null references public.courses (id) on delete cascade,
  user_id     uuid   not null references public.profiles (id) on delete cascade,
  rating      smallint not null check (rating between 1 and 5),
  -- A rating on its own is fine (like Google reviews), so the comment may be empty.
  comment     text not null default '' check (char_length(comment) <= 1000),
  -- Set only by staff through set_review_hidden(). Hidden reviews don't count in the average.
  is_hidden   boolean not null default false,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now(),
  -- One review per learner per course. Writing again EDITS your review.
  constraint course_reviews_one_per_user unique (course_id, user_id)
);

-- The unique constraint above already gives a (course_id, user_id) index, which serves
-- "reviews of this course". This one serves the user_id foreign key (cascade deletes).
create index course_reviews_user_id_idx on public.course_reviews (user_id);

create trigger course_reviews_set_updated_at
  before update on public.course_reviews
  for each row execute function public.set_updated_at();

create table public.review_votes (
  review_id   bigint not null references public.course_reviews (id) on delete cascade,
  user_id     uuid   not null references public.profiles (id) on delete cascade,
  -- +1 = thumbs up ("helpful"), -1 = thumbs down ("not helpful"). No vote = no row.
  vote        smallint not null check (vote in (-1, 1)),
  created_at  timestamptz not null default now(),
  -- One vote per learner per review; voting again changes it.
  primary key (review_id, user_id)
);

create index review_votes_user_id_idx on public.review_votes (user_id);

-- ---------------------------------------------------------------------------
-- 2) Security: RLS on, least privilege.
-- Supabase gives new tables to anon/authenticated by default, so start from nothing.
-- ---------------------------------------------------------------------------
alter table public.course_reviews enable row level security;
alter table public.review_votes   enable row level security;

revoke all on public.course_reviews, public.review_votes from anon, authenticated;

-- Signed-in users may READ rows (policies narrow it to their own). There are no insert, update
-- or delete grants: every change goes through the functions below.
grant select on public.course_reviews, public.review_votes to authenticated;

create policy course_reviews_select_own on public.course_reviews
  for select to authenticated
  using (user_id = (select auth.uid()));

-- Staff need the raw rows to moderate.
create policy course_reviews_select_staff on public.course_reviews
  for select to authenticated
  using ((select public.is_staff()));

create policy review_votes_select_own on public.review_votes
  for select to authenticated
  using (user_id = (select auth.uid()));

-- ---------------------------------------------------------------------------
-- 3) Internal helpers (private schema: the app cannot call them)
-- ---------------------------------------------------------------------------

-- True if the CURRENT user owns the course through a confirmed (not cancelled) order.
create or replace function private.caller_owns_course(p_course_id bigint)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1
      from public.orders o
      join public.order_items oi on oi.order_id = o.id
     where o.user_id = (select auth.uid())
       and o.status = 'confirmed'
       and oi.course_id = p_course_id
  );
$$;

-- True if the caller may see this course at all: published, or the caller is staff (draft preview).
create or replace function private.course_is_visible(p_course_id bigint)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1 from public.courses c
     where c.id = p_course_id
       and (c.is_published or public.is_staff())
  );
$$;

-- ---------------------------------------------------------------------------
-- 4) Functions the app calls (all SECURITY DEFINER with an explicit auth.uid() check inside)
-- Error messages start with a CODE, like place_order, so the service can show friendly text.
-- ---------------------------------------------------------------------------

-- Star summary for the top of the reviews section: count, average and how many of each star.
-- Hidden reviews are left out. Anyone (guests too) may call it.
create or replace function public.get_course_rating_summary(p_course_id bigint)
returns jsonb
language sql
stable
security definer
set search_path = ''
as $$
  select jsonb_build_object(
    'review_count', count(r.id),
    'average_rating', coalesce(round(avg(r.rating), 1), 0),
    'star_counts', jsonb_build_object(
      '5', count(r.id) filter (where r.rating = 5),
      '4', count(r.id) filter (where r.rating = 4),
      '3', count(r.id) filter (where r.rating = 3),
      '2', count(r.id) filter (where r.rating = 2),
      '1', count(r.id) filter (where r.rating = 1)
    )
  )
  from public.course_reviews r
  where r.course_id = p_course_id
    and not r.is_hidden
    and private.course_is_visible(p_course_id);
$$;

-- The reviews of one course, most helpful first. NEVER returns who wrote a review.
--   Everyone sees visible reviews. Staff also see hidden ones (to unhide them).
--   The author also sees their own review if it was hidden, so they know why it is missing.
create or replace function public.get_course_reviews(p_course_id bigint, p_limit integer default 50)
returns table (
  review_id          bigint,
  rating             smallint,
  comment            text,
  is_hidden          boolean,
  is_mine            boolean,
  helpful_count      integer,
  not_helpful_count  integer,
  my_vote            smallint,
  created_at         timestamptz,
  updated_at         timestamptz
)
language sql
stable
security definer
set search_path = ''
as $$
  select r.id,
         r.rating,
         r.comment,
         r.is_hidden,
         coalesce(r.user_id = (select auth.uid()), false),
         coalesce(v.helpful, 0)::integer,
         coalesce(v.not_helpful, 0)::integer,
         mine.vote,
         r.created_at,
         r.updated_at
    from public.course_reviews r
    left join lateral (
      select count(*) filter (where rv.vote = 1)  as helpful,
             count(*) filter (where rv.vote = -1) as not_helpful
        from public.review_votes rv
       where rv.review_id = r.id
    ) v on true
    left join public.review_votes mine
      on mine.review_id = r.id and mine.user_id = (select auth.uid())
   where r.course_id = p_course_id
     and private.course_is_visible(p_course_id)
     and (not r.is_hidden or public.is_staff() or r.user_id = (select auth.uid()))
   order by coalesce(v.helpful, 0) - coalesce(v.not_helpful, 0) desc, r.created_at desc
   limit least(greatest(coalesce(p_limit, 50), 1), 100);
$$;

-- Create or edit MY review of a course. Returns the review id.
-- Editing keeps is_hidden as it was, so a hidden review can't be "unhidden" by editing it.
create or replace function public.save_my_review(p_course_id bigint, p_rating integer, p_comment text)
returns bigint
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_user_id   uuid := (select auth.uid());
  v_comment   text := btrim(coalesce(p_comment, ''));
  v_review_id bigint;
begin
  if v_user_id is null then
    raise exception 'NOT_SIGNED_IN: please sign in to review';
  end if;
  if p_rating is null or p_rating not between 1 and 5 then
    raise exception 'INVALID_RATING: rating must be 1 to 5 stars';
  end if;
  if char_length(v_comment) > 1000 then
    raise exception 'COMMENT_TOO_LONG: at most 1000 characters';
  end if;
  if not private.caller_owns_course(p_course_id) then
    raise exception 'NOT_A_BUYER: only learners who own this course can review it';
  end if;

  insert into public.course_reviews (course_id, user_id, rating, comment)
  values (p_course_id, v_user_id, p_rating, v_comment)
  on conflict (course_id, user_id)
  do update set rating = excluded.rating, comment = excluded.comment
  returning id into v_review_id;

  return v_review_id;
end;
$$;

-- Delete MY review of a course (its votes go with it). Deleting nothing is not an error.
create or replace function public.delete_my_review(p_course_id bigint)
returns void
language plpgsql
security definer
set search_path = ''
as $$
begin
  if (select auth.uid()) is null then
    raise exception 'NOT_SIGNED_IN: please sign in first';
  end if;
  delete from public.course_reviews
   where course_id = p_course_id
     and user_id = (select auth.uid());
end;
$$;

-- Thumbs up (1), thumbs down (-1) or take my vote back (0) on someone else's review.
-- Any signed-in user may vote; you can't vote on your own review or on a hidden one.
create or replace function public.vote_on_review(p_review_id bigint, p_vote integer)
returns void
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_user_id uuid := (select auth.uid());
  v_review  public.course_reviews%rowtype;
begin
  if v_user_id is null then
    raise exception 'NOT_SIGNED_IN: please sign in to vote';
  end if;
  if p_vote is null or p_vote not in (-1, 0, 1) then
    raise exception 'INVALID_VOTE: vote must be -1, 0 or 1';
  end if;

  select * into v_review from public.course_reviews where id = p_review_id;
  if not found or v_review.is_hidden or not private.course_is_visible(v_review.course_id) then
    raise exception 'REVIEW_NOT_FOUND: review % is not available', p_review_id;
  end if;
  if v_review.user_id = v_user_id then
    raise exception 'OWN_REVIEW: you cannot vote on your own review';
  end if;

  if p_vote = 0 then
    delete from public.review_votes where review_id = p_review_id and user_id = v_user_id;
  else
    insert into public.review_votes (review_id, user_id, vote)
    values (p_review_id, v_user_id, p_vote)
    on conflict (review_id, user_id) do update set vote = excluded.vote;
  end if;
end;
$$;

-- Staff and owner hide or unhide a review (moderation). Every change goes in the audit log.
create or replace function public.set_review_hidden(p_review_id bigint, p_hidden boolean)
returns void
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_old public.course_reviews%rowtype;
begin
  if not public.is_staff() then
    raise exception 'NOT_ALLOWED: only staff can hide reviews';
  end if;

  select * into v_old from public.course_reviews where id = p_review_id;
  if not found then
    raise exception 'REVIEW_NOT_FOUND: review % does not exist', p_review_id;
  end if;
  if v_old.is_hidden = coalesce(p_hidden, false) then
    return;  -- nothing changes, so nothing to log
  end if;

  update public.course_reviews set is_hidden = coalesce(p_hidden, false) where id = p_review_id;

  perform private.write_audit(
    case when p_hidden then 'review_hide' else 'review_unhide' end,
    'review',
    p_review_id::text,
    jsonb_build_object('is_hidden', v_old.is_hidden, 'course_id', v_old.course_id),
    jsonb_build_object('is_hidden', coalesce(p_hidden, false), 'course_id', v_old.course_id)
  );
end;
$$;

-- ---------------------------------------------------------------------------
-- 5) Who may call what. Postgres lets PUBLIC run new functions by default, so revoke first.
-- ---------------------------------------------------------------------------
revoke all on function private.caller_owns_course(bigint) from public, anon, authenticated;
revoke all on function private.course_is_visible(bigint) from public, anon, authenticated;

revoke all on function public.get_course_rating_summary(bigint)      from public, anon, authenticated;
revoke all on function public.get_course_reviews(bigint, integer)    from public, anon, authenticated;
revoke all on function public.save_my_review(bigint, integer, text)  from public, anon, authenticated;
revoke all on function public.delete_my_review(bigint)               from public, anon, authenticated;
revoke all on function public.vote_on_review(bigint, integer)        from public, anon, authenticated;
revoke all on function public.set_review_hidden(bigint, boolean)     from public, anon, authenticated;

-- Reading reviews is public (guests can browse the catalog).
grant execute on function public.get_course_rating_summary(bigint)   to anon, authenticated;
grant execute on function public.get_course_reviews(bigint, integer) to anon, authenticated;
-- Changing things needs an account; the functions check the rest.
grant execute on function public.save_my_review(bigint, integer, text) to authenticated;
grant execute on function public.delete_my_review(bigint)              to authenticated;
grant execute on function public.vote_on_review(bigint, integer)       to authenticated;
grant execute on function public.set_review_hidden(bigint, boolean)    to authenticated;

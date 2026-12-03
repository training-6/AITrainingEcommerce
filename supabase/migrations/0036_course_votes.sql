-- 0036_course_votes.sql
-- Like / dislike a course (US-207): learners who own a course give it a thumbs up or a
-- thumbs down. The course page shows how many of each.
--
-- Design choices (explain these to the class):
--   * Only BUYERS may vote, the same rule as reviews (0035). Someone who never took the course
--     can't pile on dislikes, so the counts stay honest.
--   * One vote per learner per course. Voting again CHANGES your vote; voting 0 takes it back.
--   * Votes are anonymous: the public function returns only the counts and YOUR own vote.
--   * The app never writes the table directly. It calls vote_on_course(), which checks every
--     rule in the database, so a bypassed page still can't break them (NFR-SEC-05).
--   * No XP or badges for voting (US-606 ethical gamification).
--
-- Needs 0035 first: it reuses private.caller_owns_course() and private.course_is_visible().
-- A NEW migration on purpose: earlier migrations are never edited.

-- ---------------------------------------------------------------------------
-- 1) Table
-- ---------------------------------------------------------------------------
create table public.course_votes (
  course_id   bigint not null references public.courses (id) on delete cascade,
  user_id     uuid   not null references public.profiles (id) on delete cascade,
  -- +1 = thumbs up ("like"), -1 = thumbs down ("dislike"). No vote = no row.
  vote        smallint not null check (vote in (-1, 1)),
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now(),
  -- One vote per learner per course. The primary key index also serves "votes of this course".
  primary key (course_id, user_id)
);

-- Serves the user_id foreign key (cascade deletes when a profile is removed).
create index course_votes_user_id_idx on public.course_votes (user_id);

create trigger course_votes_set_updated_at
  before update on public.course_votes
  for each row execute function public.set_updated_at();

-- ---------------------------------------------------------------------------
-- 2) Security: RLS on, least privilege.
-- ---------------------------------------------------------------------------
alter table public.course_votes enable row level security;

revoke all on public.course_votes from anon, authenticated;

-- Signed-in users may read only their OWN vote rows. No insert/update/delete grants:
-- every change goes through vote_on_course().
grant select on public.course_votes to authenticated;

create policy course_votes_select_own on public.course_votes
  for select to authenticated
  using (user_id = (select auth.uid()));

-- ---------------------------------------------------------------------------
-- 3) Functions the app calls (SECURITY DEFINER with an explicit auth.uid() check inside)
-- ---------------------------------------------------------------------------

-- Like and dislike counts for a course, plus the caller's own vote (0 for guests / no vote).
-- Anyone (guests too) may call it. Never says WHO voted.
create or replace function public.get_course_votes(p_course_id bigint)
returns jsonb
language sql
stable
security definer
set search_path = ''
as $$
  select jsonb_build_object(
    'like_count',    count(*) filter (where cv.vote = 1),
    'dislike_count', count(*) filter (where cv.vote = -1),
    'my_vote',       coalesce(max(cv.vote) filter (where cv.user_id = (select auth.uid())), 0)
  )
  from public.course_votes cv
  where cv.course_id = p_course_id
    and private.course_is_visible(p_course_id);
$$;

-- Thumbs up (1), thumbs down (-1) or take my vote back (0) on a course I own.
create or replace function public.vote_on_course(p_course_id bigint, p_vote integer)
returns void
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_user_id uuid := (select auth.uid());
begin
  if v_user_id is null then
    raise exception 'NOT_SIGNED_IN: please sign in to vote';
  end if;
  if p_vote is null or p_vote not in (-1, 0, 1) then
    raise exception 'INVALID_VOTE: vote must be -1, 0 or 1';
  end if;
  if not private.course_is_visible(p_course_id) then
    raise exception 'COURSE_NOT_FOUND: course % is not available', p_course_id;
  end if;
  if not private.caller_owns_course(p_course_id) then
    raise exception 'NOT_A_BUYER: only learners who own this course can vote on it';
  end if;

  if p_vote = 0 then
    delete from public.course_votes where course_id = p_course_id and user_id = v_user_id;
  else
    insert into public.course_votes (course_id, user_id, vote)
    values (p_course_id, v_user_id, p_vote)
    on conflict (course_id, user_id) do update set vote = excluded.vote;
  end if;
end;
$$;

-- ---------------------------------------------------------------------------
-- 4) Who may call what. Postgres lets PUBLIC run new functions by default, so revoke first.
-- ---------------------------------------------------------------------------
revoke all on function public.get_course_votes(bigint)        from public, anon, authenticated;
revoke all on function public.vote_on_course(bigint, integer) from public, anon, authenticated;

-- Reading the counts is public (guests can browse the catalog).
grant execute on function public.get_course_votes(bigint)        to anon, authenticated;
-- Voting needs an account; the function checks ownership.
grant execute on function public.vote_on_course(bigint, integer) to authenticated;

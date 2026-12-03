"""Like / dislike a whole course with a thumbs up or thumbs down (US-207).

How this module works:

- Every read and write is a call to a DATABASE FUNCTION (supabase/migrations/0036).
  The database checks the rules (signed in, owns the course, one vote each), so a
  bypassed page still can't break them.
- The vote values and the "click again to take it back" rule are the same as for
  review votes, so we reuse them from reviews.py instead of writing them twice.
- Nothing here is cached: "my vote" is different for every visitor.
"""

import re

from app.models.domain import ActionResult, CourseVotes
from app.services import auth
from app.services.reviews import GENERIC_ERROR, VOTE_HELPFUL, VOTE_NONE, VOTE_NOT_HELPFUL
from app.services.supabase_client import get_client
from app.utils.log import get_logger

logger = get_logger(__name__)

# Same numbers as review votes: +1 like, -1 dislike, 0 take my vote back.
VOTE_LIKE = VOTE_HELPFUL
VOTE_DISLIKE = VOTE_NOT_HELPFUL

# Friendly text for each error code vote_on_course can raise.
COURSE_VOTE_ERRORS = {
    "NOT_SIGNED_IN": "Sign in to vote on courses.",
    "INVALID_VOTE": GENERIC_ERROR,
    "COURSE_NOT_FOUND": "That course is no longer available.",
    "NOT_A_BUYER": "Only learners who own this course can vote on it.",
}

_ERROR_CODE = re.compile(r"\b([A-Z][A-Z_]{3,})\b")


def _friendly_error(error: Exception) -> str:
    """Find the first known CODE in a database error and return its friendly text."""
    for code in _ERROR_CODE.findall(str(error)):
        if code in COURSE_VOTE_ERRORS:
            return COURSE_VOTE_ERRORS[code]
    return GENERIC_ERROR


def _to_votes(raw: dict | None) -> CourseVotes:
    """Turn the database JSON into CourseVotes. Missing data means "no votes yet"."""
    raw = raw or {}
    return CourseVotes(
        like_count=int(raw.get("like_count") or 0),
        dislike_count=int(raw.get("dislike_count") or 0),
        my_vote=int(raw.get("my_vote") or 0),
    )


def get_course_votes(course_id: int) -> CourseVotes:
    """Like and dislike counts for a course, and the signed-in user's own vote. Public."""
    response = get_client().rpc("get_course_votes", {"p_course_id": course_id}).execute()
    return _to_votes(response.data)


def vote_on_course(course_id: int, vote_value: int) -> ActionResult:
    """Like (1), dislike (-1) or remove my vote (0). The database checks I own the course."""
    if auth.current_user() is None:
        return ActionResult(ok=False, message=COURSE_VOTE_ERRORS["NOT_SIGNED_IN"])
    if vote_value not in (VOTE_LIKE, VOTE_DISLIKE, VOTE_NONE):
        return ActionResult(ok=False, message=GENERIC_ERROR)
    try:
        get_client().rpc(
            "vote_on_course", {"p_course_id": course_id, "p_vote": vote_value}
        ).execute()
    except Exception as error:
        logger.warning("vote_on_course failed: course_id=%s %s", course_id, type(error).__name__)
        return ActionResult(ok=False, message=_friendly_error(error))
    return ActionResult(ok=True)

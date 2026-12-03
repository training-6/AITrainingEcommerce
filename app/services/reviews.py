"""Course reviews: star ratings, comments and helpful votes (US-206).

How this module works (read this first):

- Every read and write is a call to a DATABASE FUNCTION (supabase/migrations/0035).
  The database checks the rules (only buyers review, one review per course, no voting
  on your own review, only staff hide), so a bypassed page still can't break them.
- Reviews are anonymous: the database never sends back who wrote a review.
- Nothing here is cached: "my review" and "my vote" differ for every visitor.
- Errors from the database start with a CODE ("NOT_A_BUYER: ..."), and we turn each
  code into friendly text, the same way orders.py does for place_order.
"""

import re

from app.models.domain import ActionResult, RatingSummary, Review
from app.services import auth
from app.services.supabase_client import get_client
from app.utils.log import get_logger

logger = get_logger(__name__)

MIN_RATING = 1
MAX_RATING = 5
COMMENT_MAX = 1000  # same limit as the database CHECK constraint
REVIEWS_PER_COURSE = 50

# The thumbs: +1 helpful, -1 not helpful, 0 take my vote back.
VOTE_HELPFUL = 1
VOTE_NOT_HELPFUL = -1
VOTE_NONE = 0

GENERIC_ERROR = "Something went wrong, please try again."

# Friendly text for each error code the review functions can raise.
REVIEW_ERRORS = {
    "NOT_SIGNED_IN": "Please sign in first.",
    "INVALID_RATING": "Pick 1 to 5 stars.",
    "COMMENT_TOO_LONG": f"Keep your comment to {COMMENT_MAX} characters or fewer.",
    "NOT_A_BUYER": "Only learners who own this course can review it.",
    "INVALID_VOTE": GENERIC_ERROR,
    "REVIEW_NOT_FOUND": "That review is no longer available.",
    "OWN_REVIEW": "You can't vote on your own review.",
    "NOT_ALLOWED": "Only staff can hide or show reviews.",
}

_ERROR_CODE = re.compile(r"\b([A-Z][A-Z_]{3,})\b")


def _friendly_error(error: Exception) -> str:
    """Find the first known CODE in a database error and return its friendly text."""
    for code in _ERROR_CODE.findall(str(error)):
        if code in REVIEW_ERRORS:
            return REVIEW_ERRORS[code]
    return GENERIC_ERROR


# ---------------------------------------------------------------- pure helpers (easy to test)
def empty_summary() -> RatingSummary:
    return RatingSummary(
        review_count=0,
        average_rating=0.0,
        star_counts={stars: 0 for stars in range(MAX_RATING, MIN_RATING - 1, -1)},
    )


def validate_review(rating: int | None, comment: str) -> dict[str, str]:
    """Return {field: message} for each problem, or {} when the review is OK.

    The database checks the same rules again; checking here first lets the page
    show the message next to the right field without a round trip.
    """
    errors: dict[str, str] = {}
    if rating is None or not MIN_RATING <= rating <= MAX_RATING:
        errors["rating"] = REVIEW_ERRORS["INVALID_RATING"]
    if len(comment.strip()) > COMMENT_MAX:
        errors["comment"] = REVIEW_ERRORS["COMMENT_TOO_LONG"]
    return errors


def next_vote(current_vote: int, clicked_vote: int) -> int:
    """Clicking the thumb you already picked takes your vote back (like most apps)."""
    return VOTE_NONE if current_vote == clicked_vote else clicked_vote


def _to_summary(raw: dict | None) -> RatingSummary:
    """Turn the database JSON into a RatingSummary with int star keys."""
    if not raw:
        return empty_summary()
    summary = empty_summary()
    summary["review_count"] = int(raw.get("review_count") or 0)
    summary["average_rating"] = float(raw.get("average_rating") or 0)
    for stars, count in (raw.get("star_counts") or {}).items():
        summary["star_counts"][int(stars)] = int(count or 0)
    return summary


def _to_review(row: dict) -> Review:
    return Review(
        review_id=int(row["review_id"]),
        rating=int(row["rating"]),
        comment=str(row.get("comment") or ""),
        is_hidden=bool(row.get("is_hidden")),
        is_mine=bool(row.get("is_mine")),
        helpful_count=int(row.get("helpful_count") or 0),
        not_helpful_count=int(row.get("not_helpful_count") or 0),
        my_vote=int(row.get("my_vote") or 0),
        created_at=str(row.get("created_at") or ""),
        updated_at=str(row.get("updated_at") or ""),
    )


# ---------------------------------------------------------------- reading
def get_rating_summary(course_id: int) -> RatingSummary:
    """Review count, average stars and count per star (hidden reviews left out). Public."""
    response = get_client().rpc("get_course_rating_summary", {"p_course_id": course_id}).execute()
    return _to_summary(response.data)


def list_reviews(course_id: int) -> list[Review]:
    """Reviews of a course, most helpful first, with the signed-in user's own review on top.

    Guests and customers get visible reviews only; staff also get hidden ones.
    """
    response = (
        get_client()
        .rpc("get_course_reviews", {"p_course_id": course_id, "p_limit": REVIEWS_PER_COURSE})
        .execute()
    )
    reviews = [_to_review(row) for row in response.data or []]
    # sorted() keeps the database order for everything else (it is a "stable" sort).
    return sorted(reviews, key=lambda review: not review["is_mine"])


def find_my_review(reviews: list[Review]) -> Review | None:
    return next((review for review in reviews if review["is_mine"]), None)


# ---------------------------------------------------------------- writing
def save_review(course_id: int, rating: int | None, comment: str) -> ActionResult:
    """Create or edit the signed-in user's review. The database checks they own the course."""
    if auth.current_user() is None:
        return ActionResult(ok=False, message=REVIEW_ERRORS["NOT_SIGNED_IN"])
    errors = validate_review(rating, comment)
    if errors:
        return ActionResult(
            ok=False, message="Please fix the highlighted fields.", data={"errors": errors}
        )
    try:
        get_client().rpc(
            "save_my_review",
            {"p_course_id": course_id, "p_rating": rating, "p_comment": comment.strip()},
        ).execute()
    except Exception as error:
        logger.warning("save_my_review failed: course_id=%s %s", course_id, type(error).__name__)
        return ActionResult(ok=False, message=_friendly_error(error))
    return ActionResult(ok=True, message="Thanks! Your review is saved.")


def delete_my_review(course_id: int) -> ActionResult:
    if auth.current_user() is None:
        return ActionResult(ok=False, message=REVIEW_ERRORS["NOT_SIGNED_IN"])
    try:
        get_client().rpc("delete_my_review", {"p_course_id": course_id}).execute()
    except Exception as error:
        logger.warning("delete_my_review failed: course_id=%s %s", course_id, type(error).__name__)
        return ActionResult(ok=False, message=_friendly_error(error))
    return ActionResult(ok=True, message="Your review was deleted.")


def vote(review_id: int, vote_value: int) -> ActionResult:
    """Thumbs up (1), thumbs down (-1) or remove my vote (0) on someone else's review."""
    if auth.current_user() is None:
        return ActionResult(ok=False, message="Sign in to vote on reviews.")
    if vote_value not in (VOTE_HELPFUL, VOTE_NOT_HELPFUL, VOTE_NONE):
        return ActionResult(ok=False, message=GENERIC_ERROR)
    try:
        get_client().rpc(
            "vote_on_review", {"p_review_id": review_id, "p_vote": vote_value}
        ).execute()
    except Exception as error:
        logger.warning("vote_on_review failed: review_id=%s %s", review_id, type(error).__name__)
        return ActionResult(ok=False, message=_friendly_error(error))
    return ActionResult(ok=True)


def set_hidden(review_id: int, hidden: bool) -> ActionResult:
    """Staff: hide or show a review. The database checks the role and writes the audit log."""
    if auth.current_user() is None:
        return ActionResult(ok=False, message=REVIEW_ERRORS["NOT_SIGNED_IN"])
    try:
        get_client().rpc(
            "set_review_hidden", {"p_review_id": review_id, "p_hidden": hidden}
        ).execute()
    except Exception as error:
        logger.warning("set_review_hidden failed: review_id=%s %s", review_id, type(error).__name__)
        return ActionResult(ok=False, message=_friendly_error(error))
    return ActionResult(ok=True, message="Review hidden." if hidden else "Review is visible again.")

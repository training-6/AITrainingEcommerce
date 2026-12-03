"""Review UI: star rows, the rating summary, one review card and the review form (US-206).

Components only DRAW things and report what the user clicked. The page decides what
to do with a click and calls app/services/reviews.py, which talks to the database.

Accessibility (doc 02 section 8): stars are always paired with words ("4 out of 5
stars"), and the thumbs buttons have text labels, never icons alone.
Review comments are user text, so they are always passed through escape_markdown.
"""

from datetime import datetime
from typing import Literal

import streamlit as st

from app.models.domain import RatingSummary, Review
from app.services.reviews import COMMENT_MAX, MAX_RATING, VOTE_HELPFUL, VOTE_NOT_HELPFUL
from app.utils.text import escape_markdown

ReviewAction = Literal["helpful", "not_helpful", "hide", "unhide"]

FULL_STAR = "★"
EMPTY_STAR = "☆"
# Reviews are anonymous (some learners are minors), so every reviewer gets this label.
ANONYMOUS_NAME = "Verified learner"


# ---------------------------------------------------------------- pure helpers
def star_row(rating: float) -> str:
    """5 stars with the rating filled in, e.g. 3.6 -> "★★★★☆" (rounded to whole stars)."""
    filled = min(max(round(rating), 0), MAX_RATING)
    return FULL_STAR * filled + EMPTY_STAR * (MAX_RATING - filled)


def rating_words(rating: float) -> str:
    """The same rating in words, for screen readers and people who skim: "4.5 out of 5"."""
    return f"{rating:g} out of {MAX_RATING}"


def review_count_label(count: int) -> str:
    return f"{count} review" if count == 1 else f"{count} reviews"


def format_review_date(timestamp: str) -> str:
    """ "2026-11-01T10:00:00+00:00" -> "Nov 1, 2026". Unknown formats are shown as given."""
    try:
        moment = datetime.fromisoformat(timestamp)
    except ValueError:
        return timestamp
    return f"{moment:%b} {moment.day}, {moment.year}"


def was_edited(review: Review) -> bool:
    """True if the review changed after it was first written (compared to the minute)."""
    return review["updated_at"][:16] != review["created_at"][:16]


# ---------------------------------------------------------------- drawing
def rating_line(summary: RatingSummary) -> None:
    """One short line under the course title: "★★★★☆ 4.3 (12 reviews)"."""
    if summary["review_count"] == 0:
        st.caption("No reviews yet")
        return
    average = summary["average_rating"]
    st.markdown(
        f"{star_row(average)} **{average:g}** out of {MAX_RATING} · "
        f"{review_count_label(summary['review_count'])}"
    )


def rating_summary(summary: RatingSummary) -> None:
    """Big average on the left, one bar per star level on the right (like Google reviews)."""
    count = summary["review_count"]
    average = summary["average_rating"]
    with st.container(border=True):
        left, right = st.columns([1, 2], gap="medium", vertical_alignment="center")
        with left:
            st.markdown(f"## {average:g}")
            st.markdown(star_row(average))
            st.caption(f"{rating_words(average)} · {review_count_label(count)}")
        with right:
            for stars in range(MAX_RATING, 0, -1):
                stars_count = summary["star_counts"].get(stars, 0)
                share = stars_count / count if count else 0.0
                star_word = "star" if stars == 1 else "stars"
                # The bar label carries the numbers in words, so the bar is never the only signal.
                st.progress(share, text=f"{stars} {star_word}: {stars_count}")


def review_card(
    review: Review, *, can_vote: bool, can_moderate: bool, key_prefix: str = "review"
) -> ReviewAction | None:
    """Draw one review. Return what the user clicked this run, or None.

    can_vote:     signed in AND not your own review (the database checks this again).
    can_moderate: staff or owner, who get a Hide / Show button.
    """
    review_id = review["review_id"]
    action: ReviewAction | None = None
    with st.container(border=True):
        with st.container(horizontal=True, gap="small", vertical_alignment="center"):
            st.markdown(
                f":material/verified_user: **{'You' if review['is_mine'] else ANONYMOUS_NAME}**"
            )
            date_text = format_review_date(review["created_at"])
            if was_edited(review):
                date_text += " (edited)"
            st.caption(date_text)
            if review["is_hidden"]:
                st.badge("Hidden by staff", icon=":material/visibility_off:", color="orange")

        st.markdown(f"{star_row(review['rating'])} {rating_words(review['rating'])}")
        if review["comment"]:
            st.markdown(escape_markdown(review["comment"]))  # user text: never as Markdown
        if review["is_hidden"] and review["is_mine"]:
            st.caption("Staff hid this review, so other learners can't see it.")

        with st.container(horizontal=True, gap="small"):
            helpful_clicked = st.button(
                f"Helpful · {review['helpful_count']}",
                key=f"{key_prefix}_up_{review_id}",
                icon=":material/thumb_up:",
                # The filled (primary) style shows the vote I already gave.
                type="primary" if review["my_vote"] == VOTE_HELPFUL else "secondary",
                disabled=not can_vote,
                help=None if can_vote else _vote_disabled_reason(review),
            )
            not_helpful_clicked = st.button(
                f"Not helpful · {review['not_helpful_count']}",
                key=f"{key_prefix}_down_{review_id}",
                icon=":material/thumb_down:",
                type="primary" if review["my_vote"] == VOTE_NOT_HELPFUL else "secondary",
                disabled=not can_vote,
                help=None if can_vote else _vote_disabled_reason(review),
            )
            if helpful_clicked:
                action = "helpful"
            elif not_helpful_clicked:
                action = "not_helpful"
            if can_moderate:
                if review["is_hidden"]:
                    if st.button(
                        "Show", key=f"{key_prefix}_show_{review_id}", icon=":material/visibility:"
                    ):
                        action = "unhide"
                elif st.button(
                    "Hide", key=f"{key_prefix}_hide_{review_id}", icon=":material/visibility_off:"
                ):
                    action = "hide"
    return action


def _vote_disabled_reason(review: Review) -> str:
    if review["is_mine"]:
        return "You can't vote on your own review."
    if review["is_hidden"]:
        return "Hidden reviews can't be voted on."
    return "Sign in to vote on reviews."


def review_form(
    existing: Review | None, *, key: str = "review_form"
) -> tuple[int | None, str] | None:
    """Stars + optional comment in a form. Return (rating 1-5 or None, comment) when submitted.

    st.feedback("stars") gives 0-4 (or None when nothing is picked), so we add 1.
    """
    with st.form(key, border=True):
        st.markdown("**Your rating**")
        star_index = st.feedback(
            "stars",
            key=f"{key}_stars",
            default=existing["rating"] - 1 if existing else None,
        )
        comment = st.text_area(
            "Your comment (optional)",
            value=existing["comment"] if existing else "",
            max_chars=COMMENT_MAX,
            placeholder="What did you learn? Who would you recommend this course to?",
            key=f"{key}_comment",
        )
        st.caption(
            f'Reviews are shown as "{ANONYMOUS_NAME}", never with your name. '
            "Please keep it kind and about the course."
        )
        submitted = st.form_submit_button(
            "Update review" if existing else "Post review", type="primary", icon=":material/send:"
        )
    if not submitted:
        return None
    rating = None if star_index is None else star_index + 1
    return rating, comment

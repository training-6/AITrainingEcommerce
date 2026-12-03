"""Like / dislike buttons for a whole course (US-207).

Like every component, this only DRAWS the buttons and reports what was clicked.
The page decides what to do and calls app/services/course_votes.py.

Accessibility (doc 02 section 8): each thumb has a text label and its count,
never an icon alone, and the vote you already gave is shown with the filled style.
"""

from typing import Literal

import streamlit as st

from app.models.domain import CourseVotes
from app.services.course_votes import VOTE_DISLIKE, VOTE_LIKE

CourseVoteAction = Literal["like", "dislike"]


def course_vote_buttons(
    votes: CourseVotes,
    *,
    can_vote: bool,
    disabled_reason: str = "",
    key_prefix: str = "course_vote",
) -> CourseVoteAction | None:
    """Draw "Like · n" and "Dislike · n". Return what the user clicked this run, or None.

    can_vote:        signed in AND owns the course (the database checks this again).
    disabled_reason: shown under the buttons when can_vote is False, so the reason is
                     visible to everyone (a tooltip alone is easy to miss).
    """
    action: CourseVoteAction | None = None
    with st.container(horizontal=True, gap="small", vertical_alignment="center"):
        if st.button(
            f"Like · {votes['like_count']}",
            key=f"{key_prefix}_like",
            icon=":material/thumb_up:",
            # The filled (primary) style shows the vote I already gave.
            type="primary" if votes["my_vote"] == VOTE_LIKE else "secondary",
            disabled=not can_vote,
        ):
            action = "like"
        if st.button(
            f"Dislike · {votes['dislike_count']}",
            key=f"{key_prefix}_dislike",
            icon=":material/thumb_down:",
            type="primary" if votes["my_vote"] == VOTE_DISLIKE else "secondary",
            disabled=not can_vote,
        ):
            action = "dislike"
        if not can_vote and disabled_reason:
            st.caption(disabled_reason)
    return action

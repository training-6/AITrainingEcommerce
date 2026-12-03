# ruff: noqa: F811  (pytest fixtures "app" and "services" are imported, then used as arguments)
"""AppTest tests for the Like / Dislike buttons on the course detail page (US-207).

Checks who can vote: guests and non-owners see the counts but the buttons are off,
owners can vote, and clicking the same thumb again takes the vote back.
The database functions are faked with fake_client.rpc_results.
"""

import pytest

from tests.conftest import CUSTOMER_ID
from tests.unit.test_storefront_pages import (  # noqa: F401  (app and services are fixtures)
    DETAIL,
    all_text,
    app,
    open_page,
    services,
    sign_in_as,
)

COURSE_SLUG = "python-for-data-beginners"  # course id 101
VOTES = {"like_count": 12, "dislike_count": 2, "my_vote": 0}


@pytest.fixture
def with_votes(fake_client):
    fake_client.rpc_results["get_course_votes"] = VOTES
    return fake_client


def test_guest_sees_counts_but_cannot_vote(app, with_votes):
    open_page(app, DETAIL, course=COURSE_SLUG)

    like = app.button(key="course_vote_like")
    dislike = app.button(key="course_vote_dislike")
    assert like.label == "Like · 12"
    assert dislike.label == "Dislike · 2"
    assert like.disabled and dislike.disabled
    assert "Sign in and own this course to vote." in all_text(app)


def test_customer_who_does_not_own_the_course_cannot_vote(app, with_votes):
    sign_in_as(app, CUSTOMER_ID, "customer")
    open_page(app, DETAIL, course=COURSE_SLUG)

    assert app.button(key="course_vote_like").disabled
    assert "Only learners who own this course can vote." in all_text(app)


def test_owner_likes_and_clicking_again_removes_the_vote(app, services, with_votes):
    sign_in_as(app, CUSTOMER_ID, "customer")
    services["state"]["owned"] = {101}
    open_page(app, DETAIL, course=COURSE_SLUG)

    assert not app.button(key="course_vote_like").disabled
    app.button(key="course_vote_like").click().run()
    assert ("vote_on_course", {"p_course_id": 101, "p_vote": 1}) in with_votes.rpc_calls

    # Now the database says I liked it: the same click takes it back (vote 0).
    with_votes.rpc_results["get_course_votes"] = {**VOTES, "like_count": 13, "my_vote": 1}
    app.run()
    assert app.button(key="course_vote_like").label == "Like · 13"
    app.button(key="course_vote_like").click().run()
    assert ("vote_on_course", {"p_course_id": 101, "p_vote": 0}) in with_votes.rpc_calls


def test_owner_can_switch_from_like_to_dislike(app, services, with_votes):
    with_votes.rpc_results["get_course_votes"] = {**VOTES, "my_vote": 1}
    sign_in_as(app, CUSTOMER_ID, "customer")
    services["state"]["owned"] = {101}
    open_page(app, DETAIL, course=COURSE_SLUG)

    app.button(key="course_vote_dislike").click().run()
    assert ("vote_on_course", {"p_course_id": 101, "p_vote": -1}) in with_votes.rpc_calls


def test_vote_error_is_shown_to_the_learner(app, services, with_votes):
    with_votes.rpc_results["vote_on_course"] = Exception("NOT_A_BUYER: nope")
    sign_in_as(app, CUSTOMER_ID, "customer")
    services["state"]["owned"] = {101}
    open_page(app, DETAIL, course=COURSE_SLUG)

    app.button(key="course_vote_like").click().run()
    assert "Only learners who own this course can vote on it." in all_text(app)


def test_votes_failing_does_not_break_the_course_page(app, fake_client):
    fake_client.rpc_results["get_course_votes"] = Exception("network down")
    open_page(app, DETAIL, course=COURSE_SLUG)

    with pytest.raises(KeyError):
        app.button(key="course_vote_like")  # the buttons are simply left out
    assert "Python for Data Beginners" in all_text(app)  # the rest of the page still works
    assert app.button(key="detail_add")  # and you can still buy it

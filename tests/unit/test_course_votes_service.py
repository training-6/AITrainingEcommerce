"""Unit tests for app/services/course_votes.py (US-207).

The real rules (signed in, owns the course, one vote each) are checked by the DATABASE
function in migration 0036; supabase/tests/course_votes_test.sql proves those.
Here we check what the app does around them: data shapes, input checks, friendly errors.
"""

from app.models.domain import CurrentUser
from app.services import auth, course_votes
from tests.conftest import CUSTOMER_ID


def sign_in_customer(session_state: dict) -> None:
    session_state[auth.CURRENT_USER_KEY] = CurrentUser(
        id=CUSTOMER_ID, email="customer@example.test", display_name="Casey", role="customer"
    )


# ---------------------------------------------------------------- reading
def test_get_course_votes_turns_database_json_into_numbers(session_state, fake_client):
    fake_client.rpc_results["get_course_votes"] = {
        "like_count": 12,
        "dislike_count": 2,
        "my_vote": 1,
    }

    votes = course_votes.get_course_votes(101)

    assert votes == {"like_count": 12, "dislike_count": 2, "my_vote": 1}
    assert fake_client.rpc_calls == [("get_course_votes", {"p_course_id": 101})]


def test_get_course_votes_with_no_data_is_all_zero(session_state, fake_client):
    votes = course_votes.get_course_votes(101)  # the fake returns None
    assert votes == {"like_count": 0, "dislike_count": 0, "my_vote": 0}


# ---------------------------------------------------------------- writing
def test_guest_cannot_vote_and_nothing_is_sent(session_state, fake_client):
    result = course_votes.vote_on_course(101, course_votes.VOTE_LIKE)

    assert not result.ok
    assert result.message == "Sign in to vote on courses."
    assert fake_client.rpc_calls == []


def test_vote_values_other_than_1_minus_1_or_0_are_refused(session_state, fake_client):
    sign_in_customer(session_state)

    result = course_votes.vote_on_course(101, 5)

    assert not result.ok
    assert fake_client.rpc_calls == []


def test_like_dislike_and_remove_are_sent_to_the_database(session_state, fake_client):
    sign_in_customer(session_state)

    for value in (course_votes.VOTE_LIKE, course_votes.VOTE_DISLIKE, 0):
        assert course_votes.vote_on_course(101, value).ok

    assert fake_client.rpc_calls == [
        ("vote_on_course", {"p_course_id": 101, "p_vote": 1}),
        ("vote_on_course", {"p_course_id": 101, "p_vote": -1}),
        ("vote_on_course", {"p_course_id": 101, "p_vote": 0}),
    ]


def test_database_error_code_becomes_friendly_text(session_state, fake_client):
    sign_in_customer(session_state)
    fake_client.rpc_results["vote_on_course"] = Exception(
        "NOT_A_BUYER: only learners who own this course can vote on it"
    )

    result = course_votes.vote_on_course(101, course_votes.VOTE_LIKE)

    assert not result.ok
    assert result.message == "Only learners who own this course can vote on it."


def test_unknown_database_error_gives_the_generic_message(session_state, fake_client):
    sign_in_customer(session_state)
    fake_client.rpc_results["vote_on_course"] = Exception("connection reset")

    result = course_votes.vote_on_course(101, course_votes.VOTE_LIKE)

    assert result.message == course_votes.GENERIC_ERROR

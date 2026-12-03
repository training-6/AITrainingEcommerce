"""Unit tests for app/services/reviews.py and the helpers in app/components/reviews.py (US-206).

The real rules (only buyers, one review each, no self-votes, staff-only hiding) are checked
by the DATABASE functions in migration 0035; supabase/tests/reviews_test.sql proves those.
Here we check what the app does around them: validation, friendly errors, data shapes.
"""

from app.components import reviews as review_ui
from app.models.domain import CurrentUser
from app.services import auth, reviews
from tests.conftest import CUSTOMER_ID

REVIEW_ROW = {
    "review_id": 7,
    "rating": 4,
    "comment": "Clear and fun.",
    "is_hidden": False,
    "is_mine": False,
    "helpful_count": 3,
    "not_helpful_count": 1,
    "my_vote": None,  # the database sends NULL when I have not voted
    "created_at": "2026-11-01T10:00:00+00:00",
    "updated_at": "2026-11-01T10:00:00+00:00",
}


def sign_in_customer(session_state: dict) -> None:
    session_state[auth.CURRENT_USER_KEY] = CurrentUser(
        id=CUSTOMER_ID, email="customer@example.test", display_name="Casey", role="customer"
    )


# ---------------------------------------------------------------- pure rules
def test_validate_review_needs_1_to_5_stars():
    assert reviews.validate_review(5, "") == {}
    assert reviews.validate_review(1, "ok") == {}
    assert "rating" in reviews.validate_review(None, "")
    assert "rating" in reviews.validate_review(0, "")
    assert "rating" in reviews.validate_review(6, "")


def test_validate_review_limits_comment_length_after_trimming():
    assert reviews.validate_review(4, "a" * reviews.COMMENT_MAX) == {}
    assert reviews.validate_review(4, "  " + "a" * reviews.COMMENT_MAX + "  ") == {}
    assert "comment" in reviews.validate_review(4, "a" * (reviews.COMMENT_MAX + 1))


def test_clicking_the_same_thumb_again_takes_the_vote_back():
    assert reviews.next_vote(0, 1) == 1
    assert reviews.next_vote(1, 1) == 0
    assert reviews.next_vote(1, -1) == -1
    assert reviews.next_vote(-1, -1) == 0


# ---------------------------------------------------------------- reading
def test_rating_summary_turns_database_json_into_numbers(session_state, fake_client):
    fake_client.rpc_results["get_course_rating_summary"] = {
        "review_count": 3,
        "average_rating": 4.3,
        "star_counts": {"5": 2, "4": 0, "3": 1, "2": 0, "1": 0},
    }

    summary = reviews.get_rating_summary(101)

    assert summary["review_count"] == 3
    assert summary["average_rating"] == 4.3
    assert summary["star_counts"] == {5: 2, 4: 0, 3: 1, 2: 0, 1: 0}
    assert fake_client.rpc_calls == [("get_course_rating_summary", {"p_course_id": 101})]


def test_rating_summary_with_no_data_is_all_zero(session_state, fake_client):
    summary = reviews.get_rating_summary(101)  # the fake returns None
    assert summary["review_count"] == 0
    assert summary["average_rating"] == 0.0
    assert set(summary["star_counts"]) == {1, 2, 3, 4, 5}


def test_list_reviews_puts_my_review_first_and_has_no_author(session_state, fake_client):
    mine = {**REVIEW_ROW, "review_id": 9, "is_mine": True, "my_vote": None}
    fake_client.rpc_results["get_course_reviews"] = [REVIEW_ROW, mine]

    result = reviews.list_reviews(101)

    assert [review["review_id"] for review in result] == [9, 7]
    assert result[1]["my_vote"] == 0  # NULL -> 0
    # Anonymous by design: no user id, name or email ever reaches the page.
    for review in result:
        assert not {"user_id", "display_name", "email"} & set(review)
    assert reviews.find_my_review(result)["review_id"] == 9


# ---------------------------------------------------------------- writing
def test_save_review_calls_the_database_with_trimmed_comment(session_state, fake_client):
    sign_in_customer(session_state)

    result = reviews.save_review(101, 5, "  Loved it!  ")

    assert result.ok
    assert fake_client.rpc_calls == [
        ("save_my_review", {"p_course_id": 101, "p_rating": 5, "p_comment": "Loved it!"})
    ]


def test_save_review_with_no_stars_never_reaches_the_database(session_state, fake_client):
    sign_in_customer(session_state)

    result = reviews.save_review(101, None, "Great")

    assert not result.ok
    assert result.data["errors"]["rating"] == "Pick 1 to 5 stars."
    assert fake_client.rpc_calls == []


def test_save_review_guest_is_refused(session_state, fake_client):
    assert not reviews.save_review(101, 5, "").ok
    assert fake_client.rpc_calls == []


def test_save_review_non_buyer_gets_friendly_message(session_state, fake_client):
    sign_in_customer(session_state)
    fake_client.rpc_results["save_my_review"] = Exception(
        "{'code': 'P0001', 'message': 'NOT_A_BUYER: only learners who own this course'}"
    )

    result = reviews.save_review(102, 4, "")

    assert not result.ok
    assert result.message == "Only learners who own this course can review it."


def test_unknown_database_error_shows_generic_message(session_state, fake_client):
    sign_in_customer(session_state)
    fake_client.rpc_results["save_my_review"] = Exception("connection reset")
    assert reviews.save_review(101, 4, "").message == reviews.GENERIC_ERROR


def test_delete_my_review(session_state, fake_client):
    sign_in_customer(session_state)
    assert reviews.delete_my_review(101).ok
    assert fake_client.rpc_calls == [("delete_my_review", {"p_course_id": 101})]


def test_vote_sends_value_and_refuses_guests_and_bad_values(session_state, fake_client):
    assert reviews.vote(7, 1).message == "Sign in to vote on reviews."  # guest

    sign_in_customer(session_state)
    assert not reviews.vote(7, 5).ok  # not -1, 0 or 1
    assert reviews.vote(7, -1).ok
    assert fake_client.rpc_calls == [("vote_on_review", {"p_review_id": 7, "p_vote": -1})]


def test_vote_on_own_review_gets_friendly_message(session_state, fake_client):
    sign_in_customer(session_state)
    fake_client.rpc_results["vote_on_review"] = Exception("OWN_REVIEW: you cannot vote")
    assert reviews.vote(7, 1).message == "You can't vote on your own review."


def test_set_hidden_customer_is_refused_by_database(session_state, fake_client):
    sign_in_customer(session_state)
    fake_client.rpc_results["set_review_hidden"] = Exception("NOT_ALLOWED: only staff")

    result = reviews.set_hidden(7, True)

    assert not result.ok
    assert result.message == "Only staff can hide or show reviews."


def test_set_hidden_calls_the_database(session_state, fake_client):
    sign_in_customer(session_state)  # the database decides the role; the fake allows it
    assert reviews.set_hidden(7, True).message == "Review hidden."
    assert reviews.set_hidden(7, False).message == "Review is visible again."
    assert fake_client.rpc_calls[-1] == ("set_review_hidden", {"p_review_id": 7, "p_hidden": False})


# ---------------------------------------------------------------- component helpers (pure)
def test_star_row_rounds_to_whole_stars():
    assert review_ui.star_row(5) == "★★★★★"
    assert review_ui.star_row(3.6) == "★★★★☆"
    assert review_ui.star_row(0) == "☆☆☆☆☆"
    assert review_ui.star_row(9) == "★★★★★"  # never more than 5


def test_rating_words_and_counts():
    assert review_ui.rating_words(4.5) == "4.5 out of 5"
    assert review_ui.rating_words(4.0) == "4 out of 5"
    assert review_ui.review_count_label(1) == "1 review"
    assert review_ui.review_count_label(12) == "12 reviews"


def test_review_dates():
    assert review_ui.format_review_date("2026-11-01T10:00:00+00:00") == "Nov 1, 2026"
    assert review_ui.format_review_date("not a date") == "not a date"
    review = reviews._to_review(REVIEW_ROW)
    assert not review_ui.was_edited(review)
    review["updated_at"] = "2026-11-03T09:00:00+00:00"
    assert review_ui.was_edited(review)

# ruff: noqa: F811  (pytest fixtures "app" and "services" are imported, then used as arguments)
"""AppTest tests for the Reviews section of the course detail page (US-206).

Checks who sees what: guests read but can't write or vote, only owners get the form,
nobody votes on their own review, only staff get Hide / Show, and reviews never
show a name. The database functions are faked with fake_client.rpc_results.
"""

import pytest

from tests.conftest import CUSTOMER_ID, STAFF_ID
from tests.unit.test_storefront_pages import (  # noqa: F401  (app and services are fixtures)
    DETAIL,
    all_text,
    app,
    open_page,
    services,
    sign_in_as,
)

COURSE_SLUG = "python-for-data-beginners"  # course id 101

OTHER_REVIEW = {
    "review_id": 7,
    "rating": 4,
    "comment": "Clear examples, **great** pace.",
    "is_hidden": False,
    "is_mine": False,
    "helpful_count": 3,
    "not_helpful_count": 1,
    "my_vote": None,
    "created_at": "2026-11-01T10:00:00+00:00",
    "updated_at": "2026-11-01T10:00:00+00:00",
}
MY_REVIEW = {**OTHER_REVIEW, "review_id": 9, "rating": 5, "comment": "Mine.", "is_mine": True}
SUMMARY = {
    "review_count": 2,
    "average_rating": 4.5,
    "star_counts": {"5": 1, "4": 1, "3": 0, "2": 0, "1": 0},
}


@pytest.fixture
def with_reviews(fake_client):
    fake_client.rpc_results["get_course_rating_summary"] = SUMMARY
    fake_client.rpc_results["get_course_reviews"] = [OTHER_REVIEW]
    return fake_client


def test_guest_sees_summary_and_anonymous_reviews_but_cannot_write_or_vote(app, with_reviews):
    open_page(app, DETAIL, course=COURSE_SLUG)

    text = all_text(app)
    assert "4.5 out of 5" in text and "2 reviews" in text  # rating line + summary
    assert "5 stars: 1" in text  # one bar per star level, in words
    assert "Verified learner" in text  # anonymous: never a name
    assert "Casey" not in text
    assert "Clear examples" in text
    assert "Sign in and own this course to write a review." in text
    assert app.button(key="review_up_7").disabled  # guests can't vote
    assert app.button(key="review_down_7").disabled
    with pytest.raises(KeyError):
        app.button(key="review_hide_7")  # no moderation for guests


def test_course_with_no_reviews_shows_empty_message(app):
    open_page(app, DETAIL, course=COURSE_SLUG)
    text = all_text(app)
    assert "No reviews yet" in text


def test_customer_who_does_not_own_the_course_cannot_write(app, with_reviews):
    sign_in_as(app, CUSTOMER_ID, "customer")
    open_page(app, DETAIL, course=COURSE_SLUG)

    assert "Only learners who own this course can write a review." in all_text(app)
    assert not app.button(key="review_up_7").disabled  # but any signed-in user may vote


def test_owner_of_the_course_gets_the_review_form(app, services, with_reviews):
    sign_in_as(app, CUSTOMER_ID, "customer")
    services["state"]["owned"] = {101}
    open_page(app, DETAIL, course=COURSE_SLUG)

    assert "Write a review" in [expander.label for expander in app.expander]
    assert app.text_area(key="review_form_101_comment").value == ""


def test_posting_without_stars_shows_an_error_and_saves_nothing(app, services, with_reviews):
    sign_in_as(app, CUSTOMER_ID, "customer")
    services["state"]["owned"] = {101}
    open_page(app, DETAIL, course=COURSE_SLUG)

    app.text_area(key="review_form_101_comment").input("Nice course")
    app.button[[b.label for b in app.button].index("Post review")].click().run()

    assert "Pick 1 to 5 stars." in all_text(app)
    assert not any(name == "save_my_review" for name, _ in with_reviews.rpc_calls)


def test_my_review_is_first_editable_and_cannot_be_voted_on(app, services, with_reviews):
    with_reviews.rpc_results["get_course_reviews"] = [OTHER_REVIEW, MY_REVIEW]
    sign_in_as(app, CUSTOMER_ID, "customer")
    services["state"]["owned"] = {101}
    open_page(app, DETAIL, course=COURSE_SLUG)

    assert "Edit your review" in [expander.label for expander in app.expander]
    assert app.text_area(key="review_form_101_comment").value == "Mine."
    assert app.button(key="review_up_9").disabled  # own review
    assert "You" in [
        markdown.value.split("**")[1] for markdown in app.markdown if "**" in markdown.value
    ]


def test_thumbs_up_sends_a_vote_and_clicking_again_removes_it(app, with_reviews):
    sign_in_as(app, CUSTOMER_ID, "customer")
    open_page(app, DETAIL, course=COURSE_SLUG)

    app.button(key="review_up_7").click().run()
    assert ("vote_on_review", {"p_review_id": 7, "p_vote": 1}) in with_reviews.rpc_calls

    # Now the database says I voted "helpful": the same click takes it back (vote 0).
    with_reviews.rpc_results["get_course_reviews"] = [{**OTHER_REVIEW, "my_vote": 1}]
    app.run()
    app.button(key="review_up_7").click().run()
    assert ("vote_on_review", {"p_review_id": 7, "p_vote": 0}) in with_reviews.rpc_calls


def test_staff_can_hide_and_see_hidden_reviews(app, with_reviews):
    sign_in_as(app, STAFF_ID, "staff")
    open_page(app, DETAIL, course=COURSE_SLUG)

    app.button(key="review_hide_7").click().run()
    assert ("set_review_hidden", {"p_review_id": 7, "p_hidden": True}) in with_reviews.rpc_calls

    with_reviews.rpc_results["get_course_reviews"] = [{**OTHER_REVIEW, "is_hidden": True}]
    app.run()
    assert "Hidden by staff" in all_text(app)  # st.badge is drawn as Markdown
    assert app.button(key="review_show_7")  # can bring it back


def test_review_comment_is_shown_as_plain_text(app, with_reviews):
    open_page(app, DETAIL, course=COURSE_SLUG)
    # User text must not become Markdown: the ** are escaped, not turned into bold.
    assert any(r"\*\*great\*\*" in markdown.value for markdown in app.markdown)


def test_reviews_failing_does_not_break_the_course_page(app, fake_client):
    fake_client.rpc_results["get_course_rating_summary"] = Exception("network down")
    open_page(app, DETAIL, course=COURSE_SLUG)

    text = all_text(app)
    assert "Reviews can't be loaded right now" in text
    assert "Python for Data Beginners" in text  # the rest of the page still works
    assert app.button(key="detail_add")  # and you can still buy it

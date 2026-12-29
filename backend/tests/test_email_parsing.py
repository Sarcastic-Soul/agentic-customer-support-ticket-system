"""The fiddly part of email: real email.message.Message objects, no mailbox."""

from email import message_from_string
from email.policy import default as default_policy

from app.channels.email_parsing import (
    extract_plain_text,
    is_auto_reply,
    sender_email,
    strip_quoted_and_signature,
    thread_root_id,
)


def _mail(raw: str):
    return message_from_string(raw, policy=default_policy)


def test_only_what_the_customer_typed_is_kept():
    both = (
        "Content-Type: multipart/alternative; boundary=B\n\n"
        "--B\nContent-Type: text/plain\n\nplain body\n"
        "--B\nContent-Type: text/html\n\n<p>html body</p>\n--B--\n"
    )
    assert extract_plain_text(_mail(both)) == "plain body"
    only_html = "Content-Type: text/html\n\n<p>Hello <b>world</b></p>\n"
    assert extract_plain_text(_mail(only_html)) == "Hello world"

    for body, kept in [
        ("Fixed, thanks!\n\nOn Mon, Sep 7, 2026 at 10:00 AM John wrote:\n> old", "Fixed, thanks!"),
        ("Go ahead.\n\n-----Original Message-----\nFrom: a@b.com\nSubject: x", "Go ahead."),
        ("See you then.\n--\nJohn Doe\nSenior Engineer", "See you then."),
        ("Where is ORD-10432? It has been 9 days.", "Where is ORD-10432? It has been 9 days."),
    ]:
        assert strip_quoted_and_signature(body) == kept


def test_replies_join_the_first_message_of_the_thread():
    for headers in (
        "Message-ID: <c@x.com>\nIn-Reply-To: <b@x.com>\nReferences: <a@x.com> <b@x.com>",
        "Message-ID: <b@x.com>\nIn-Reply-To: <a@x.com>",
        "Message-ID: <a@x.com>",
    ):
        assert thread_root_id(_mail(f"{headers}\n\nbody")) == "a@x.com", headers


def test_machines_are_not_answered():
    for header in ("Auto-Submitted: auto-replied", "List-Id: <news.x.com>", "Precedence: bulk"):
        assert is_auto_reply(_mail(f"{header}\n\nbody")), header
    person = _mail("From: John Doe <john@example.com>\nSubject: Help\n\nWhere is my order?")
    assert not is_auto_reply(person)
    assert sender_email(person) == "john@example.com"

# 0011 - Customer sessions, one run at a time, save before send

Date: 2026-12-29

## Context

Three things were fine for a class project and wrong for a product:

- The browser told the server who the customer was (`customer_id` in the URL,
  `session_id` on the chat socket). Changing the number showed someone else's
  messages.
- Two quick messages started two agent runs on the same ticket.
- Replies were sent before the database commit. A crash in between could tell
  a customer "cancelled" and lose the cancellation.

## Decision

- **Signed cookie** (`core/customer_auth.py`). Login sets an HttpOnly,
  SameSite=Strict cookie. REST, chat socket and voice upload all read the
  customer from it. Staff and customer tokens carry a type, so neither works
  as the other.
- **One run per conversation** (`core/locks.py`). A Redis lock shared by the
  worker and "return to AI". Redis, not Postgres, so a waiting job does not
  hold a database connection. It expires in 60 seconds unless renewed.
- **Queue, commit, send** (`core/outbound.py`). Graph nodes only write a
  `pending` message. The caller commits, then sends. A sweep in the worker
  sends anything a crash left behind.

## Consequences

- Login still does not prove the person owns the email. That needs a one-time
  code, so login without one only works when `ENV=dev`. The `/dev` simulators
  are dev-only too, and the app will not start elsewhere with the default
  `SECRET_KEY`.
- Delivery is at-least-once: a crash right after sending can send a message
  twice. Never sending it would be worse.
- Messages waiting on the lock are not strictly first-come-first-served.
- One browser holds one customer at a time, since tabs share the cookie.

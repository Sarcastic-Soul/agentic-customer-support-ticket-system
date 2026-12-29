"""Who a customer is comes from the signed cookie and nothing else."""

import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.config import Settings
from app.core.auth import create_access_token
from app.core.customer_auth import (
    COOKIE_NAME,
    CustomerSession,
    create_customer_token,
    load_customer_session,
)
from app.core.identity import resolve_customer
from app.db.session import get_session
from app.ingress.pipeline import ingest_message
from app.main import create_app


@pytest_asyncio.fixture
async def client(session):
    app = create_app()
    app.dependency_overrides[get_session] = lambda: session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def _customer_with_message(session, text: str) -> str:
    email = f"{uuid.uuid4()}@example.com"
    await ingest_message(
        session, channel="web", external_thread_id=email, sender_external_id=email,
        text=text, external_message_id=str(uuid.uuid4()), raw_payload={},
    )
    await session.flush()
    return email


async def test_no_cookie_means_no_data(client):
    for path in ("/api/customer/tickets", "/api/customer/messages"):
        # the old query parameter must not work either
        response = await client.get(path, params={"customer_id": 1})
        assert response.status_code == 401
    upload = await client.post("/channels/voice/upload", files={"file": b"x"})
    assert upload.status_code == 401


async def test_each_customer_sees_only_their_own_messages(client, session):
    mine = await _customer_with_message(session, "my message")
    await _customer_with_message(session, "someone else's message")

    assert (await client.post("/api/customer/login", json={"email": mine})).status_code == 200
    messages = (await client.get("/api/customer/messages", params={"customer_id": 1})).json()
    assert [m["text"] for m in messages] == ["my message"]
    assert len((await client.get("/api/customer/tickets")).json()) == 1

    await client.post("/api/customer/logout")
    assert (await client.get("/api/customer/messages")).status_code == 401


async def test_login_cookie_is_not_readable_by_page_scripts(client):
    response = await client.post("/api/customer/login", json={"email": "Cookie@Example.com"})
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert response.json()["email"] == "cookie@example.com"


async def test_forged_and_mixed_up_tokens_are_refused(client, session):
    customer, _ = await resolve_customer(session, channel="web", external_id="mix@example.com")
    good = create_customer_token(CustomerSession(customer.id, "mix@example.com"))
    assert await load_customer_session(session, good) is not None

    head, body, signature = good.split(".")
    bad_signature = ("A" if signature[0] != "A" else "B") + signature[1:]
    assert await load_customer_session(session, f"{head}.{body}.{bad_signature}") is None
    # an id that no longer belongs to this email, e.g. after a reseed
    stale = create_customer_token(CustomerSession(customer.id + 1, "mix@example.com"))
    assert await load_customer_session(session, stale) is None

    # Staff and customer ids overlap, so neither token may work as the other
    assert await load_customer_session(session, create_access_token(1, "admin")) is None
    as_staff = await client.get(
        "/api/console/queue",
        headers={"Authorization": f"Bearer {create_customer_token(CustomerSession(1, 'a@b.c'))}"},
    )
    assert as_staff.status_code == 401
    client.cookies.set(COOKIE_NAME, create_access_token(1, "admin"))
    assert (await client.get("/api/customer/tickets")).status_code == 401


async def test_kb_debug_search_needs_a_staff_login(client):
    response = await client.post("/api/kb/search", json={"query": "returns"})
    assert response.status_code in (401, 403)


async def test_simulators_and_codeless_login_are_dev_only(monkeypatch):
    monkeypatch.setattr("app.config.settings.env", "prod")
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        simulated = await client.post("/dev/simulate/web", json={"session_id": "a", "text": "b"})
        assert simulated.status_code == 404
        login = await client.post("/api/customer/login", json={"email": "a@example.com"})
        assert login.status_code == 403


def test_the_default_secret_is_refused_outside_dev():
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(env="prod", secret_key="change-me")
    assert Settings(env="dev", secret_key="change-me").is_dev
    assert not Settings(env="prod", secret_key="something-private").is_dev


@pytest.mark.parametrize("cookie", [None, "not-a-token"])
def test_chat_socket_closes_without_a_session(cookie):
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    cookies = {COOKIE_NAME: cookie} if cookie else {}
    with (
        TestClient(create_app(), cookies=cookies) as client,
        client.websocket_connect("/channels/web/ws?session_id=meera@example.com") as ws,
        pytest.raises(WebSocketDisconnect) as closed,
    ):
        ws.receive_text()
    assert closed.value.code == 4401

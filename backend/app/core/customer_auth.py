"""Customer sessions for the web chat.

/api/customer/login puts a signed token in an HttpOnly cookie, and the REST
endpoints, the chat WebSocket and the voice upload all read the customer from
it. The browser never says who it is in a query string or form field, so
changing an id in a request gets you nowhere.

What this does not prove: that the person owns the email they typed. That
needs a one-time code by email, so login is only allowed when ENV=dev.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Cookie, Depends, HTTPException, Response, status
from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.auth import ALGORITHM
from app.db.session import get_session
from app.models import CustomerIdentity

COOKIE_NAME = "support_customer"
TOKEN_TYPE = "customer"
SESSION_LIFETIME = timedelta(days=7)


@dataclass(frozen=True)
class CustomerSession:
    customer_id: int
    email: str  # also the web chat's thread id


def create_customer_token(customer: CustomerSession) -> str:
    return jwt.encode(
        {
            "sub": str(customer.customer_id),
            "email": customer.email,
            "typ": TOKEN_TYPE,
            "exp": datetime.now(UTC) + SESSION_LIFETIME,
        },
        settings.secret_key,
        algorithm=ALGORITHM,
    )


def set_session_cookie(response: Response, customer: CustomerSession) -> None:
    response.set_cookie(
        COOKIE_NAME,
        create_customer_token(customer),
        max_age=int(SESSION_LIFETIME.total_seconds()),
        httponly=True,
        samesite="strict",  # also keeps other sites from opening the chat socket
        secure=not settings.is_dev,
    )


async def load_customer_session(session: AsyncSession, token: str | None) -> CustomerSession | None:
    if not token:
        return None
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[ALGORITHM])
        if payload["typ"] != TOKEN_TYPE:
            return None
        customer = CustomerSession(customer_id=int(payload["sub"]), email=payload["email"])
    except (JWTError, KeyError, ValueError):
        return None

    # `make seed` hands out the same ids again, so an old cookie must still
    # match the identity it was issued for, not just any row with that id.
    owner_id = (
        await session.execute(
            select(CustomerIdentity.customer_id).where(
                CustomerIdentity.channel == "web", CustomerIdentity.external_id == customer.email
            )
        )
    ).scalar_one_or_none()
    return customer if owner_id == customer.customer_id else None


async def get_current_customer(
    token: str | None = Cookie(default=None, alias=COOKIE_NAME),
    session: AsyncSession = Depends(get_session),
) -> CustomerSession:
    customer = await load_customer_session(session, token)
    if customer is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not signed in")
    return customer

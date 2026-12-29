from app.api.admin import KBDocumentCreate, KBDocumentUpdate, create_kb_document, update_kb_document
from app.models import HumanAgent


async def test_creating_and_editing_an_article(session):
    """updated_at expires on flush; reading it back once raised MissingGreenlet."""
    agent = HumanAgent(
        email="admin-kb@example.com", full_name="Test Admin", password_hash="x", role="admin",
    )
    session.add(agent)
    await session.flush()
    created = await create_kb_document(
        KBDocumentCreate(title="Test KB Doc", body="Original body."), agent=agent, session=session,
    )
    assert created.updated_at is not None

    updated = await update_kb_document(
        created.id, KBDocumentUpdate(body="Changed body."), agent=agent, session=session,
    )
    assert (updated.version, updated.body) == (2, "Changed body.")
    assert updated.updated_at is not None

"""Records one agent_steps row per node execution. This table is what the
"why did the AI do that" screen and half the eval metrics read from - every
node writes one, success or failure.
"""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.state import AgentState
from app.llm.pricing import estimate_cost_usd
from app.models import AgentRun, AgentStep


async def record_step(
    session: AsyncSession,
    *,
    run_id: int,
    node: str,
    agent: str | None = None,
    model: str | None = None,
    prompt: str | None = None,
    output: dict | None = None,
    tokens_in: int | None = None,
    tokens_out: int | None = None,
    latency_ms: int | None = None,
    error: str | None = None,
) -> AgentStep:
    result = await session.execute(
        select(func.count()).select_from(AgentStep).where(AgentStep.run_id == run_id)
    )
    ordinal = result.scalar_one()

    step = AgentStep(
        run_id=run_id,
        ordinal=ordinal,
        node=node,
        agent=agent,
        model=model,
        prompt=prompt,
        output=output,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        latency_ms=latency_ms,
        error=error,
    )
    session.add(step)
    await session.flush()
    return step


async def finish_run(session: AsyncSession, state: AgentState, *, outcome: str | None) -> None:
    """Fills in the agent_runs row: how it ended, what it cost, how long it took.
    Called when a reply is queued and when a ticket is handed to a person. A run
    that a person hands back is finished a second time, with the new totals.
    """
    run = await session.get(AgentRun, state["run_id"])
    if run is None:
        return
    steps = (
        await session.execute(select(AgentStep).where(AgentStep.run_id == run.id))
    ).scalars().all()
    run.outcome = outcome
    run.intent = state["intent"]
    run.confidence = state["intent_confidence"]
    run.finished_at = datetime.now(UTC)
    run.total_tokens_in = sum(s.tokens_in or 0 for s in steps)
    run.total_tokens_out = sum(s.tokens_out or 0 for s in steps)
    run.est_cost_usd = sum(
        (
            estimate_cost_usd(s.model.split(":", 1)[1], s.tokens_in or 0, s.tokens_out or 0)
            for s in steps
            if s.model
        ),
        Decimal(0),
    )
    run.latency_ms = sum(s.latency_ms or 0 for s in steps)


def session_lock(session: AsyncSession) -> asyncio.Lock:
    """One AsyncSession can't run two statements at once, and parallel
    specialists share the run's session. They hold this lock around every
    database call (their LLM calls, the slow part, still overlap). Kept on
    session.info so every node touching the same session finds the same lock.
    """
    return session.info.setdefault("agent_db_lock", asyncio.Lock())

"""arq worker entrypoint: `arq app.workers.settings.WorkerSettings`."""

from arq import cron

from app.agent.checkpoint import close_checkpointer, get_checkpointer
from app.core.outbound import deliver_stale_job
from app.core.tickets import close_quiet_tickets_job
from app.workers.email_poll import poll_inbox_job
from app.workers.queue import _redis_settings
from app.workers.tasks import handle_message


async def startup(ctx: dict) -> None:
    # Create the checkpoint tables before any job runs. Left to the first
    # job, .setup()'s CREATE INDEX CONCURRENTLY waits for every open
    # transaction - including that job's own agent_runs insert - and the
    # first message on a fresh database hangs forever.
    await get_checkpointer()


async def shutdown(ctx: dict) -> None:
    await close_checkpointer()


class WorkerSettings:
    functions = [handle_message]
    on_startup = startup
    on_shutdown = shutdown
    # Every 30s (:00 and :30) - fresh enough for email. poll_inbox_job itself
    # no-ops immediately if EMAIL_ENABLED is false, so running this cron
    # unconditionally costs nothing when email isn't configured.
    # deliver_stale_job sends replies a crash left saved but unsent.
    # close_quiet_tickets_job ends tickets the customer has stopped writing on.
    cron_jobs = [
        cron(poll_inbox_job, second={0, 30}),
        cron(deliver_stale_job, second=15),
        cron(close_quiet_tickets_job, minute=set(range(0, 60, 10)), second=45),
    ]
    redis_settings = _redis_settings()
    max_jobs = 10
    # arq's default (300s) isn't enough headroom on a degraded free-tier day:
    # one real ticket, live-tested during Stage 12, took over 300s across
    # classify + a multi-round tool loop + verify, each role paying Gemini's
    # 429-then-Groq-fallback dance - arq killed and retried it mid-flight.
    # MAX_TOOL_CALLS/MAX_AI_TURNS already bound the graph's own loop; this is
    # just enough operational slack that provider slowness doesn't look like
    # a hang and trigger a redundant retry (and a second AgentRun) on top of
    # a run that would have finished on its own.
    job_timeout = 900

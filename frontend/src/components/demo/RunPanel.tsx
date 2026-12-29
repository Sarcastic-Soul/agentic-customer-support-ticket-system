import {
  ArrowRightIcon,
  CheckIcon,
  HandPalmIcon,
  HourglassMediumIcon,
  MinusIcon,
  UserIcon,
  type Icon,
} from "@phosphor-icons/react";
import { Link } from "@tanstack/react-router";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useState } from "react";
import type { AgentProgress } from "../../hooks/useWebChat";
import { cx } from "../../lib/cx";
import type { DemoTrace } from "../../lib/demo-api";
import { agentLabel, errorMessage, ms, usd } from "../../lib/format";
import {
  endingOf,
  idleStages,
  liveStages,
  runStages,
  runTime,
  type CallLine,
  type Ending,
  type Stage,
  type Tone,
} from "../../lib/run-story";
import { RunTrace } from "../RunTrace";
import { Button, PanelHeading } from "../ui";

const SPRING = { type: "spring", bounce: 0, duration: 0.3 } as const;

// Real models answer well inside this. Past it, something isn't running.
const STUCK_MS = 60_000;

export type LiveRun = { startedAt: number; frames: AgentProgress[] };

type Props = {
  live: LiveRun | null;
  trace: DemoTrace | undefined;
  error: unknown;
  onRetry: () => void;
  onNewConversation: () => void;
};

/** What the AI is doing (or did) for the customer in the chat beside it. */
export function RunPanel({ live, trace, error, onRetry, onNewConversation }: Props) {
  const runs = trace?.runs ?? [];
  const latest = runs[runs.length - 1];
  const stages = live ? liveStages(live.frames) : latest ? runStages(latest) : idleStages();
  const ending = !live && trace ? endingOf(trace) : null;

  return (
    <section aria-label="Behind the scenes" className="flex h-full min-w-0 flex-col overflow-y-auto bg-surface">
      <header className="flex min-h-[61px] items-center justify-between gap-3 border-b border-rule px-5 py-2">
        <div className="min-w-0">
          <h2 className="text-base leading-tight font-semibold">Behind the scenes</h2>
          <p className="text-xs text-ink-3">
            {live ? "Working on it now" : latest ? `Ticket ${trace?.ticket_reference}` : "What happens to each message"}
          </p>
        </div>
        {live ? <Timer startedAt={live.startedAt} /> : latest && <Totals run={latest} />}
      </header>

      {error != null && (
        <div role="alert" className="flex items-center justify-between gap-3 border-b border-rule px-5 py-3 text-sm text-ink-2">
          <span>Could not load the steps. {errorMessage(error)}</span>
          <Button size="sm" onClick={onRetry}>
            Try again
          </Button>
        </div>
      )}

      <AnimatePresence initial={false} mode="wait">
        {ending && (
          <motion.div
            key={ending.title}
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={SPRING}
            className="shrink-0 overflow-hidden"
          >
            <EndingBanner ending={ending} onNewConversation={onNewConversation} />
          </motion.div>
        )}
      </AnimatePresence>

      <ol className="px-5 py-5" aria-label="Steps" aria-busy={live !== null}>
        {stages.map((stage) => (
          <StageRow key={stage.key} stage={stage} />
        ))}
      </ol>

      {runs.length > 0 && (
        <div className="mt-auto border-t border-rule-strong pt-4">
          <div className="px-5 pb-1">
            <PanelHeading aside="Newest first">Full record</PanelHeading>
          </div>
          {[...runs].reverse().map((run) => (
            <RunTrace key={run.id} run={run} defaultOpen={false} />
          ))}
        </div>
      )}
    </section>
  );
}

function Totals({ run }: { run: DemoTrace["runs"][number] }) {
  const time = runTime(run);
  // A run that was handed over is saved without its cost
  const cost = run.finished_at ? Number(run.est_cost_usd) : null;
  return (
    <dl className="flex shrink-0 gap-5 text-right">
      {time != null && <Total label="Time" value={ms(time)} />}
      {cost != null && <Total label="Cost" value={cost ? usd(cost) : "$0"} />}
    </dl>
  );
}

function Total({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-xs text-ink-3">{label}</dt>
      <dd className="font-mono text-sm text-ink tabular">{value}</dd>
    </div>
  );
}

function Timer({ startedAt }: { startedAt: number }) {
  const [now, setNow] = useState(startedAt);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 100);
    return () => clearInterval(timer);
  }, []);
  const elapsed = Math.max(0, now - startedAt);
  if (elapsed > STUCK_MS) {
    return <p className="max-w-52 text-right text-xs text-ochre">No answer yet. Check that the worker is running.</p>;
  }
  return (
    <span className="font-mono text-sm text-ink tabular" aria-label="Time so far">
      {(elapsed / 1000).toFixed(1)}s
    </span>
  );
}

const ENDING_STYLE: Record<Ending["tone"], { box: string; icon: Icon; iconTone: string }> = {
  ok: { box: "bg-moss-soft", icon: CheckIcon, iconTone: "text-moss" },
  waiting: { box: "bg-ochre-soft", icon: HourglassMediumIcon, iconTone: "text-ochre" },
  person: { box: "bg-accent-soft", icon: UserIcon, iconTone: "text-accent-strong" },
};

function EndingBanner({ ending, onNewConversation }: { ending: Ending; onNewConversation: () => void }) {
  const style = ENDING_STYLE[ending.tone];
  return (
    <div role="status" className={cx("flex items-start gap-3 px-5 py-3.5", style.box)}>
      <style.icon size={20} aria-hidden className={cx("mt-0.5 shrink-0", style.iconTone)} />
      <div className="min-w-0">
        <p className="font-display text-base leading-snug font-semibold text-ink">{ending.title}</p>
        {ending.text && <p className="mt-0.5 text-sm text-ink-2">{ending.text}</p>}
        {ending.tone === "person" && (
          <p className="mt-0.5 text-sm text-ink-2">The AI stays quiet until they answer or hand it back.</p>
        )}
        {ending.link && (
          <p className="mt-2 flex flex-wrap items-center gap-x-5 gap-y-1 text-sm">
            <Link
              to={ending.link.to}
              target="_blank"
              className="inline-flex min-h-8 items-center gap-1.5 font-medium text-ink underline decoration-ink-4 underline-offset-4 hover:decoration-ink"
            >
              {ending.link.label}
              <ArrowRightIcon size={14} aria-hidden />
            </Link>
            {ending.tone === "person" && (
              <button
                type="button"
                onClick={onNewConversation}
                className="min-h-8 text-ink-2 underline decoration-ink-4 underline-offset-4 hover:text-ink hover:decoration-ink"
              >
                Start a new conversation
              </button>
            )}
          </p>
        )}
      </div>
    </div>
  );
}

function StageRow({ stage }: { stage: Stage }) {
  const { state } = stage;
  const dim = state === "idle" || state === "skipped";
  return (
    <li className="group/stage relative pb-4 pl-7 last:pb-0" data-stage={stage.key} data-state={state}>
      <span
        aria-hidden
        className="absolute top-4 bottom-0 left-[7.5px] w-px bg-rule-strong group-last/stage:hidden"
      />
      <StageMark state={state} />
      <div className="flex items-baseline justify-between gap-3">
        <h3 className={cx("text-[15px] leading-tight font-medium", dim ? "text-ink-3" : "text-ink")}>
          {stage.title}
          <span className="sr-only">{STATE_WORD[state]}</span>
        </h3>
        {stage.latency != null && (
          <span className="shrink-0 font-mono text-xs text-ink-3 tabular">{ms(stage.latency)}</span>
        )}
      </div>
      {stage.text && (
        <p className={cx("mt-0.5 text-[13px] leading-snug", dim || state === "active" ? "text-ink-3" : "text-ink-2")}>
          {stage.text}
        </p>
      )}
      {stage.lanes.length > 0 && (
        <div className="mt-2 space-y-2.5">
          {stage.lanes.map((lane) => (
            <div key={lane.agent} role="group" aria-label={`${agentLabel(lane.agent)} specialist`}>
              <p className="flex items-center gap-1.5 text-xs font-semibold text-ink">
                {agentLabel(lane.agent)}
                {lane.active && <span aria-hidden className="pulse-dot size-1.5 rounded-[1px] bg-ink" />}
              </p>
              <CallList calls={lane.calls} />
            </div>
          ))}
        </div>
      )}
      {stage.calls.length > 0 && <CallList calls={stage.calls} />}
    </li>
  );
}

const STATE_WORD: Record<Stage["state"], string> = {
  idle: "",
  active: " (now)",
  done: " (done)",
  skipped: " (skipped)",
  waiting: " (waiting)",
  stopped: " (stopped here)",
};

function StageMark({ state }: { state: Stage["state"] }) {
  return (
    <span aria-hidden className="absolute top-px left-0 flex size-4 items-center justify-center bg-surface">
      {state === "done" ? (
        <CheckIcon size={15} weight="bold" className="text-moss" />
      ) : state === "waiting" ? (
        <HourglassMediumIcon size={15} weight="bold" className="text-ochre" />
      ) : state === "stopped" ? (
        <HandPalmIcon size={15} weight="bold" className="text-accent-strong" />
      ) : state === "active" ? (
        <span className="pulse-dot size-2.5 rounded-[2px] bg-ink" />
      ) : (
        <span className={cx("size-2 rounded-[1px]", state === "skipped" ? "bg-rule-strong" : "border border-ink-4")} />
      )}
    </span>
  );
}

const TONE: Record<Tone, { icon: Icon; text: string }> = {
  ok: { icon: CheckIcon, text: "text-moss" },
  none: { icon: MinusIcon, text: "text-ink-3" },
  blocked: { icon: HandPalmIcon, text: "text-accent-strong" },
  waiting: { icon: HourglassMediumIcon, text: "text-ochre" },
};

function CallList({ calls }: { calls: CallLine[] }) {
  return (
    <ul className="mt-1.5 divide-y divide-rule border-y border-rule">
      {calls.map((call, i) => {
        const tone = TONE[call.tone];
        return (
          <li key={i} className="py-1.5 text-[13px] leading-snug">
            <div className="flex items-baseline justify-between gap-3">
              <span className="min-w-0 text-ink">
                {call.label}
                {call.subject && <span className="ml-1.5 font-mono text-xs text-ink-3">{call.subject}</span>}
              </span>
              {call.result && (
                <span className={cx("inline-flex shrink-0 items-baseline gap-1 font-medium", tone.text)}>
                  <tone.icon size={13} weight="bold" aria-hidden className="self-center" />
                  {call.result}
                </span>
              )}
            </div>
            {call.reason && <p className="mt-0.5 text-xs text-ink-3">{call.reason}</p>}
          </li>
        );
      })}
    </ul>
  );
}

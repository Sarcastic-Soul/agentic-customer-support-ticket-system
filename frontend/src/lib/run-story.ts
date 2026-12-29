import type { AgentProgress } from "../hooks/useWebChat";
import type { AgentRunOut, AgentStepOut, ConflictOut, ToolCallOut } from "./admin-api";
import type { DemoTrace } from "./demo-api";
import { agentLabel, humanize } from "./format";

/** Turns a run into eight plain-English stages for the /demo page. The same
 * eight are shown before, during and after a run: first as an explanation,
 * then ticking along with the live progress frames, then with what the saved
 * trace says really happened. Pure functions, no React. */

type StageKey = "read" | "pick" | "search" | "records" | "settle" | "change" | "write" | "check";

export type Tone = "ok" | "none" | "blocked" | "waiting";

export type CallLine = { label: string; subject: string | null; tone: Tone; result: string; reason: string | null };

export type Lane = { agent: string; calls: CallLine[]; active?: boolean };

export type Stage = {
  key: StageKey;
  title: string;
  text: string;
  state: "idle" | "active" | "done" | "skipped" | "waiting" | "stopped";
  latency: number | null;
  lanes: Lane[];
  calls: CallLine[];
};

const STAGES: { key: StageKey; title: string; explain: string }[] = [
  { key: "read", title: "Read the message", explain: "Works out what the customer needs" },
  { key: "pick", title: "Pick the specialists", explain: "Orders, logistics or payments, up to two at once" },
  { key: "search", title: "Search the help articles", explain: "Finds the store policy that applies" },
  { key: "records", title: "Check the records", explain: "Looks up this customer's orders, parcels and payments" },
  { key: "settle", title: "Settle disagreements", explain: "Fixed rules decide when two specialists don't agree" },
  { key: "change", title: "Make changes", explain: "Refunds and returns only go through if the rules allow it" },
  { key: "write", title: "Write the reply", explain: "Uses only what was found above" },
  { key: "check", title: "Check the facts", explain: "Nothing is sent until every claim is backed up" },
];

const blank = (s: (typeof STAGES)[number]): Stage => ({
  key: s.key, title: s.title, text: s.explain, state: "idle", latency: null, lanes: [], calls: [],
});

export const idleStages = (): Stage[] => STAGES.map(blank);

/* ---------- while the run is going ---------- */

const FRAME_STAGE: Record<string, StageKey> = {
  classify: "read",
  retrieve: "search",
  specialist: "records",
  answer: "write",
  verify: "check",
};

/** Only some nodes send progress, so a stage that was passed without a word
 * keeps its explanation; the saved trace fills it in a moment later. */
export function liveStages(frames: AgentProgress[]): Stage[] {
  const seen = frames.map((f) => FRAME_STAGE[f.stage]).filter(Boolean);
  const current = seen.length ? seen[seen.length - 1] : "read";
  const at = STAGES.findIndex((s) => s.key === current);

  return STAGES.map((s, i) => {
    const stage = blank(s);
    if (i === at) stage.state = "active";
    else if (i < at && (seen.includes(s.key) || s.key === "pick" || s.key === "read")) stage.state = "done";
    if (s.key === "records") stage.lanes = liveLanes(frames, stage.state === "active");
    return stage;
  });
}

function liveLanes(frames: AgentProgress[], active: boolean): Lane[] {
  const lanes: Lane[] = [];
  for (const f of frames) {
    if (f.stage !== "specialist" || !f.agent) continue;
    let lane = lanes.find((l) => l.agent === f.agent);
    if (!lane) lanes.push((lane = { agent: f.agent, calls: [], active }));
    if (lane.calls[lane.calls.length - 1]?.label === f.label) continue;
    lane.calls.push({ label: f.label, subject: null, tone: "none", result: "", reason: null });
  }
  return lanes;
}

/* ---------- once the trace is saved ---------- */

export function runStages(run: AgentRunOut): Stage[] {
  const steps = (node: string) => run.steps.filter((s) => s.node === node);
  const filled: Record<StageKey, Partial<Stage>> = {
    read: read(run, steps("classify")),
    pick: pick(steps("supervisor")),
    search: search(steps("retrieve")),
    records: records(steps("specialist")),
    settle: settle(run, steps("reconcile")),
    change: change(steps("commit")),
    write: write(steps("answer")),
    check: check(steps("verify")),
  };
  return STAGES.map((s) => ({ ...blank(s), ...filled[s.key] }));
}

const skipped = (text = "Not needed"): Partial<Stage> => ({ state: "skipped", text });

const total = (steps: AgentStepOut[]) => steps.reduce((n, s) => n + (s.latency_ms ?? 0), 0) || null;

function read(run: AgentRunOut, steps: AgentStepOut[]): Partial<Stage> {
  const out = steps[0]?.output;
  if (!out) return skipped();
  const intent = run.intent ?? str(out.intent);
  const sure = run.confidence ?? (typeof out.confidence === "number" ? out.confidence : null);
  if (!intent || intent === "unknown") {
    return { state: "done", text: "Not clear what this is about", latency: total(steps) };
  }
  const second = str(out.secondary_intent);
  const text =
    humanize(intent) +
    (second ? ` and ${humanize(second).toLowerCase()}` : "") +
    (sure != null ? `, ${Math.round(sure * 100)}% sure` : "");
  return { state: "done", text, latency: total(steps) };
}

function pick(steps: AgentStepOut[]): Partial<Stage> {
  const out = steps[0]?.output;
  if (!out) return skipped();
  const names = Array.isArray(out.specialists) ? out.specialists.map((n) => agentLabel(String(n))) : [];
  if (names.length) return { state: "done", text: names.join(" and "), latency: total(steps) };
  return skipped(out.tool_group === "knowledge" ? "None, the help articles cover this" : "None needed");
}

function search(steps: AgentStepOut[]): Partial<Stage> {
  const out = steps[0]?.output;
  if (!out || out.skipped) return skipped();
  const count = Number(out.count ?? 0);
  const text = count ? `Found ${count} useful ${count === 1 ? "passage" : "passages"}` : "Nothing useful found";
  return { state: "done", text, latency: total(steps) };
}

function records(steps: AgentStepOut[]): Partial<Stage> {
  if (!steps.length) return skipped();
  const lanes: Lane[] = [];
  for (const step of steps) {
    const agent = step.agent ?? "orders";
    let lane = lanes.find((l) => l.agent === agent);
    if (!lane) lanes.push((lane = { agent, calls: [] }));
    lane.calls.push(...step.tool_calls.map(describeCall));
  }
  const calls = lanes.reduce((n, l) => n + l.calls.length, 0);
  const text = calls ? `${calls} ${calls === 1 ? "check" : "checks"} on this customer's account` : "No lookup needed";
  // Specialists run side by side, so the slowest one is the time it took
  const latency = Math.max(0, ...steps.map((s) => s.latency_ms ?? 0)) || null;
  return { state: calls ? "done" : "skipped", text, lanes: lanes.filter((l) => l.calls.length), latency };
}

function settle(run: AgentRunOut, steps: AgentStepOut[]): Partial<Stage> {
  const conflicts = run.conflicts ?? [];
  if (!conflicts.length) {
    return skipped(steps.length && (run.specialists?.length ?? 0) > 1 ? "They agreed" : "Nothing to settle");
  }
  const stopped = conflicts.some((c) => c.resolution === "escalated");
  return {
    state: stopped ? "stopped" : "done",
    text: conflicts.map(describeConflict).join(" "),
    latency: total(steps),
  };
}

function change(steps: AgentStepOut[]): Partial<Stage> {
  const calls = steps.flatMap((s) => s.tool_calls.map(describeCall));
  if (!calls.length) return skipped("Nothing was changed");
  const latency = total(steps);
  if (calls.some((c) => c.tone === "ok")) return { state: "done", text: "", calls, latency };
  const waiting = calls.some((c) => c.tone === "waiting");
  return {
    state: waiting ? "waiting" : "stopped",
    text: waiting ? "Nothing has changed yet" : "Nothing was changed",
    calls,
    latency,
  };
}

function write(steps: AgentStepOut[]): Partial<Stage> {
  const last = steps[steps.length - 1]?.output;
  if (!last) return skipped("No reply was written");
  if (last.skipped) return { state: "stopped", text: "Not enough to answer from" };
  const text = last.clarify
    ? "Asked a question first"
    : steps.length > 1
      ? "Rewritten after the fact check"
      : "Written from what was found";
  return { state: "done", text, latency: total(steps) };
}

function check(steps: AgentStepOut[]): Partial<Stage> {
  const last = steps[steps.length - 1]?.output;
  if (!last) return skipped("Nothing to check");
  if (last.skipped) return skipped("No facts in it to check");
  if (!last.passed) return { state: "stopped", text: "Failed, so the reply was not sent", latency: total(steps) };
  const text = steps.length > 1 ? "Passed after a rewrite" : "Passed, every claim is backed up";
  return { state: "done", text, latency: total(steps) };
}

/* ---------- tool calls ---------- */

const CALL_LABEL: Record<string, string> = {
  list_recent_orders: "Listed recent orders",
  get_order: "Looked up the order",
  track_shipment: "Tracked the parcel",
  open_carrier_investigation: "Ask the carrier to find it",
  check_cancellation_eligibility: "Checked if it can be cancelled",
  request_cancellation: "Cancel the order",
  check_return_eligibility: "Checked if it can go back",
  initiate_return: "Start a return",
  get_change_options: "Checked what can be changed",
  modify_order_items: "Change the items",
  exchange_order_items: "Exchange the item",
  change_order_address: "Change the delivery address",
  change_default_address: "Change the saved address",
  get_transaction: "Looked up the payment",
  list_transactions_for_order: "Listed the payments",
  get_refund_status: "Checked the refund",
  explain_payment_failure: "Checked why a payment failed",
  request_refund: "Refund",
  generate_invoice: "Got the invoice",
};

const ERROR_TEXT: Record<string, string> = {
  order_not_found: "Not on this account",
  transaction_not_found: "Not on this account",
  item_not_found_on_order: "Item not on this order",
  no_refund_on_this_transaction: "No refund yet",
  transaction_did_not_fail: "Payment went through",
  not_yet_shipped: "Not shipped yet",
  invalid_arguments: "Details were wrong, tried again",
  tool_execution_failed: "Didn't work",
};

function describeCall(call: ToolCallOut): CallLine {
  const result = call.result ?? {};
  const line = (tone: Tone, text: string, reason: unknown = null): CallLine => ({
    label: callLabel(call),
    subject: str(call.arguments.order_number) ?? str(result.order_number),
    tone,
    result: text,
    reason: str(reason) ? plain(String(reason)) : null,
  });

  if (!call.authorized) return line("blocked", "Blocked", call.deny_reason ?? result.reason);
  const error = str(result.error);
  if (error) return line("none", ERROR_TEXT[error] ?? humanize(error));
  if (result.pending_approval) return line("waiting", "Needs approval", result.reason);
  if (result.proposed) return line("ok", "Suggested");
  if (result.eligible === false) return line("blocked", "Not allowed", result.reason);
  if (result.eligible === true) return line("ok", "Allowed");
  const status = str(result.status);
  return line("ok", status ? humanize(status) : "Done");
}

function callLabel(call: ToolCallOut): string {
  const label = CALL_LABEL[call.tool_name] ?? humanize(call.tool_name);
  const amount = call.tool_name === "request_refund" ? Number(call.arguments.amount) : NaN;
  return Number.isFinite(amount) ? `${label} ${rupees(amount)}` : label;
}

/* ---------- disagreements ---------- */

const RULE_TEXT: Record<string, string> = {
  carrier_is_truth_for_parcel: "The carrier's tracking wins.",
  same_action_once: "It is only done once.",
  combined_refund_over_ceiling: "A person has to approve them.",
  cancel_over_return: "Cancelling wins, because it hasn't shipped yet.",
  cancel_covers_refund: "Cancelling already refunds it in full.",
  cancel_over_item_change: "Cancelling wins over changing it.",
  cancel_over_address_change: "Cancelling wins over changing it.",
  cancel_over_exchange: "Cancelling wins over exchanging it.",
  investigation_before_refund: "The carrier looks for the parcel first.",
  investigation_before_return: "The carrier looks for the parcel first.",
  investigation_before_exchange: "The carrier looks for the parcel first.",
  return_covers_refund: "The return already refunds it.",
  no_rule: "No rule covers this, so a person decides.",
};

function describeConflict(c: ConflictOut): string {
  return `${plain(c.detail)} ${RULE_TEXT[c.rule] ?? "A fixed rule picked one."}`;
}

/* ---------- how it ended ---------- */

export type Ending = {
  tone: "ok" | "person" | "waiting";
  title: string;
  text: string | null;
  link: { to: "/console" | "/console/approvals"; label: string } | null;
};

/** True while a person has the ticket: the AI does not answer new messages. */
export function withPerson(trace: DemoTrace | undefined): boolean {
  return trace?.ticket_status === "escalated" || trace?.ticket_status === "human_working";
}

export function endingOf(trace: DemoTrace): Ending | null {
  const run = trace.runs[trace.runs.length - 1];
  if (withPerson(trace)) {
    return {
      tone: "person",
      title: trace.ticket_status === "human_working" ? "A person is working on it" : "Handed to a person",
      text: trace.handoff?.reason_detail ?? null,
      link: { to: "/console", label: "See it in the console" },
    };
  }
  const refund = trace.refunds[trace.refunds.length - 1];
  if (refund?.status === "requested") {
    return {
      tone: "waiting",
      title: `${rupees(Number(refund.amount))} refund is waiting for approval`,
      text: "The AI can ask for this refund but isn't allowed to approve it.",
      link: { to: "/console/approvals", label: "Approve or reject it" },
    };
  }
  if (!run) return null;
  if (run.outcome === "clarified") return { tone: "ok", title: "Asked the customer a question", text: null, link: null };
  if (run.outcome === "answered") return { tone: "ok", title: "Answered by the AI", text: null, link: null };
  return run.outcome ? { tone: "waiting", title: humanize(run.outcome), text: null, link: null } : null;
}

/** A run that crashed is saved without totals, so fall back to its steps. */
export function runTime(run: AgentRunOut): number | null {
  if (run.latency_ms != null) return run.latency_ms;
  return runStages(run).reduce((n, s) => n + (s.latency ?? 0), 0) || null;
}

/* ---------- words ---------- */

const str = (value: unknown): string | null => (typeof value === "string" && value ? value : null);

const rupees = (n: number) => `₹${n.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;

/** Backend reasons are written for the log: "order status is 'in_transit' -
 * already shipped". Drop the quotes, codes and tool names. */
function plain(text: string): string {
  const words = text
    .replace(/\b[a-z]+(?:_[a-z]+)+\b/g, (code) =>
      CALL_LABEL[code] ? `"${CALL_LABEL[code].toLowerCase()}"` : code.replaceAll("_", " "),
    )
    .replace(/'([^']+)'/g, "$1")
    .replace(/ - /g, ", ")
    .replace(
      /(?:refund amount|a refund of) ([\d.]+) exceeds the auto-approval ceiling of ([\d.]+)/,
      (_, amount, limit) => `${rupees(Number(amount))} is over the AI's ${rupees(Number(limit))} limit`,
    )
    .replace(/\b(\d+) day\(s\)/g, (_, n) => `${n} ${n === "1" ? "day" : "days"}`)
    .replace(/\b(\d+)\.0+\b/g, "$1");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

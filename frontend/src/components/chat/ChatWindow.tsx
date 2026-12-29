import {
  HeadsetIcon,
  MicrophoneIcon,
  PaperPlaneRightIcon,
  StopIcon,
  TrayIcon,
  UserIcon,
  UserSwitchIcon,
  WarningCircleIcon,
  XIcon,
} from "@phosphor-icons/react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useEffect, useRef, useState } from "react";
import { useVoiceRecorder } from "../../hooks/useVoiceRecorder";
import { type AgentProgress, type ChatActivity, type ChatMessage, useWebChat } from "../../hooks/useWebChat";
import { cx } from "../../lib/cx";
import { fetchCurrentMessages, SignedOutError, type CustomerSession } from "../../lib/customer";
import { Markdown } from "./Markdown";
import { TicketList } from "./TicketList";

const STATUS_LABEL: Record<string, string> = {
  connecting: "Connecting",
  open: "Online",
  closed: "Reconnecting",
};

const SPRING = { type: "spring", bounce: 0, duration: 0.3 } as const;

// With no sign of the AI for this long, the message is waiting for a person.
// Shorter after a refresh: the wait began before the page was opened.
const NO_ANSWER_MS = 45_000;
const NO_ANSWER_RESTORED_MS = 20_000;

/** A ready-made message: `label` on the short button, `text` is what is sent. */
export type Starter = { label: string; text: string; shows: string };

type ChatWindowProps = {
  customer: CustomerSession;
  onSignedOut: () => void;
  /** Fill the parent and leave out the ticket list and account buttons. */
  embedded?: boolean;
  starters?: Starter[];
  onActivity?: (activity: ChatActivity) => void;
};

async function loadHistory(): Promise<ChatMessage[]> {
  const messages = await fetchCurrentMessages();
  return messages.map((m) => ({ id: String(m.id), role: m.role, text: m.text }));
}

/** Loads the customer's open conversation over REST first, then hands it
 * to the live WebSocket view so a refresh doesn't start a blank chat. */
export function ChatWindow(props: ChatWindowProps) {
  const { onSignedOut, embedded } = props;
  const [history, setHistory] = useState<ChatMessage[] | null>(null);

  useEffect(() => {
    let cancelled = false;
    loadHistory()
      .then((messages) => {
        if (!cancelled) setHistory(messages);
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        if (error instanceof SignedOutError) onSignedOut();
        else setHistory([]);
      });
    return () => {
      cancelled = true;
    };
    // Loaded once per customer - ChatPage remounts this on a new login.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (history === null) {
    return (
      <div
        className={cx("flex items-center justify-center bg-paper text-sm text-ink-3", embedded ? "h-full" : "h-dvh")}
        aria-busy="true"
      >
        Loading your conversation…
      </div>
    );
  }

  return <ConnectedChat {...props} history={history} />;
}

function ConnectedChat({
  customer,
  onSignedOut,
  embedded = false,
  starters = [],
  onActivity,
  history,
}: ChatWindowProps & { history: ChatMessage[] }) {
  const { messages, status, progress, sendMessage, sendVoiceNote } = useWebChat({
    history,
    loadHistory,
    onSignedOut,
    onActivity,
  });
  const [draft, setDraft] = useState("");
  const [showTickets, setShowTickets] = useState(false);
  const recorder = useVoiceRecorder(sendVoiceNote);
  const endRef = useRef<HTMLDivElement>(null);
  const historyCount = useRef(history.length);

  // Keep the newest message in view. Instant on first paint (restored
  // history), smooth after that.
  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end", behavior: messages.length > historyCount.current ? "smooth" : "auto" });
  }, [messages.length]);

  const waitingForReply = messages.length > 0 && messages[messages.length - 1].role === "customer";
  const online = status === "open";
  const working = (waitingForReply || progress !== null) && online;
  const unsent = starters.filter((s) => !messages.some((m) => m.role === "customer" && m.text === s.text));

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!draft.trim()) return;
    sendMessage(draft);
    setDraft("");
  }

  return (
    <div
      className={cx(
        "flex w-full min-w-0 bg-paper",
        embedded ? "h-full" : "mx-auto h-dvh max-w-6xl xl:border-x xl:border-rule",
      )}
    >
      <aside
        className={cx(
          "hidden w-72 shrink-0 flex-col border-r border-rule bg-surface lg:w-80",
          !embedded && "md:flex",
        )}
      >
        <div className="border-b border-rule px-4 py-4">
          <h2 className="font-display text-base font-semibold">Your tickets</h2>
          <p className="mt-0.5 truncate text-xs text-ink-3">{customer.email}</p>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto">
          <TicketList />
        </div>
        <button
          type="button"
          onClick={onSignedOut}
          className="flex items-center gap-2 border-t border-rule px-4 py-3 text-sm text-ink-3 transition-colors hover:bg-paper hover:text-ink"
        >
          <UserSwitchIcon size={16} aria-hidden />
          Not you? Switch account
        </button>
      </aside>

      <div className="flex h-full min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-between gap-3 border-b border-rule bg-surface px-4 py-3">
          <div className="min-w-0">
            <h1 className="font-display text-base leading-tight font-semibold">Support</h1>
            <p className="flex items-center gap-1.5 text-xs text-ink-3" aria-live="polite">
              <span
                aria-hidden
                className={cx("size-1.5 rounded-full", online ? "bg-moss" : "pulse-dot bg-ochre")}
              />
              {STATUS_LABEL[status]}
            </p>
          </div>
          <div className={cx("flex shrink-0 items-center gap-1 md:hidden", embedded && "hidden")}>
            <button
              type="button"
              onClick={() => setShowTickets((v) => !v)}
              aria-expanded={showTickets}
              className="inline-flex h-9 items-center gap-1.5 rounded-md px-2.5 text-sm text-ink-2 hover:bg-sunk"
            >
              {showTickets ? <XIcon size={16} aria-hidden /> : <TrayIcon size={16} aria-hidden />}
              My tickets
            </button>
            <button
              type="button"
              onClick={onSignedOut}
              aria-label="Not you? Switch account"
              className="inline-flex size-9 items-center justify-center rounded-md text-ink-3 hover:bg-sunk hover:text-ink"
            >
              <UserSwitchIcon size={18} aria-hidden />
            </button>
          </div>
        </header>

        <AnimatePresence initial={false}>
          {showTickets && (
            <motion.div
              initial={{ height: 0, opacity: 0 }}
              animate={{ height: "auto", opacity: 1 }}
              exit={{ height: 0, opacity: 0 }}
              transition={SPRING}
              className="overflow-hidden border-b border-rule bg-surface md:hidden"
            >
              <div className="max-h-64 overflow-y-auto">
                <TicketList />
              </div>
            </motion.div>
          )}
        </AnimatePresence>

        <main className="min-h-0 flex-1 overflow-y-auto px-4 py-5 sm:px-6" aria-live="polite" aria-label="Conversation">
          {messages.length === 0 ? (
            <div className="mx-auto mt-6 max-w-md">
              <p className="font-display text-xl leading-snug font-medium text-ink">What can we help with?</p>
              {starters.length > 0 ? (
                <StarterList starters={starters} disabled={!online} onPick={sendMessage} />
              ) : (
                <p className="mt-2 text-sm text-ink-3">
                  Ask about an order, a delivery, a return or a refund. Include the order number if you have it, for
                  example ORD-1042. If the assistant can't sort it out, a person from our team takes over.
                </p>
              )}
            </div>
          ) : (
            <ol className="mx-auto max-w-2xl space-y-3">
              <AnimatePresence initial={false}>
                {messages.map((m) => (
                  <motion.li
                    key={m.id}
                    layout="position"
                    initial={{ opacity: 0, y: 8 }}
                    animate={{ opacity: 1, y: 0 }}
                    transition={SPRING}
                    className={cx("flex items-end gap-2", m.role === "customer" ? "justify-end" : "justify-start")}
                  >
                    {m.role !== "customer" && <Avatar role={m.role} />}
                    <Bubble message={m} />
                    {m.role === "customer" && <Avatar role={m.role} />}
                  </motion.li>
                ))}
                {working && (
                  <WorkingIndicator
                    key="typing"
                    progress={progress}
                    count={messages.length}
                    restored={messages.length === history.length}
                  />
                )}
              </AnimatePresence>
            </ol>
          )}
          <div ref={endRef} />
        </main>

        {recorder.error && (
          <p role="alert" className="flex items-center gap-2 border-t border-rule bg-accent-soft px-4 py-2 text-sm text-accent-strong">
            <WarningCircleIcon size={16} aria-hidden className="shrink-0" />
            {recorder.error === "microphone access denied or unavailable"
              ? "Microphone blocked or not found. Allow microphone access in your browser, or type instead."
              : "Could not send the voice note. Try again or type your message."}
          </p>
        )}

        <form
          onSubmit={handleSubmit}
          className="border-t border-rule bg-surface px-3 pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] sm:px-4"
        >
          {messages.length > 0 && unsent.length > 0 && (
            <ul className="mx-auto mb-2.5 flex max-w-2xl flex-wrap gap-2" aria-label="Try another message">
              {unsent.map((s) => (
                <li key={s.label}>
                  <button
                    type="button"
                    title={s.text}
                    disabled={!online || working}
                    onClick={() => sendMessage(s.text)}
                    className="min-h-11 rounded-md border border-rule-strong bg-paper px-3 text-[13px] text-ink-2 transition-colors duration-150 hover:border-ink-3 hover:text-ink disabled:opacity-50 sm:min-h-8"
                  >
                    {s.label}
                  </button>
                </li>
              ))}
            </ul>
          )}
          <div className="mx-auto flex max-w-2xl items-end gap-2">
            <label htmlFor="chat-input" className="sr-only">
              Message
            </label>
            <input
              id="chat-input"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              placeholder={recorder.status === "recording" ? "Recording… tap stop when done" : "Type a message"}
              disabled={recorder.status === "recording"}
              autoComplete="off"
              className="h-11 min-w-0 flex-1 rounded-md border border-rule-strong bg-paper px-3.5 text-[15px] text-ink placeholder:text-ink-4 hover:border-ink-4 focus:border-ink focus:outline-none disabled:bg-sunk"
            />
            <button
              type="button"
              disabled={!online || recorder.status === "processing"}
              onClick={recorder.status === "recording" ? recorder.stop : recorder.start}
              aria-label={recorder.status === "recording" ? "Stop recording and send" : "Record a voice note"}
              className={cx(
                "inline-flex size-11 shrink-0 items-center justify-center rounded-md transition-colors duration-150 disabled:opacity-40",
                recorder.status === "recording"
                  ? "bg-accent text-on-accent hover:bg-accent-strong"
                  : "border border-rule-strong bg-paper text-ink-2 hover:border-ink-4 hover:text-ink",
              )}
            >
              {recorder.status === "recording" ? (
                <StopIcon size={18} aria-hidden />
              ) : recorder.status === "processing" ? (
                <span className="pulse-dot size-2 rounded-full bg-ink-3" aria-hidden />
              ) : (
                <MicrophoneIcon size={18} aria-hidden />
              )}
            </button>
            <button
              type="submit"
              disabled={!online || !draft.trim()}
              aria-label="Send"
              className="inline-flex h-11 shrink-0 items-center justify-center gap-2 rounded-md bg-ink px-3.5 text-sm font-medium text-paper transition-colors duration-150 hover:bg-ink-2 active:translate-y-px disabled:opacity-40 sm:px-4"
            >
              <PaperPlaneRightIcon size={18} aria-hidden />
              <span className="hidden sm:inline">Send</span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

/** Ready-made first messages, each with a line on what it leads to. */
function StarterList({
  starters,
  disabled,
  onPick,
}: {
  starters: Starter[];
  disabled: boolean;
  onPick: (text: string) => void;
}) {
  return (
    <ul className="mt-4 divide-y divide-rule border-y border-rule" aria-label="Messages to try">
      {starters.map((s) => (
        <li key={s.label}>
          <button
            type="button"
            disabled={disabled}
            onClick={() => onPick(s.text)}
            className="group flex w-full items-center gap-3 py-3 text-left disabled:opacity-60"
          >
            <span className="min-w-0 flex-1">
              <span className="block text-[15px] leading-snug text-ink group-enabled:group-hover:underline group-enabled:group-hover:decoration-rule-strong group-enabled:group-hover:underline-offset-4">
                {/* keep an order number on one line */}
                {s.text.split(/(ORD-\d+)/).map((part, i) =>
                  i % 2 ? (
                    <span key={i} className="whitespace-nowrap">
                      {part}
                    </span>
                  ) : (
                    part
                  ),
                )}
              </span>
              <span className="mt-1 block text-[13px] leading-snug text-ink-3">{s.shows}</span>
            </span>
            <PaperPlaneRightIcon
              size={18}
              aria-hidden
              className="shrink-0 text-ink-3 transition-colors duration-150 group-hover:text-accent"
            />
          </button>
        </li>
      ))}
    </ul>
  );
}

/** Typing dots plus what the agent is doing right now ("Checking your
 * order"). Only the customer-safe label is shown, never which specialist is
 * working. The reply itself arrives whole, after the verify check. If nothing
 * comes back for a while (a person has the ticket), the dots give way to a
 * plain line instead of running forever. */
function WorkingIndicator({
  progress,
  count,
  restored,
}: {
  progress: AgentProgress | null;
  /** Messages so far: a new one starts the wait again. */
  count: number;
  restored: boolean;
}) {
  const reduce = useReducedMotion();
  const [quietAt, setQuietAt] = useState<number | null>(null);
  useEffect(() => {
    const timer = setTimeout(() => setQuietAt(count), restored ? NO_ANSWER_RESTORED_MS : NO_ANSWER_MS);
    return () => clearTimeout(timer);
  }, [progress, count, restored]);

  if (!progress && quietAt === count) {
    return (
      <motion.li
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        exit={{ opacity: 0 }}
        className="pl-9 text-[13px] text-ink-3"
        role="status"
      >
        Your message is with our team. Their reply will show up here.
      </motion.li>
    );
  }

  const label = progress?.label ?? "Looking into it";
  return (
    <motion.li
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      transition={reduce ? { duration: 0 } : { delay: progress ? 0 : 0.4, duration: 0.2 }}
      className="flex items-center gap-2 pl-9 text-xs text-ink-3"
      role="status"
      data-testid="agent-progress"
    >
      <span className="flex gap-1" aria-hidden>
        <span className="pulse-dot size-1.5 rounded-full bg-ink-4" />
        <span className="pulse-dot size-1.5 rounded-full bg-ink-4 [animation-delay:200ms]" />
        <span className="pulse-dot size-1.5 rounded-full bg-ink-4 [animation-delay:400ms]" />
      </span>
      <span className="relative inline-grid">
        <AnimatePresence mode="wait" initial={false}>
          <motion.span
            key={label}
            initial={{ opacity: 0, y: reduce ? 0 : 3 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: reduce ? 0 : -3 }}
            transition={reduce ? { duration: 0 } : { duration: 0.16, ease: "easeOut" }}
          >
            {label}
          </motion.span>
        </AnimatePresence>
      </span>
    </motion.li>
  );
}

/** Sits at the bottom corner of each bubble: the customer on the right,
 * support (AI or a person) on the left. A human agent gets the ochre ring
 * that matches their "Support team" label. */
function Avatar({ role }: { role: ChatMessage["role"] }) {
  const customer = role === "customer";
  const Icon = customer ? UserIcon : HeadsetIcon;
  return (
    <span
      aria-hidden
      className={cx(
        "mb-px inline-flex size-7 shrink-0 items-center justify-center rounded-full border",
        customer && "border-rule-strong bg-sunk text-ink-2",
        role === "human_agent" && "border-ochre/60 bg-ochre-soft text-ochre",
        role !== "customer" && role !== "human_agent" && "border-rule bg-surface text-ink-2",
      )}
    >
      <Icon size={15} weight="regular" />
    </span>
  );
}

function Bubble({ message }: { message: ChatMessage }) {
  if (message.role === "customer") {
    return (
      <div className="max-w-[80%] rounded-lg rounded-br-[3px] bg-ink px-3.5 py-2.5 text-[15px] leading-relaxed whitespace-pre-wrap break-words text-paper sm:max-w-[75%]">
        {message.text}
      </div>
    );
  }
  const human = message.role === "human_agent";
  return (
    <div className="min-w-0 max-w-[82%] sm:max-w-[75%]">
      {human && <p className="mb-1 text-xs font-medium text-ochre">Support team</p>}
      <div
        className={cx(
          "rounded-lg rounded-bl-[3px] border bg-surface px-3.5 py-2.5 text-[15px] leading-relaxed break-words text-ink",
          human ? "border-ochre/50" : "border-rule",
        )}
      >
        <Markdown text={message.text} />
      </div>
    </div>
  );
}

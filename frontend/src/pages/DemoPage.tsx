import { ArrowSquareOutIcon, ChatTeardropTextIcon, UsersIcon } from "@phosphor-icons/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { Wordmark } from "../components/AppShell";
import { ChatWindow } from "../components/chat/ChatWindow";
import { CustomerPicker } from "../components/demo/CustomerPicker";
import { RunPanel, type LiveRun } from "../components/demo/RunPanel";
import { Tabs } from "../components/Tabs";
import type { ChatActivity } from "../hooks/useWebChat";
import { cx } from "../lib/cx";
import { getStoredCustomer, logout, SignedOutError } from "../lib/customer";
import { demoApi, type DemoCustomer, type DemoTrace } from "../lib/demo-api";
import { withPerson } from "../lib/run-story";

const TRACE_KEY = ["demo", "trace"];

/** The product on one screen: write in as a sample customer on the left, see
 * what the AI does about it on the right. Local only, like the simulators. */
export function DemoPage() {
  const [email, setEmail] = useState(() => getStoredCustomer()?.email ?? null);
  const queryClient = useQueryClient();
  const customers = useQuery({ queryKey: ["demo", "customers"], queryFn: demoApi.customers, retry: 1 });
  // Someone signed in on /chat with another email still gets the picker
  const customer = customers.data?.find((c) => c.email === email);

  function leave() {
    void logout();
    setEmail(null);
    queryClient.removeQueries({ queryKey: TRACE_KEY });
  }

  if (customer) return <DemoChat key={customer.email} customer={customer} onLeave={leave} />;

  return (
    <div className="flex h-dvh flex-col bg-paper text-ink">
      <DemoHeader />
      <CustomerPicker
        customers={customers.data}
        error={customers.error}
        onRetry={() => customers.refetch()}
        onPicked={setEmail}
      />
    </div>
  );
}

function DemoHeader({ children }: { children?: React.ReactNode }) {
  return (
    <header className="flex h-12 shrink-0 items-center gap-3 border-b border-rule bg-surface px-3 sm:px-5">
      <Wordmark compact={children != null} />
      <div className="flex min-w-0 flex-1 items-center justify-end gap-1">
        {children}
        <Link
          to="/console"
          target="_blank"
          className="inline-flex h-11 shrink-0 items-center gap-2 rounded-md px-2.5 text-sm text-ink-2 transition-colors duration-150 hover:bg-sunk hover:text-ink sm:h-9"
        >
          <ArrowSquareOutIcon size={17} aria-hidden />
          <span className={cx(children != null && "sr-only lg:not-sr-only")}>Team console</span>
        </Link>
      </div>
    </header>
  );
}

function HeaderButton({ icon: Icon, label, ...rest }: { icon: typeof UsersIcon; label: string } & React.ComponentProps<"button">) {
  return (
    <button
      type="button"
      {...rest}
      className="inline-flex h-11 shrink-0 items-center gap-2 rounded-md px-2.5 text-sm text-ink-2 transition-colors duration-150 hover:bg-sunk hover:text-ink disabled:opacity-50 sm:h-9"
    >
      <Icon size={17} aria-hidden />
      <span className="sr-only lg:not-sr-only">{label}</span>
    </button>
  );
}

type View = "chat" | "run";

const newestRun = (trace: DemoTrace | undefined) => trace?.runs[trace.runs.length - 1]?.id ?? 0;

function DemoChat({ customer, onLeave }: { customer: DemoCustomer; onLeave: () => void }) {
  const queryClient = useQueryClient();
  // `afterRun` is the newest saved run when this one began
  const [live, setLive] = useState<(LiveRun & { afterRun: number }) | null>(null);
  const [view, setView] = useState<View>("chat");
  const [unseen, setUnseen] = useState(false);
  const [chatKey, setChatKey] = useState(0);
  const [restart, setRestart] = useState<"idle" | "busy" | "failed">("idle");

  const trace = useQuery({
    queryKey: TRACE_KEY,
    queryFn: async () => {
      try {
        return await demoApi.trace();
      } catch (error) {
        if (error instanceof SignedOutError) onLeave();
        throw error;
      }
    },
    retry: 1,
    // Catches a reply that was missed, and a person acting in the console
    refetchInterval: ({ state: { data } }) => {
      const waiting = data?.refunds.some((r) => r.status === "requested");
      return (live && newestRun(data) <= live.afterRun) || withPerson(data) || waiting ? 4000 : false;
    },
  });

  const lastRun = newestRun(trace.data);
  // The live view stays up until the saved run is here, so nothing flickers
  const running = live && lastRun <= live.afterRun ? live : null;
  const handedOver = withPerson(trace.data);

  function handleActivity(activity: ChatActivity) {
    if (activity.kind === "sent") {
      // A person has the ticket, so no run will start
      if (!handedOver) setLive({ startedAt: Date.now(), frames: [], afterRun: lastRun });
    } else if (activity.kind === "progress") {
      // No run going means a person just handed the ticket back to the AI
      setLive((prev) => {
        const run = prev && lastRun <= prev.afterRun ? prev : { startedAt: Date.now(), afterRun: lastRun, frames: [] };
        return { ...run, frames: [...run.frames, activity.progress] };
      });
    } else {
      void queryClient.invalidateQueries({ queryKey: TRACE_KEY });
      if (view === "chat") setUnseen(true);
    }
  }

  async function startOver() {
    setRestart("busy");
    try {
      await demoApi.newConversation();
    } catch (error) {
      if (error instanceof SignedOutError) onLeave();
      setRestart("failed");
      return;
    }
    setRestart("idle");
    setLive(null);
    setUnseen(false);
    setView("chat");
    setChatKey((k) => k + 1); // reloads the chat, now empty
    await queryClient.resetQueries({ queryKey: TRACE_KEY });
  }

  function show(next: View) {
    setView(next);
    if (next === "run") setUnseen(false);
  }

  return (
    <div className="flex h-dvh flex-col bg-paper text-ink">
      <DemoHeader>
        <p className="mr-auto min-w-0 truncate pl-1 text-sm text-ink-3 sm:pl-3">
          <span className="hidden sm:inline">Writing in as </span>
          <span className="font-medium text-ink">{customer.name}</span>
        </p>
        <HeaderButton icon={UsersIcon} label="Change customer" onClick={onLeave} />
        <HeaderButton
          icon={ChatTeardropTextIcon}
          label="New conversation"
          onClick={startOver}
          disabled={restart === "busy" || running !== null}
        />
      </DemoHeader>

      {restart === "failed" && (
        <p role="alert" className="border-b border-rule bg-accent-soft px-5 py-2 text-sm text-accent-strong">
          Could not start a new conversation. Try again.
        </p>
      )}

      <Tabs<View>
        label="What to show"
        className="shrink-0 border-b border-rule bg-surface px-2 lg:hidden"
        value={view}
        onChange={show}
        items={[
          { value: "chat", label: "Chat" },
          {
            value: "run",
            label: (
              <>
                Behind the scenes
                {running ? (
                  <span aria-hidden className="pulse-dot size-1.5 rounded-[1px] bg-ink" />
                ) : (
                  unseen && (
                    <span className="size-1.5 rounded-[1px] bg-accent">
                      <span className="sr-only">, updated</span>
                    </span>
                  )
                )}
              </>
            ),
          },
        ]}
      />

      {/* On a phone both stay laid out and one is hidden, so the chat keeps
          its connection and its scroll position. */}
      <div className="relative min-h-0 flex-1 lg:grid lg:grid-cols-[minmax(0,1fr)_minmax(0,30rem)] xl:grid-cols-[minmax(0,1fr)_minmax(0,36rem)]">
        <div className={cx("absolute inset-0 lg:visible lg:static lg:min-h-0", view !== "chat" && "invisible")}>
          <ChatWindow
            key={chatKey}
            embedded
            customer={customer}
            onSignedOut={onLeave}
            starters={handedOver ? [] : customer.messages}
            onActivity={handleActivity}
          />
        </div>
        <div
          className={cx(
            "absolute inset-0 border-rule lg:visible lg:static lg:min-h-0 lg:border-l",
            view !== "run" && "invisible",
          )}
        >
          <RunPanel
            live={running}
            trace={trace.data}
            error={trace.data ? null : trace.error}
            onRetry={() => trace.refetch()}
            onNewConversation={startOver}
          />
        </div>
      </div>
    </div>
  );
}

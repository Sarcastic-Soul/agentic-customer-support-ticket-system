import { ArrowRightIcon, WarningCircleIcon } from "@phosphor-icons/react";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { loginByEmail, storeCustomer } from "../../lib/customer";
import type { DemoCustomer } from "../../lib/demo-api";
import { EmptyState, ErrorState, Skeleton } from "../ui";

type Props = {
  customers: DemoCustomer[] | undefined;
  error: unknown;
  onRetry: () => void;
  onPicked: (email: string) => void;
};

export function CustomerPicker({ customers, error, onRetry, onPicked }: Props) {
  const [busy, setBusy] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  async function pick(customer: DemoCustomer) {
    if (busy) return;
    setBusy(customer.email);
    setFailed(false);
    try {
      // The normal customer sign-in: the server sets the signed cookie
      const session = await loginByEmail(customer.email);
      storeCustomer(session);
      onPicked(session.email);
    } catch {
      setFailed(true);
      setBusy(null);
    }
  }

  return (
    <main className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto grid w-full max-w-6xl gap-x-16 gap-y-8 px-5 py-8 sm:px-8 lg:grid-cols-[minmax(0,20rem)_minmax(0,1fr)] lg:py-16">
        <div>
          <h1 className="text-[28px] leading-tight font-semibold text-ink lg:text-[34px]">Pick a customer to write in as</h1>
          <p className="mt-4 text-[15px] text-ink-2">
            Each one has real orders and payments in the database. The AI looks them up, decides what it is allowed to
            do and replies.
          </p>
          <p className="mt-3 text-[15px] text-ink-2">You see every step as it happens.</p>
        </div>

        <div>
          {customers ? (
            customers.length === 0 ? (
              <EmptyState title="No sample customers yet" className="border-y border-rule-strong px-0">
                Load the sample data with <code className="font-mono text-ink-2">make seed</code>, then refresh this page.
              </EmptyState>
            ) : (
              <ul className="divide-y divide-rule-strong border-y border-rule-strong">
                {customers.map((c) => (
                  <li key={c.email}>
                    <button
                      type="button"
                      onClick={() => pick(c)}
                      disabled={busy !== null}
                      className="group flex w-full items-center gap-4 py-5 text-left disabled:cursor-default"
                    >
                      <span className="min-w-0 flex-1">
                        <span className="block font-display text-lg leading-tight font-semibold text-ink">{c.name}</span>
                        <span className="mt-1.5 block text-[15px] leading-snug text-ink-2">{c.situation}</span>
                        <span className="mt-2 flex flex-wrap gap-x-5 gap-y-1 text-[13px] text-ink-3">
                          {c.messages.map((m) => (
                            <span key={m.label}>{m.label}</span>
                          ))}
                        </span>
                      </span>
                      {busy === c.email ? (
                        <span className="shrink-0 text-sm text-ink-3">Signing in…</span>
                      ) : (
                        <ArrowRightIcon
                          size={20}
                          aria-hidden
                          className="shrink-0 text-ink-3 transition-[color,translate] duration-200 ease-out group-enabled:group-hover:translate-x-1 group-enabled:group-hover:text-accent"
                        />
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            )
          ) : error ? (
            <ErrorState error={error} onRetry={onRetry} className="border-y border-rule-strong px-0" />
          ) : (
            <div className="divide-y divide-rule-strong border-y border-rule-strong" aria-busy="true" aria-label="Loading">
              {Array.from({ length: 4 }, (_, i) => (
                <div key={i} className="space-y-3 py-5">
                  <Skeleton className="h-5 w-36" />
                  <Skeleton className="h-4 w-3/4" />
                  <Skeleton className="h-3.5 w-1/2" />
                </div>
              ))}
            </div>
          )}

          {failed && (
            <p role="alert" className="mt-4 flex items-start gap-2 text-sm text-accent-strong">
              <WarningCircleIcon size={18} aria-hidden className="mt-px shrink-0" />
              Could not sign in as that customer. Check that the API is running and try again.
            </p>
          )}

          <p className="mt-6 text-sm text-ink-3">
            Want to use your own email?{" "}
            <Link to="/chat" className="text-ink underline decoration-rule-strong underline-offset-4 hover:decoration-ink">
              Open the normal chat
            </Link>
          </p>
        </div>
      </div>
    </main>
  );
}

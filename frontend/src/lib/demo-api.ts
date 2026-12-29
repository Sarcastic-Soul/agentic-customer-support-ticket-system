import type { AgentRunOut } from "./admin-api";
import { SignedOutError } from "./customer";

/** Calls behind /demo. They use the customer's cookie, not the console
 * login, so they don't go through lib/api.ts (which sends a 401 to /login).
 * The server only has these routes when it runs with ENV=dev. */

export type DemoMessage = { label: string; text: string; shows: string };

export type DemoCustomer = {
  name: string;
  email: string;
  situation: string;
  messages: DemoMessage[];
};

export type DemoTrace = {
  ticket_reference: string | null;
  ticket_status: string | null;
  handoff: { reason_code: string; reason_detail: string | null; status: string } | null;
  refunds: { amount: string; order_number: string | null; status: string }[];
  /** Oldest first. A run appears once it is saved, just before its reply is sent. */
  runs: AgentRunOut[];
};

async function call(path: string, init?: RequestInit): Promise<Response> {
  const res = await fetch(`/api/demo/${path}`, init);
  if (res.status === 401) throw new SignedOutError();
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return res;
}

export const demoApi = {
  customers: async () => (await call("customers")).json() as Promise<DemoCustomer[]>,
  trace: async () => (await call("trace")).json() as Promise<DemoTrace>,
  newConversation: async () => {
    await call("new-conversation", { method: "POST" });
  },
};

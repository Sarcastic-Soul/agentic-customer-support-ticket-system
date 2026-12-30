import type { Page, Route } from "@playwright/test";

/** Shared fixtures and helpers. Shapes follow src/lib/*-api.ts. */

export const AGENT = { id: 1, email: "asha@example.com", full_name: "Asha Rao", role: "agent" };

const NOW = new Date().toISOString();

export const TICKET = {
  id: 7,
  reference: "TCK-0007",
  channel: "web",
  intent: "refund_request",
  status: "ai_handling",
  priority: "P3",
  sentiment: "neutral",
  created_at: NOW,
  updated_at: NOW,
  resolved_at: null,
  assigned_agent: null,
};

export const TICKET_DETAIL = {
  ...TICKET,
  ai_turns: 1,
  resolution: null,
  resolution_summary: null,
  first_response_at: NOW,
  messages: [
    { id: 1, role: "customer", body: "Where is ORD-1001, and refund the double charge.", direction: "inbound", delivery_status: null, created_at: NOW },
    { id: 2, role: "assistant", body: "Your parcel is on its way.", direction: "outbound", delivery_status: "sent", created_at: NOW },
  ],
  events: [{ event_type: "status_change", actor_type: "ai", from_status: "new", to_status: "ai_handling", created_at: NOW }],
};

function step(ordinal: number, node: string, agent: string | null = null, tools: string[] = []) {
  return {
    ordinal,
    node,
    agent,
    model: "stub",
    output: {},
    tokens_in: 100,
    tokens_out: 20,
    latency_ms: 300,
    error: null,
    tool_calls: tools.map((tool_name) => ({
      tool_name,
      arguments: { order_number: "ORD-1001" },
      result: { ok: true },
      authorized: true,
      deny_reason: null,
      latency_ms: 40,
    })),
  };
}

export const RUNS = [
  {
    id: 11,
    trigger: "inbound_message",
    outcome: "answered",
    intent: "refund_request",
    confidence: 0.91,
    total_tokens_in: 900,
    total_tokens_out: 200,
    est_cost_usd: "0.0004",
    latency_ms: 2400,
    started_at: NOW,
    finished_at: NOW,
    specialists: ["payments", "logistics"],
    conflicts: [
      {
        kind: "fact",
        agents: ["orders", "logistics"],
        subject: "ORD-1001",
        detail: "Order record says delivered, carrier says in transit.",
        resolution: "rule",
        rule: "carrier_is_truth_for_parcel",
        kept: "in_transit",
        dropped: [],
      },
    ],
    steps: [
      step(1, "classify"),
      step(2, "supervisor"),
      step(3, "specialist", "payments", ["get_transactions"]),
      step(4, "specialist", "logistics", ["track_shipment"]),
      step(5, "reconcile"),
      step(6, "answer"),
      step(7, "verify"),
    ],
  },
];

export const APPROVALS = [
  {
    refund_id: 31,
    ticket_id: 7,
    ticket_reference: "TCK-0007",
    customer_name: "Meera Iyer",
    order_number: "ORD-1001",
    txn_ref: "TXN-5501",
    payment_amount: "2400.00",
    amount: "2400.00",
    reason: "Charged twice",
    requested_by_type: "ai",
    created_at: NOW,
  },
  {
    refund_id: 32,
    ticket_id: 8,
    ticket_reference: "TCK-0008",
    customer_name: "Kabir Shah",
    order_number: "ORD-1002",
    txn_ref: "TXN-5502",
    payment_amount: "1800.00",
    amount: "900.00",
    reason: "Item arrived damaged",
    requested_by_type: "ai",
    created_at: NOW,
  },
];

/** /demo: two sample customers, and one run with a bit of everything - two
 * specialists, a blocked action, a disagreement and a refund over the limit. */
export const DEMO_CUSTOMERS = [
  {
    name: "Rohan Sharma",
    email: "rohan.sharma@example.com",
    situation: "Paid twice for the same wireless earbuds, ₹4,200 each time.",
    messages: [
      {
        label: "Charged twice",
        text: "I was charged twice for ORD-10003, please refund the extra charge",
        shows: "The refund is over the AI's ₹1,000 limit, so a person has to approve it",
      },
      {
        label: "Never arrived",
        text: "ORD-10000 says delivered but I never got it",
        shows: "The AI checks the tracking and can ask the carrier to look for the parcel",
      },
      {
        label: "Wants a person",
        text: "I don't want to talk to a bot, connect me to a real person",
        shows: "Goes straight to the team, with a summary",
      },
    ],
  },
  {
    name: "Meera Iyer",
    email: "meera.iyer@example.com",
    situation: "Wants to return a desk lamp, but the return period ended on 3 December.",
    messages: [
      {
        label: "Too late to return",
        text: "I want to return the desk lamp from ORD-10006, it broke",
        shows: "The return date is checked in code, so the AI can't be talked into it",
      },
    ],
  },
];

export const NO_TRACE = { ticket_reference: null, ticket_status: null, handoff: null, refunds: [], runs: [] };

type Call = { result: object; args?: object; denied?: string };

function demoStep(ordinal: number, node: string, latency: number | null, output: object, agent: string | null = null, calls: Record<string, Call> = {}) {
  return {
    ...step(ordinal, node, agent),
    model: latency && node !== "commit" ? "nebius:deepseek-ai/DeepSeek-V4.1-Flash-1214" : null,
    latency_ms: latency,
    output,
    tool_calls: Object.entries(calls).map(([tool_name, c]) => ({
      tool_name,
      arguments: { order_number: "ORD-10003", ...c.args },
      result: c.result,
      authorized: !c.denied,
      deny_reason: c.denied ?? null,
      latency_ms: 12,
    })),
  };
}

const REFUND = { txn_ref: "TXN-90004", amount: "4200.00", reason: "charged twice" };
const OVER_LIMIT = "refund amount 4200.00 exceeds the auto-approval ceiling of 1000.0";

export const DEMO_TRACE = {
  ticket_reference: "T-1014",
  ticket_status: "ai_working",
  handoff: null,
  refunds: [{ amount: "4200.00", order_number: "ORD-10003", status: "requested" }],
  runs: [
    {
      ...RUNS[0],
      id: 41,
      intent: "refund_request",
      confidence: 0.94,
      total_tokens_in: 6120,
      total_tokens_out: 540,
      est_cost_usd: "0.0013",
      latency_ms: 6400,
      specialists: ["payments", "logistics"],
      conflicts: [
        {
          kind: "fact",
          agents: ["logistics", "payments"],
          subject: "order ORD-10003",
          detail: "The order record says 'delivered' but the carrier says 'in_transit'.",
          resolution: "rule",
          rule: "carrier_is_truth_for_parcel",
          kept: "logistics: track_shipment(ORD-10003) = in_transit",
          dropped: ["payments: get_order(ORD-10003) = delivered"],
        },
      ],
      steps: [
        demoStep(1, "classify", 420, { intent: "refund_request", confidence: 0.94, secondary_intent: "delivery_issue" }),
        demoStep(2, "supervisor", null, { specialists: ["payments", "logistics"], tool_group: "specialists" }),
        demoStep(3, "retrieve", 180, { count: 4, chunk_ids: [3, 4, 7, 9], reranked: true }, "knowledge"),
        demoStep(4, "specialist", 2300, { tool_calls: 2, text: "Two payments were taken." }, "payments", {
          list_transactions_for_order: { result: { transactions: [] } },
          request_refund: { args: REFUND, result: { proposed: true, needs_approval: true, reason: OVER_LIMIT } },
        }),
        demoStep(5, "specialist", 1900, { tool_calls: 2, text: "Still on its way." }, "logistics", {
          track_shipment: { result: { status: "in_transit" } },
          open_carrier_investigation: {
            result: { denied: true },
            denied: "only 2 day(s) past the promised date - delays up to 3 days are normal",
          },
        }),
        demoStep(6, "reconcile", null, { agents: ["payments", "logistics"] }),
        demoStep(7, "commit", null, {}, "payments", {
          request_refund: { args: REFUND, result: { pending_approval: true, refund_id: 31, reason: OVER_LIMIT } },
        }),
        demoStep(8, "answer", 1500, { draft: "…", citations: [] }),
        demoStep(9, "verify", 900, { passed: true }),
      ],
    },
  ],
};

export const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

/** Puts a console session in localStorage before any page script runs. */
export async function signIn(page: Page) {
  await page.addInitScript((agent) => {
    localStorage.setItem("support-console-token", "test-token");
    localStorage.setItem("support-console-agent", JSON.stringify(agent));
  }, AGENT);
}

type Overrides = Record<string, (route: Route) => unknown>;

/** Mocks every /api/** call the console and admin pages make. `overrides`
 * maps a path (no query string) to a handler and wins over the defaults. */
export async function mockApi(page: Page, overrides: Overrides = {}) {
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (overrides[path]) return overrides[path](route);

    switch (path) {
      case "/api/auth/me":
        return json(route, AGENT);
      case "/api/admin/tickets":
        return json(route, { items: [TICKET], total: 1 });
      case `/api/admin/tickets/${TICKET.id}`:
        return json(route, TICKET_DETAIL);
      case `/api/admin/tickets/${TICKET.id}/runs`:
        return json(route, RUNS);
      case "/api/console/queue":
        return json(route, []);
      case "/api/console/corrections":
        return json(route, []);
      case "/api/console/approvals":
        return json(route, APPROVALS);
      case "/api/admin/metrics/overview":
        return json(route, {
          total_tickets: 120,
          open_tickets: 14,
          closed_tickets: 106,
          ai_resolution_rate: 0.72,
          escalation_rate: 0.18,
          avg_first_response_seconds: 9,
          avg_resolution_seconds: 840,
          total_est_cost_usd: 0.42,
        });
      case "/api/admin/metrics/channels":
        return json(route, [
          { channel: "web", count: 70, ai_resolved: 55, escalated: 10 },
          { channel: "email", count: 50, ai_resolved: 30, escalated: 12 },
        ]);
      case "/api/admin/metrics/intents":
        return json(route, [{ intent: "order_status", count: 40, escalation_rate: 0.05 }]);
      case "/api/admin/metrics/escalations":
        return json(route, [{ reason_code: "customer_requested_human", count: 9 }]);
      case "/api/admin/metrics/agents":
        return json(route, [
          { agent: "orders", runs: 30, tool_calls: 60, denied: 2, conflicts: 3 },
          { agent: "payments", runs: 25, tool_calls: 40, denied: 5, conflicts: 3 },
        ]);
      case "/api/demo/customers":
        return json(route, DEMO_CUSTOMERS);
      case "/api/demo/trace":
        return json(route, NO_TRACE);
      case "/api/demo/new-conversation":
      case "/api/customer/logout":
        return route.fulfill({ status: 204 });
      case "/api/customer/login":
        return json(route, { email: route.request().postDataJSON().email, created: false });
      case "/api/customer/messages":
      case "/api/customer/tickets":
        return json(route, []);
      default:
        return json(route, { detail: `no mock for ${path}` }, 404);
    }
  });
}

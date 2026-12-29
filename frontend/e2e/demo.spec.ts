import { expect, test, type Page, type WebSocketRoute } from "@playwright/test";
import { DEMO_CUSTOMERS, DEMO_TRACE, json, mockApi, NO_TRACE } from "./mocks";

const ROHAN = DEMO_CUSTOMERS[0];

type Handlers = Parameters<typeof mockApi>[1];

/** Opens /demo and picks Rohan. `trace` can be swapped while the test runs. */
async function openAsRohan(page: Page, handlers: Handlers = {}) {
  const state: { trace: object; ws?: WebSocketRoute; logins: string[] } = { trace: NO_TRACE, logins: [] };
  await mockApi(page, {
    "/api/demo/trace": (route) => json(route, state.trace),
    "/api/customer/login": (route) => {
      const { email } = route.request().postDataJSON() as { email: string };
      state.logins.push(email);
      return json(route, { email, created: false });
    },
    ...handlers,
  });
  await page.routeWebSocket(/\/channels\/web\/ws/, (route) => {
    state.ws = route;
  });
  await page.goto("/demo");
  await page.getByRole("button", { name: /Rohan Sharma/ }).click();
  await expect(page.getByText("Online")).toBeVisible();
  return state;
}

const panel = (page: Page) => page.getByRole("region", { name: "Behind the scenes" });
const stage = (page: Page, key: string) => panel(page).locator(`[data-stage="${key}"]`);

const isPhone = (page: Page) => (page.viewportSize()?.width ?? 0) < 1024;

async function showRun(page: Page) {
  if (isPhone(page)) await page.getByRole("tab", { name: /Behind the scenes/ }).click();
}

const progress = (stage: string, label: string, agent: string | null = null) =>
  JSON.stringify({ type: "progress", stage, agent, label });

test("a run is explained first, then followed live, then filled in", async ({ page }) => {
  const state = await openAsRohan(page);
  expect(state.logins).toEqual([ROHAN.email]);

  await page.getByRole("button", { name: /charged twice for ORD-10003/ }).click();
  await showRun(page);
  await expect(stage(page, "read")).toHaveAttribute("data-state", "active");
  await expect(stage(page, "check")).toHaveAttribute("data-state", "idle");

  state.ws!.send(progress("classify", "Reading your message"));
  state.ws!.send(progress("specialist", "Checking your payments", "payments"));
  state.ws!.send(progress("specialist", "Tracking your parcel", "logistics"));
  await expect(stage(page, "read")).toHaveAttribute("data-state", "done");
  const records = stage(page, "records");
  await expect(records.getByRole("group", { name: "Payments specialist" })).toContainText("Checking your payments");
  await expect(records.getByRole("group", { name: "Logistics specialist" })).toContainText("Tracking your parcel");

  state.trace = DEMO_TRACE;
  state.ws!.send(JSON.stringify({ type: "reply", text: "A person will approve your refund." }));

  await expect(panel(page).getByRole("status")).toContainText("₹4,200 refund is waiting for approval");
  await expect(stage(page, "read")).toContainText("Refund request and delivery issue, 94% sure");
  await expect(records).toContainText("Tracked the parcel");
  await expect(records).toContainText("Blocked");
  await expect(records).toContainText("Only 2 days past the promised date, delays up to 3 days are normal");
  await expect(stage(page, "settle")).toContainText("the carrier says in transit. The carrier's tracking wins.");
  await expect(stage(page, "change")).toContainText("Needs approval");
  await expect(stage(page, "change")).toContainText("₹4,200 is over the AI's ₹1,000 limit");
  await expect(stage(page, "change")).toHaveAttribute("data-state", "waiting"); // no tick: nothing happened yet
  await expect(stage(page, "check")).toContainText("Passed");
  await expect(panel(page)).toContainText("6.4s");
  await expect(panel(page)).toContainText("$0.0013");

  // The full record is the same component the ticket page uses
  await panel(page).getByRole("button", { name: /^Run 41/ }).click();
  await expect(panel(page).getByRole("region", { name: "Conflicts between agents" })).toBeVisible();
});

test("a handoff is shown, and a new conversation starts clean", async ({ page }) => {
  let restarts = 0;
  const state = await openAsRohan(page, {
    "/api/demo/new-conversation": (route) => {
      restarts += 1;
      state.trace = NO_TRACE;
      return route.fulfill({ status: 204 });
    },
  });
  await page.getByRole("button", { name: /connect me to a real person/ }).click();
  state.trace = {
    ...DEMO_TRACE,
    ticket_status: "escalated",
    refunds: [],
    handoff: {
      reason_code: "customer_requested_human",
      reason_detail: "The customer explicitly asked to speak with a person.",
      status: "queued",
    },
    // saved without totals, like a real handed-over run
    runs: [
      {
        ...DEMO_TRACE.runs[0], outcome: null, intent: null, confidence: null, latency_ms: null, finished_at: null,
        est_cost_usd: "0", specialists: [], conflicts: [], steps: DEMO_TRACE.runs[0].steps.slice(0, 1),
      },
    ],
  };
  state.ws!.send(JSON.stringify({ type: "reply", text: "I've passed this to our support team." }));
  await expect(page.getByText("I've passed this to our support team.")).toBeVisible();

  await showRun(page);
  const ending = panel(page).getByRole("status");
  await expect(ending).toContainText("Handed to a person");
  await expect(ending).toContainText("explicitly asked to speak with a person");
  await expect(stage(page, "records")).toHaveAttribute("data-state", "skipped");
  await expect(panel(page)).toContainText("420ms"); // from the steps
  await expect(panel(page).getByText("Cost")).toHaveCount(0); // not known, so not shown

  await ending.getByRole("button", { name: "Start a new conversation" }).click();
  await expect(page.getByText("What can we help with?")).toBeVisible();
  await expect(page.getByText("I've passed this to our support team.")).toHaveCount(0);
  expect(restarts).toBe(1);
});

test("a refresh keeps the customer, and changing customer goes back to the list", async ({ page }) => {
  await openAsRohan(page);
  await page.reload();
  await expect(page.getByText("Online")).toBeVisible();
  await page.getByRole("button", { name: "Change customer" }).click();
  await expect(page.getByRole("button", { name: /Meera Iyer/ })).toBeVisible();
});

test("an expired sign-in goes back to the list", async ({ page }) => {
  await page.addInitScript((email) => {
    localStorage.setItem("support-chat-customer", JSON.stringify({ email }));
  }, ROHAN.email);
  const signedOut = (route: Parameters<typeof json>[0]) => json(route, { detail: "not signed in" }, 401);
  await mockApi(page, { "/api/customer/messages": signedOut, "/api/demo/trace": signedOut });
  await page.goto("/demo");
  await expect(page.getByRole("heading", { name: "Pick a customer to write in as" })).toBeVisible();
});

test("the list says what to do when it can't load or is empty", async ({ page }) => {
  let body: unknown = null;
  await mockApi(page, {
    "/api/demo/customers": (route) => (body ? json(route, body) : json(route, { detail: "down" }, 500)),
  });
  await page.goto("/demo");
  await expect(page.getByRole("alert")).toContainText("The server had a problem");
  body = [];
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByText("No sample customers yet")).toBeVisible();
});

test("on a phone the chat and the steps are tabs, with no sideways scroll", async ({ page }) => {
  test.skip(!isPhone(page), "mobile project only");
  const state = await openAsRohan(page);
  const fits = () =>
    page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
  expect(await fits()).toBe(true);

  state.trace = DEMO_TRACE;
  await page.getByRole("button", { name: /charged twice for ORD-10003/ }).click();
  state.ws!.send(JSON.stringify({ type: "reply", text: "A person will approve your refund." }));
  await expect(page.getByRole("tab", { name: "Behind the scenes , updated" })).toBeVisible();
  await expect(panel(page)).toBeHidden();
  await showRun(page);
  await expect(panel(page)).toBeVisible();
  await expect(stage(page, "change")).toContainText("Needs approval");
  expect(await fits()).toBe(true);
});

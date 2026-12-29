import { expect, test } from "@playwright/test";
import { json, mockApi } from "./mocks";

test("chat shows agent progress, then the reply", async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem("support-chat-customer", JSON.stringify({ email: "meera@example.com" }));
  });
  await mockApi(page);

  // Frames are sent one at a time, each after the test has checked the
  // last one, so every intermediate state is seen.
  let ws: import("@playwright/test").WebSocketRoute | undefined;
  await page.routeWebSocket(/\/channels\/web\/ws/, (route) => {
    ws = route;
  });

  await page.goto("/chat");
  await expect(page.getByText("Online")).toBeVisible();

  await page.getByPlaceholder("Type a message").fill("Where is my order?");
  await page.getByRole("button", { name: "Send" }).click();

  const progress = page.getByTestId("agent-progress");
  await expect(progress).toBeVisible();

  ws!.send(JSON.stringify({ type: "progress", stage: "classify", agent: null, label: "Reading your message" }));
  await expect(progress).toContainText("Reading your message");

  ws!.send(JSON.stringify({ type: "progress", stage: "specialist", agent: "logistics", label: "Checking your order" }));
  await expect(progress).toContainText("Checking your order");
  await expect(progress).not.toContainText("logistics");

  ws!.send(JSON.stringify({ type: "reply", text: "Your parcel ORD-1001 arrives tomorrow." }));
  await expect(page.getByText("Your parcel ORD-1001 arrives tomorrow.")).toBeVisible();
  await expect(progress).toHaveCount(0);
});

test("legacy frames with no type still count as replies", async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem("support-chat-customer", JSON.stringify({ email: "meera@example.com" }));
  });
  await mockApi(page);
  await page.routeWebSocket(/\/channels\/web\/ws/, (ws) => {
    ws.onMessage(() => ws.send(JSON.stringify({ text: "Old-style reply." })));
  });

  await page.goto("/chat");
  await expect(page.getByText("Online")).toBeVisible();
  await page.getByPlaceholder("Type a message").fill("hi");
  await page.getByRole("button", { name: "Send" }).click();

  await expect(page.getByText("Old-style reply.")).toBeVisible();
  await expect(page.getByTestId("agent-progress")).toHaveCount(0);
});

test("a person's reply is labelled as a person, and a dropped connection catches up", async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem("support-chat-customer", JSON.stringify({ email: "meera@example.com" }));
  });
  let saved: unknown[] = [];
  await mockApi(page, { "/api/customer/messages": (route) => json(route, saved) });
  let ws: import("@playwright/test").WebSocketRoute | undefined;
  await page.routeWebSocket(/\/channels\/web\/ws/, (route) => {
    ws = route;
  });

  await page.goto("/chat");
  await expect(page.getByText("Online")).toBeVisible();
  ws!.send(JSON.stringify({ type: "reply", role: "human_agent", text: "Priya here, I'm looking into it." }));
  await expect(page.getByText("Priya here, I'm looking into it.")).toBeVisible();

  saved = [
    { id: 1, role: "human_agent", text: "Priya here, I'm looking into it.", created_at: "2026-10-01T10:00:00Z" },
    { id: 2, role: "human_agent", text: "All sorted while you were offline.", created_at: "2026-10-01T10:01:00Z" },
  ];
  await ws!.close();
  await expect(page.getByText("All sorted while you were offline.")).toBeVisible();
  await expect(page.getByText("Priya here, I'm looking into it.")).toHaveCount(1);
});

test("an expired session goes back to the login form", async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem("support-chat-customer", JSON.stringify({ email: "meera@example.com" }));
  });
  await mockApi(page, {
    "/api/customer/messages": (route) => json(route, { detail: "not signed in" }, 401),
    "/api/customer/logout": (route) => route.fulfill({ status: 204 }),
  });
  await page.goto("/chat");
  await expect(page.getByLabel("Email")).toBeVisible();
});

test("the dots stop when nothing comes back", async ({ page }) => {
  await page.clock.install();
  await page.addInitScript(() => {
    localStorage.setItem("support-chat-customer", JSON.stringify({ email: "meera@example.com" }));
  });
  await mockApi(page);
  await page.routeWebSocket(/\/channels\/web\/ws/, () => {});
  await page.goto("/chat");
  await expect(page.getByText("Online")).toBeVisible();
  await page.getByPlaceholder("Type a message").fill("anyone there?");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByTestId("agent-progress")).toBeVisible();

  await page.clock.runFor(46_000);
  await expect(page.getByText("Your message is with our team.")).toBeVisible();
  await expect(page.getByTestId("agent-progress")).toHaveCount(0);
});

import { expect, test } from "@playwright/test";
import { json, mockApi, signIn } from "./mocks";

const ESCALATION = {
  id: 5,
  ticket_id: 7,
  ticket_reference: "TCK-0007",
  reason_code: "customer_requested_human",
  priority: "P2",
  status: "claimed",
  required_skill: null,
  created_at: new Date().toISOString(),
  claimed_by: 1,
  human_note: null,
  handoff_packet: {
    ticket_reference: "TCK-0007",
    escalation_reason: "customer_requested_human",
    reason_detail: "The customer asked for a person.",
    priority: "P2",
    required_skill: null,
    customer: { id: 1, name: "Meera Iyer", tier: "standard", verified: true },
    summary: "Asked about a double charge, then for a person.",
    timeline: [],
    entities: {},
    suggested_reply: null,
    ai_confidence: 0.8,
    intent: "human_request",
    generated_at: new Date().toISOString(),
  },
};

test("staff are told when the AI could not take a ticket back", async ({ page }) => {
  await signIn(page);
  await mockApi(page, {
    "/api/console/queue": (route) => json(route, [ESCALATION]),
    "/api/console/escalations/5": (route) => json(route, ESCALATION),
    "/api/console/escalations/5/transcript": (route) => json(route, []),
    "/api/console/escalations/5/return-to-ai": (route) =>
      json(route, { detail: "The AI couldn't take this back, so it is still with you." }, 502),
  });
  await page.goto("/console");
  await page.getByText("TCK-0007").first().click();

  await page.getByRole("tab", { name: "Hand back to AI" }).click();
  const note = page.getByLabel(/resumes the conversation with this note/);
  await note.fill("Refund approved, let them know.");
  await page.getByRole("button", { name: "Hand back to AI" }).click();

  await expect(page.getByRole("alert")).toContainText("still with you");
  // The note is kept, so they can try again without typing it twice
  await expect(note).toHaveValue("Refund approved, let them know.");
});

import { expect, test } from "@playwright/test";
import { json, mockApi, signIn } from "./mocks";

test("ticket detail shows specialist lanes and the conflicts panel", async ({ page }) => {
  await signIn(page);
  await mockApi(page);

  await page.goto("/admin/tickets");
  await page.getByRole("link", { name: /TCK-0007/ }).first().click();
  await expect(page).toHaveURL(/\/admin\/tickets\/7$/);

  await page.getByRole("tab", { name: /AI reasoning/ }).click();
  const reasoning = page.getByRole("region", { name: "AI reasoning" });

  await expect(reasoning.getByLabel("Payments agent")).toBeVisible();
  await expect(reasoning.getByLabel("Logistics agent")).toBeVisible();

  const conflicts = reasoning.getByRole("region", { name: "Conflicts between agents" });
  await expect(conflicts).toBeVisible();
  await expect(conflicts.getByText("Facts disagreed")).toBeVisible();
});

test("a person marks an AI reply as wrong", async ({ page }) => {
  await signIn(page);
  const saved: Record<string, unknown>[] = [];
  let refuse = true;
  await mockApi(page, {
    "/api/console/corrections": (route) => {
      if (route.request().method() === "GET") return json(route, saved);
      if (refuse) {
        refuse = false;
        return json(route, { detail: "The reply you are correcting already passes these checks." }, 422);
      }
      const body = route.request().postDataJSON();
      saved.push({
        id: 1,
        message_id: body.message_id,
        ticket_id: 7,
        problem: body.problem,
        note: null,
        eval_case: { must_mention: body.must_say, must_not_mention: body.must_not_say },
        created_at: new Date().toISOString(),
      });
      return json(route, saved[0]);
    },
  });
  await page.goto("/admin/tickets/7");

  // Only the AI's reply can be marked, not the customer's message
  await expect(page.getByRole("button", { name: "Mark as wrong" })).toHaveCount(1);
  await page.getByRole("button", { name: "Mark as wrong" }).click();
  const form = page.getByRole("form", { name: "Correct this reply" });
  const save = form.getByRole("button", { name: "Save correction" });
  await expect(save).toBeDisabled();

  await form.getByLabel("A right answer must say").fill("refund\n\n5 to 7 business days");
  await save.click();
  await expect(form.getByRole("alert")).toContainText("already passes these checks");
  await save.click();

  await expect(form).toBeHidden();
  await expect(page.getByText("The answer was wrong")).toBeVisible();
  expect(saved[0]).toMatchObject({
    message_id: 2,
    problem: "wrong_answer",
    eval_case: { must_mention: ["refund", "5 to 7 business days"], must_not_mention: [] },
  });

  // Nothing to check in the reply when it should have gone to a person
  await page.getByRole("button", { name: "Edit correction" }).click();
  await form.getByLabel("It should have gone to a person").check();
  await expect(form.getByLabel("A right answer must say")).toBeHidden();
  await expect(save).toBeEnabled();
});

import { test, expect } from "@playwright/test";
import { readFileSync } from "node:fs";
const fixture = JSON.parse(
  readFileSync(new URL("../.e2e/fixture.json", import.meta.url), "utf8"),
);
test("image workspace box editing and task dialogs", async ({
  page,
  request,
}) => {
  const token = (
    await (
      await request.post(fixture.api + "/api/auth/login", {
        data: { username: "admin", password: "browser-test-only" },
      })
    ).json()
  ).access_token;
  const headers = { Authorization: "Bearer " + token };
  const sid = (
    await (
      await request.post(
        fixture.api + `/api/projects/${fixture.projects[0].id}/stacks`,
        {
          headers,
          data: {
            name: "Editing " + Date.now(),
            planes: [0, 1, 2].map((i) => ({
              order_index: i,
              filename: `plane_${i}.tif`,
            })),
          },
        },
      )
    ).json()
  ).id;
  const state = async () =>
    (
      await request.get(fixture.api + `/api/stacks/${sid}/cascade`, { headers })
    ).json();
  await page.goto("/login");
  await page.evaluate((t) => localStorage.setItem("annotator_token", t), token);
  await page.goto(`/stacks/${sid}/cascade`);
  const canvas = page.getByLabel("Editable annotation overlay");
  await expect(canvas).toHaveAttribute("data-ready", "true");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  const bounds = (await canvas.boundingBox())!;
  expect(bounds.height).toBeGreaterThan(700);
  await page.getByRole("button", { name: "Draw box", exact: true }).click();
  const x = bounds.x + bounds.width * 0.5,
    y = bounds.y + bounds.height * 0.5;
  await page.mouse.move(x - 80, y - 60);
  await page.mouse.down();
  await page.mouse.move(x + 80, y + 60, { steps: 8 });
  await page.mouse.up();
  await expect(
    page.getByText("Click the target cell", { exact: true }),
  ).toBeVisible();
  await page.mouse.click(x, y);
  await expect
    .poll(
      async () =>
        (await state()).items.filter(
          (i: any) => i.kind === "box" && !i.payload.deleted,
        ).length,
    )
    .toBe(1);
  const original = (await state()).items.find((i: any) => i.kind === "box")
    .payload.xyxy;
  await page.mouse.move(x + 35, y + 15);
  await page.mouse.down();
  await page.mouse.move(x + 65, y + 40, { steps: 8 });
  await page.mouse.up();
  await expect
    .poll(async () =>
      JSON.stringify(
        (await state()).items.find((i: any) => i.kind === "box").payload.xyxy,
      ),
    )
    .not.toBe(JSON.stringify(original));
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect
    .poll(async () =>
      JSON.stringify(
        (await state()).items.find((i: any) => i.kind === "box").payload.xyxy,
      ),
    )
    .toBe(JSON.stringify(original));
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect
    .poll(
      async () =>
        (await state()).items.find((i: any) => i.kind === "box").payload
          .deleted,
    )
    .toBe(true);
  await page.getByRole("button", { name: "Redo", exact: true }).click();
  await page.getByRole("button", { name: "Redo", exact: true }).click();
  await expect
    .poll(async () =>
      JSON.stringify(
        (await state()).items.find((i: any) => i.kind === "box").payload.xyxy,
      ),
    )
    .not.toBe(JSON.stringify(original));
  const moved = (await state()).items.find((i: any) => i.kind === "box").payload
    .xyxy;
  await page.mouse.move(x - 50, y - 35);
  await page.mouse.down();
  await page.mouse.move(x - 90, y - 65, { steps: 8 });
  await page.mouse.up();
  await expect
    .poll(async () =>
      JSON.stringify(
        (await state()).items.find((i: any) => i.kind === "box").payload.xyxy,
      ),
    )
    .not.toBe(JSON.stringify(moved));
  const oldTarget = (await state()).items.find((i: any) => i.kind === "box")
    .payload.target_xy;
  await page.mouse.move(x + 30, y + 25);
  await page.mouse.down();
  await page.mouse.move(x + 45, y + 35, { steps: 8 });
  await page.mouse.up();
  await expect
    .poll(async () =>
      JSON.stringify(
        (await state()).items.find((i: any) => i.kind === "box").payload
          .target_xy,
      ),
    )
    .not.toBe(JSON.stringify(oldTarget));
  await page.getByRole("button", { name: "Delete", exact: true }).click();
  await expect
    .poll(
      async () =>
        (await state()).items.find((i: any) => i.kind === "box").payload
          .deleted,
    )
    .toBe(true);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect
    .poll(
      async () =>
        (await state()).items.find((i: any) => i.kind === "box").payload
          .deleted || false,
    )
    .toBe(false);
  // Right-click drawing is always available after saving a box, with no tool switch.
  const liveBoxes = async () =>
    (await state()).items.filter(
      (i: any) => i.kind === "box" && !i.payload.deleted,
    );
  for (const offset of [290, -290]) {
    await page.mouse.click(x + offset - 60, y - 60, { button: "right" });
    await page.mouse.move(x + offset + 60, y + 60);
    await page.mouse.click(x + offset + 60, y + 60, { button: "right" });
    await expect(
      page.getByText("Click the target cell", { exact: true }),
    ).toBeVisible();
    await page.mouse.click(x + offset, y);
    await expect
      .poll(async () => (await liveBoxes()).length)
      .toBe(offset > 0 ? 2 : 3);
    await expect(
      page.getByText("Click the target cell", { exact: true }),
    ).toHaveCount(0);
  }
  // Empty-space clicks clear selection; Backspace must then leave annotations alone.
  await page.mouse.click(x, y + 200);
  await expect(
    page.getByRole("button", { name: "Delete", exact: true }),
  ).toBeDisabled();
  await page.keyboard.press("Backspace");
  expect((await liveBoxes()).length).toBe(3);
  await page.mouse.click(x + 290, y);
  await expect(
    page.getByRole("button", { name: "Delete", exact: true }),
  ).toBeEnabled();
  await page.keyboard.press("Backspace");
  await expect.poll(async () => (await liveBoxes()).length).toBe(2);
  await page.keyboard.press("Control+z");
  await expect.poll(async () => (await liveBoxes()).length).toBe(3);
  await page
    .getByRole("button", { name: "Train detector", exact: true })
    .click();
  await expect(
    page.getByRole("dialog", { name: "Train box detector" }),
  ).toBeVisible();
  await expect(
    page.getByText("Native pixels per input pixel", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Close dialog" }).click();
  await page
    .getByRole("button", { name: "Train morphology", exact: true })
    .click();
  await expect(
    page.getByText("Thin-branch connectivity weight", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText("Native pixels per input pixel", { exact: true }),
  ).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await page.screenshot({
    path: "test-results/image-workspace.png",
    fullPage: true,
  });
});

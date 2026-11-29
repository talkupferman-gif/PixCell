import { test, expect, Page } from "@playwright/test";
import { readFileSync } from "node:fs";
const fixture = JSON.parse(
  readFileSync(new URL("../.e2e/fixture.json", import.meta.url), "utf8"),
);
let headers: Record<string, string>;
test.beforeAll(async ({ request }) => {
  const r = await request.post(fixture.api + "/api/auth/login", {
    data: { username: "admin", password: "browser-test-only" },
  });
  headers = { Authorization: "Bearer " + (await r.json()).access_token };
});
async function login(page: Page) {
  await page.goto("/login");
  await page.getByPlaceholder("Username").fill("admin");
  await page.getByPlaceholder("Password").fill("browser-test-only");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(
    page.getByRole("heading", { name: "Projects", exact: true }),
  ).toBeVisible();
}

test("native WSI box, target, triplet masks, quality and recovery persist", async ({
  page,
  request,
  context,
}) => {
  const created = await request.post(
    fixture.api + `/api/projects/${fixture.projects[0].id}/stacks`,
    {
      headers,
      data: {
        name: "Cascade browser " + Date.now(),
        planes: [0, 1, 2].map((i) => ({
          order_index: i,
          filename: `plane_${i}.tif`,
        })),
      },
    },
  );
  expect(created.ok()).toBeTruthy();
  const sid = (await created.json()).id;
  const getState = async () =>
    (
      await request.get(fixture.api + `/api/stacks/${sid}/cascade`, { headers })
    ).json();
  await login(page);
  await page.goto(`/stacks/${sid}/cascade`);
  await page.getByLabel("Box focal plane").selectOption("1");
  await page.getByRole("button", { name: "Draw box", exact: true }).click();
  const canvas = page.getByLabel("Editable annotation overlay").first();
  await expect(canvas).toHaveAttribute("data-ready", "true");
  const bounds = (await canvas.boundingBox())!;
  const cx = bounds.x + bounds.width / 2,
    cy = bounds.y + bounds.height / 2;
  await page.mouse.click(cx - 75, cy - 70, { button: "right" });
  await page.mouse.move(cx + 75, cy + 70);
  await page.mouse.click(cx + 75, cy + 70, { button: "right" });
  await expect(page.getByText("Click the target cell")).toBeVisible();
  await page.mouse.click(cx, cy);
  await expect
    .poll(
      async () =>
        (await getState()).items.filter((i: any) => i.kind === "box").length,
    )
    .toBe(1);
  let st = await getState();
  const box = st.items.find((i: any) => i.kind === "box");
  const cell = box.payload.cell_id;
  expect(box.payload.xyxy[0]).toBeGreaterThanOrEqual(0);
  expect(box.payload.xyxy[2]).toBeLessThanOrEqual(512);
  await page.getByRole("button", { name: "Targets", exact: true }).click();
  await page.getByRole("button", { name: "Q5", exact: true }).click();
  await page.getByRole("button", { name: "Close dialog" }).click();
  await expect.poll(async () => (await getState()).cells[0].grade).toBe(5);
  await page.getByRole("button", { name: "Three-plane masks" }).click();
  await expect(page.getByLabel("Editable annotation overlay")).toHaveCount(3);
  const middle = page.getByLabel("Editable annotation overlay").nth(1);
  await middle.scrollIntoViewIfNeeded();
  await expect(middle).toHaveAttribute("data-ready", "true");
  const b = (await middle.boundingBox())!;
  const x = b.x + b.width * 0.5,
    y = b.y + b.height * 0.5,
    r = Math.min(b.width, b.height) * 0.12;
  await page.mouse.click(x + r, y, { button: "right" });
  for (let i = 1; i <= 32; i++) {
    const a = (i / 32) * Math.PI * 2;
    await page.mouse.move(x + r * Math.cos(a), y + r * Math.sin(a));
  }
  const detail = await (
    await request.get(fixture.api + `/api/stacks/${sid}`, { headers })
  ).json();
  const pid = detail.planes[1].id;
  const masks = async () =>
    (
      await request.get(
        fixture.api + `/api/stacks/${sid}/annotations?plane_id=${pid}`,
        { headers },
      )
    ).json();
  await expect.poll(async () => (await masks()).cells.length).toBe(1);
  expect((await masks()).cells[0].id).toBe(cell);
  await page
    .getByRole("button", {
      name: "Mark complete",
      exact: true,
    })
    .nth(1)
    .click();
  await expect
    .poll(
      async () =>
        (await getState()).items.filter((i: any) => i.kind === "review").length,
    )
    .toBe(1);
  await page.reload();
  await page.getByRole("button", { name: "Targets", exact: true }).click();
  await page.locator("dialog .cell-list button").first().click();
  await page.getByRole("button", { name: "Close dialog" }).click();
  await page.getByRole("button", { name: "Three-plane masks" }).click();
  await expect(page.getByLabel("Editable annotation overlay")).toHaveCount(3);
  expect((await masks()).cells[0].id).toBe(cell);
  await expect(
    page.getByLabel("Editable annotation overlay").nth(1),
  ).toHaveAttribute("data-mask-ready", "true");
  let maskFetches = 0;
  page.on("request", (r) => {
    if (r.url().includes("/api/masks/file")) maskFetches++;
  });
  // Two collaboration polls must not re-download an unchanged mask.
  for (let i = 0; i < 2; i++)
    await page.waitForResponse(
      (r) =>
        r.url().endsWith(`/api/stacks/${sid}/cascade`) && r.status() === 304,
    );
  expect(maskFetches).toBe(0);
  await page
    .getByRole("button", { name: "Focus on center plane", exact: true })
    .click();
  await expect(page.getByLabel("Editable annotation overlay")).toHaveCount(1);
  await page
    .getByRole("button", { name: "Show neighboring planes", exact: true })
    .click();
  await expect(page.getByLabel("Editable annotation overlay")).toHaveCount(3);
  const beforeOffline = (await getState()).revision;
  await context.setOffline(true);
  await expect(page.getByText("Offline", { exact: true })).toBeVisible();
  const again = page.getByLabel("Editable annotation overlay").nth(1);
  await expect(again).toHaveAttribute("data-ready", "true");
  const ab = (await again.boundingBox())!;
  const ax = ab.x + ab.width * 0.55,
    ay = ab.y + ab.height * 0.5,
    ar = 20;
  await page.mouse.click(ax + ar, ay, { button: "right" });
  for (let i = 1; i <= 32; i++) {
    const a = (i / 32) * Math.PI * 2;
    await page.mouse.move(ax + ar * Math.cos(a), ay + ar * Math.sin(a));
  }
  await expect
    .poll(async () =>
      page.evaluate(() =>
        Object.keys(localStorage).some(
          (k) =>
            k.startsWith("astroseg-drafts") &&
            JSON.parse(localStorage.getItem(k) || "[]").length > 0,
        ),
      ),
    )
    .toBeTruthy();
  await context.setOffline(false);
  await expect
    .poll(async () => (await getState()).revision, { timeout: 20000 })
    .toBe(beforeOffline + 1);
  expect((await masks()).cells).toHaveLength(1);
  await expect(page.getByText("Failed to fetch", { exact: true })).toHaveCount(
    0,
  );
  await page.getByRole("button", { name: "Targets", exact: true }).click();
  await page.getByLabel("Find a target").fill("no-such-cell");
  await expect(page.getByText("No matching targets.")).toBeVisible();
  await page.getByLabel("Find a target").fill("");
  await page.getByRole("button", { name: "Close dialog" }).click();
  await page.screenshot({
    path: "test-results/cascade-triplet.png",
    fullPage: true,
  });
});

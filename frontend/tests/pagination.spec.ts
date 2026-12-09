import { test, expect, type Page, type APIRequestContext } from "@playwright/test";
const API = "http://127.0.0.1:8766";
const A = "11111111-1111-4111-8111-111111111111";
const B = "22222222-2222-4222-8222-222222222222";
const listPath = "/api/v1/workspaces/" + A + "/documents";
async function seed(request: APIRequestContext, count: number) {
  const response = await request.post(API + "/__test__/papers", { data: { count } });
  expect(response.ok()).toBe(true);
}
async function login(page: Page) {
  await page.goto("/legacy-library");
  await page.getByLabel("邮箱", { exact: true }).fill("owner@example.test");
  await page.getByLabel("密码", { exact: true }).fill("Synthetic-Only");
  await page.getByRole("button", { name: "登录工作台" }).click();
  await expect(page.locator(".paper-row").first()).toBeVisible();
}
async function next(page: Page) {
  await page.locator(".paper-list").getByRole("button", { name: "下一页", exact: true }).click();
}
async function remove(page: Page, number: number) {
  await page.getByRole("button", { name: "查看 pagination-" + number + ".pdf", exact: true }).click();
  await page.getByRole("button", { name: "删除文献", exact: true }).click();
  await page.getByRole("button", { name: "确认删除", exact: true }).click();
}
test.beforeEach(async ({ request }) => { await request.post(API + "/__test__/reset"); });

test("pagination: delete the sole second-page item returns to ten remaining papers", async ({ page, request }, info) => {
  await seed(request, 11);
  await login(page);
  await next(page);
  await expect(page.locator(".paper-row")).toHaveCount(1);
  await expect(page.getByText("共 11 篇 · 第 2 页")).toBeVisible();
  const refreshed = page.waitForResponse((r) => new URL(r.url()).pathname === listPath && new URL(r.url()).searchParams.get("offset") === "10");
  await remove(page, 11);
  const payload = await (await refreshed).json();
  expect(payload.total).toBe(10);
  expect(payload.items).toEqual([]);
  await info.attach("out-of-range-api-response", { body: JSON.stringify(payload), contentType: "application/json" });
  await expect(page.locator(".paper-row")).toHaveCount(10);
  await expect(page.getByText("共 10 篇 · 第 1 页")).toBeVisible();
  await expect(page.getByRole("heading", { name: "这里还没有文献" })).toHaveCount(0);
  await page.getByRole("button", { name: "刷新列表" }).click();
  await expect(page.locator(".paper-row")).toHaveCount(10);
  await page.screenshot({ path: info.outputPath("recovered-after-delete.png"), fullPage: true });
});

test("pagination: external shrink refreshes to the last valid page rather than first", async ({ page, request }, info) => {
  await seed(request, 25);
  await login(page);
  await next(page);
  await expect(page.getByText("共 25 篇 · 第 2 页")).toBeVisible();
  await next(page);
  await expect(page.getByText("共 25 篇 · 第 3 页")).toBeVisible();
  await seed(request, 12);
  await page.getByRole("button", { name: "刷新列表" }).click();
  await expect(page.locator(".paper-row")).toHaveCount(2);
  await expect(page.getByText("共 12 篇 · 第 2 页")).toBeVisible();
  await expect(page.getByRole("button", { name: "查看 pagination-11.pdf", exact: true })).toBeVisible();
  await expect(page.locator(".paper-list").getByRole("button", { name: "上一页", exact: true })).toBeEnabled();
  await page.screenshot({ path: info.outputPath("recovered-after-external-shrink.png"), fullPage: true });
});

test("pagination: deleting the last workspace paper shows a truly empty library", async ({ page, request }, info) => {
  await seed(request, 1);
  await login(page);
  await remove(page, 1);
  await expect(page.getByRole("heading", { name: "这里还没有文献" })).toBeVisible();
  await expect(page.locator(".paper-row")).toHaveCount(0);
  await expect(page.locator(".paper-list .pagination")).toHaveCount(0);
  await page.getByRole("button", { name: "刷新列表" }).click();
  await expect(page.getByRole("heading", { name: "这里还没有文献" })).toBeVisible();
  await page.screenshot({ path: info.outputPath("truly-empty-library.png"), fullPage: true });
});

test("pagination: switching workspace during controlled recovery rejects the old response", async ({ page, request }, info) => {
  await seed(request, 11);
  await login(page);
  await next(page);
  await expect(page.locator(".paper-row")).toHaveCount(1);
  await seed(request, 10);
  await request.post(API + "/__test__/settings", { data: { holdAOffsetZero: true } });
  try {
    await page.getByRole("button", { name: "刷新列表" }).click();
    await expect.poll(async () => (await (await request.get(API + "/__test__/pending-lists")).json()).count).toBe(1);
    await page.getByLabel("当前 Workspace").selectOption(B);
    await expect(page.getByRole("button", { name: "查看 空间B独有.pdf", exact: true })).toBeVisible();
    await request.post(API + "/__test__/release-lists");
    // A browser fetch waits until the mock has sent every held response,
    // then two animation frames flush any queued React publication.
    await page.evaluate(async (api) => {
      await fetch(api + "/__test__/pending-lists");
      await new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
    }, API);
    await expect(page.locator(".paper-row")).toHaveCount(1);
    await expect(page.getByRole("button", { name: "查看 空间B独有.pdf", exact: true })).toBeVisible();
    await expect(page.getByText("共 1 篇 · 第 1 页")).toBeVisible();
    await expect(page.getByRole("button", { name: /查看 pagination-/ })).toHaveCount(0);
    await expect(page.locator(".detail-panel, pre")).toHaveCount(0);
    await page.screenshot({ path: info.outputPath("workspace-switch-after-recovery.png"), fullPage: true });
  } finally {
    await request.post(API + "/__test__/release-lists");
  }
});

test("pagination: refreshing a still-valid later page does not reset its position", async ({ page, request }) => {
  await seed(request, 25);
  await login(page);
  await next(page);
  await expect(page.getByText("共 25 篇 · 第 2 页")).toBeVisible();
  await seed(request, 21);
  await page.getByRole("button", { name: "刷新列表" }).click();
  await expect(page.getByText("共 21 篇 · 第 2 页")).toBeVisible();
  await expect(page.locator(".paper-row")).toHaveCount(10);
  await expect(page.getByRole("button", { name: "查看 pagination-11.pdf", exact: true })).toBeVisible();
});

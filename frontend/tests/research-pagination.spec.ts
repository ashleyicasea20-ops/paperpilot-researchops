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
  await page.goto("/library");
  await page.getByLabel("Email", { exact: true }).fill("owner@example.test");
  await page.getByLabel("Password", { exact: true }).fill("Synthetic-Only");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.locator(".r-paper").first()).toBeVisible();
}
async function next(page: Page) {
  await page.locator(".r-library-layout").getByRole("button", { name: "Next", exact: true }).click();
}
async function remove(page: Page, number: number) {
  await page.getByRole("button", { name: new RegExp("pagination-" + number + "[.]pdf") }).click();
  await page.getByRole("button", { name: "Delete document", exact: true }).click();
  await page.getByRole("button", { name: "Confirm", exact: true }).click();
}
test.beforeEach(async ({ request }) => { await request.post(API + "/__test__/reset"); });

test("formal pagination: delete the sole second-page item returns to ten remaining papers", async ({ page, request }, info) => {
  await seed(request, 11);
  await login(page);
  await next(page);
  await expect(page.locator(".r-paper")).toHaveCount(1);
  await expect(page.getByText("11 total · offset 10")).toBeVisible();
  const refreshed = page.waitForResponse((r) => new URL(r.url()).pathname === listPath && new URL(r.url()).searchParams.get("offset") === "10");
  await remove(page, 11);
  const payload = await (await refreshed).json();
  expect(payload.total).toBe(10);
  expect(payload.items).toEqual([]);
  await info.attach("out-of-range-api-response", { body: JSON.stringify(payload), contentType: "application/json" });
  await expect(page.locator(".r-paper")).toHaveCount(10);
  await expect(page.getByText("10 total · offset 0")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Your library is empty" })).toHaveCount(0);
  await page.getByRole("button", { name: "Refresh list" }).click();
  await expect(page.locator(".r-paper")).toHaveCount(10);
  await page.screenshot({ path: info.outputPath("recovered-after-delete.png"), fullPage: true });
});

test("formal pagination: external shrink refreshes to the last valid page rather than first", async ({ page, request }, info) => {
  await seed(request, 25);
  await login(page);
  await next(page);
  await expect(page.getByText("25 total · offset 10")).toBeVisible();
  await next(page);
  await expect(page.getByText("25 total · offset 20")).toBeVisible();
  await seed(request, 12);
  await page.getByRole("button", { name: "Refresh list" }).click();
  await expect(page.locator(".r-paper")).toHaveCount(2);
  await expect(page.getByText("12 total · offset 10")).toBeVisible();
  await expect(page.getByRole("button", { name: /pagination-11.pdf/ })).toBeVisible();
  await expect(page.locator(".r-library-layout").getByRole("button", { name: "Previous", exact: true })).toBeEnabled();
  await page.screenshot({ path: info.outputPath("recovered-after-external-shrink.png"), fullPage: true });
});

test("formal pagination: deleting the last workspace paper shows a truly empty library", async ({ page, request }, info) => {
  await seed(request, 1);
  await login(page);
  await remove(page, 1);
  await expect(page.getByRole("heading", { name: "Your library is empty" })).toBeVisible();
  await expect(page.locator(".r-paper")).toHaveCount(0);
  await expect(page.getByText("0 total · offset 0",{exact:true})).toBeVisible(); await expect(page.getByRole("button",{name:"Next",exact:true})).toBeDisabled();
  await page.getByRole("button", { name: "Refresh list" }).click();
  await expect(page.getByRole("heading", { name: "Your library is empty" })).toBeVisible();
  await page.screenshot({ path: info.outputPath("truly-empty-library.png"), fullPage: true });
});

test("formal pagination: switching workspace during controlled recovery rejects the old response", async ({ page, request }, info) => {
  await seed(request, 11);
  await login(page);
  await next(page);
  await expect(page.locator(".r-paper")).toHaveCount(1);
  await seed(request, 10);
  await request.post(API + "/__test__/settings", { data: { holdAOffsetZero: true } });
  try {
    await page.getByRole("button", { name: "Refresh list" }).click();
    await expect.poll(async () => (await (await request.get(API + "/__test__/pending-lists")).json()).count).toBe(1);
    await page.getByLabel("Workspace").selectOption(B);
    await expect(page.getByRole("button", { name: /空间B独有.pdf/ })).toBeVisible();
    await request.post(API + "/__test__/release-lists");
    // A browser fetch waits until the mock has sent every held response,
    // then two animation frames flush any queued React publication.
    await page.evaluate(async (api) => {
      await fetch(api + "/__test__/pending-lists");
      await new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
    }, API);
    await expect(page.locator(".r-paper")).toHaveCount(1);
    await expect(page.getByRole("button", { name: /空间B独有.pdf/ })).toBeVisible();
    await expect(page.getByText("1 total · offset 0")).toBeVisible();
    await expect(page.getByRole("button", { name: /pagination-/ })).toHaveCount(0);
    await expect(page.locator(".r-detail, pre")).toHaveCount(0);
    await page.screenshot({ path: info.outputPath("workspace-switch-after-recovery.png"), fullPage: true });
  } finally {
    await request.post(API + "/__test__/release-lists");
  }
});

test("formal pagination: refreshing a still-valid later page does not reset its position", async ({ page, request }) => {
  await seed(request, 25);
  await login(page);
  await next(page);
  await expect(page.getByText("25 total · offset 10")).toBeVisible();
  await seed(request, 21);
  await page.getByRole("button", { name: "Refresh list" }).click();
  await expect(page.getByText("21 total · offset 10")).toBeVisible();
  await expect(page.locator(".r-paper")).toHaveCount(10);
  await expect(page.getByRole("button", { name: /pagination-11.pdf/ })).toBeVisible();
});

test("formal pagination: recovery is bounded when the collection shrinks twice",async({page,request})=>{
 await seed(request,25);await login(page);await next(page);await expect(page.getByText("25 total \u00b7 offset 10",{exact:true})).toBeVisible();await next(page);await expect(page.getByText("25 total \u00b7 offset 20",{exact:true})).toBeVisible();
 let calls=0;await page.route("**/documents?limit=10&offset=*",route=>{calls++;const offset=Number(new URL(route.request().url()).searchParams.get("offset"));return route.fulfill({json:{items:[],total:calls===1?12:0,offset,limit:10,has_more:false}});});await page.getByRole("button",{name:"Refresh list",exact:true}).click();await expect(page.locator(".research-app").getByRole("alert")).toContainText("changed again during pagination recovery");expect(calls).toBe(2);
});

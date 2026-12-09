import { test, expect, type Page } from "@playwright/test";
const API = "http://127.0.0.1:8766";
async function login(page: Page, role = "owner") {
  await page.goto("/legacy-library");
  await page.getByLabel("邮箱", { exact: true }).fill(role + "@example.test");
  await page.getByLabel("密码", { exact: true }).fill("Synthetic-Only");
  await page.getByRole("button", { name: "登录工作台" }).click();
  await expect(page.getByRole("heading", { name: "文献工作台." })).toBeVisible();
  await expect(page.getByRole("button", { name: "查看 能源预测方法研究.pdf" })).toBeVisible();
}
test.beforeEach(async ({ request }) => { await request.post(API + "/__test__/reset"); });

test("login, upload, parse, physical blank page, download and confirmed deletion", async ({ page }, info) => {
  await login(page);
  await expect(page.getByText("隔离测试 API", { exact: false })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: info.outputPath("library.png"), fullPage: false });
  await page.locator("#pdf-upload").setInputFiles({ name: "new-paper.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-synthetic") });
  await expect(page.getByRole("heading", { name: "new-paper.pdf" })).toBeVisible();
  await page.getByRole("button", { name: "开始解析", exact: true }).click();
  await expect(page.getByText("解析完成，逐页文本已就绪。")).toBeVisible();
  await expect(page.getByText("第 1 页 / 共 3 页")).toBeVisible();
  await expect(page.locator("pre")).toContainText("<script>");
  expect(await page.evaluate(() => Boolean((window as Window & { __paperXss?: boolean }).__paperXss))).toBe(false);
  await page.getByRole("button", { name: "下一物理页" }).click();
  await expect(page.getByText("第 2 页 / 共 3 页")).toBeVisible();
  await expect(page.getByText("本页没有可提取文本，页码位置已保留。")).toBeVisible();
  await page.screenshot({ path: info.outputPath("blank-page.png"), fullPage: true });
  await page.getByRole("button", { name: "下一物理页" }).click();
  await expect(page.getByText("最后一物理页，页码没有前移。")).toBeVisible();
  const downloadEvent = page.waitForEvent("download");
  await page.getByRole("button", { name: "下载原 PDF" }).click();
  const download = await downloadEvent;
  expect(download.suggestedFilename()).toBe("new-paper.pdf");
  await page.getByRole("button", { name: "删除文献", exact: true }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.screenshot({ path: info.outputPath("delete-confirm.png"), fullPage: true });
  await expect(page.getByRole("button", { name: "取消", exact: true })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await expect(page.getByRole("heading", { name: "new-paper.pdf" })).toBeVisible();
  await page.getByRole("button", { name: "删除文献", exact: true }).click();
  await page.getByRole("button", { name: "确认删除", exact: true }).click();
  await expect(page.getByRole("button", { name: "查看 new-paper.pdf" })).toHaveCount(0);
});

test("roles and server-side rejection refresh cached permissions", async ({ page, request }) => {
  await login(page, "editor");
  await page.getByRole("button", { name: "查看 待解析模型比较.pdf" }).click();
  await expect(page.getByRole("button", { name: "开始解析", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "删除文献", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "退出登录" }).click();
  await login(page, "viewer");
  await expect(page.getByRole("button", { name: "上传 PDF" })).toHaveCount(0);
  await page.getByRole("button", { name: "查看 待解析模型比较.pdf" }).click();
  await expect(page.getByRole("button", { name: "开始解析", exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "下载原 PDF" })).toBeVisible();
  await page.getByRole("button", { name: "退出登录" }).click();
  await login(page);
  await page.getByRole("button", { name: "查看 待解析模型比较.pdf" }).click();
  await request.post(API + "/__test__/settings", { data: { forceRole: "viewer" } });
  await page.getByRole("button", { name: "开始解析", exact: true }).click();
  await expect(page.locator(".notice-error")).toContainText("当前权限不允许");
  await expect(page.getByRole("button", { name: "上传 PDF" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "开始解析", exact: true })).toHaveCount(0);
});

test("expiry, failed requests and upload errors never fall back to data", async ({ page, request }) => {
  await login(page);
  await page.locator("#pdf-upload").setInputFiles({ name: "duplicate.pdf", mimeType: "application/pdf", buffer: Buffer.from("pdf") });
  await expect(page.locator(".notice-error")).toContainText("已存在相同 PDF");
  await page.locator("#pdf-upload").setInputFiles({ name: "oversize.pdf", mimeType: "application/pdf", buffer: Buffer.from("pdf") });
  await expect(page.locator(".notice-error")).toContainText("超出服务限制");
  await request.post(API + "/__test__/settings", { data: { expire: true } });
  await page.getByRole("button", { name: "刷新列表" }).click();
  await expect(page.getByRole("heading", { name: "登录文献工作台" })).toBeVisible();
  await expect(page.getByText("登录已失效，请重新登录。")).toBeVisible();
  await request.post(API + "/__test__/reset");
  await request.post(API + "/__test__/settings", { data: { listError: 503 } });
  await page.getByLabel("邮箱", { exact: true }).fill("owner@example.test");
  await page.getByLabel("密码", { exact: true }).fill("Synthetic-Only");
  await page.getByRole("button", { name: "登录工作台" }).click();
  await expect(page.locator(".notice-error")).toContainText("服务暂不可用");
  await expect(page.getByRole("button", { name: "查看 能源预测方法研究.pdf" })).toHaveCount(0);
});

test("workspace switch cancels late results and clears details and page text", async ({ page, request }) => {
  await login(page);
  await page.getByRole("button", { name: "查看 能源预测方法研究.pdf" }).click();
  await expect(page.locator("pre")).toContainText("第一物理页");
  await request.post(API + "/__test__/settings", { data: { delayA: 700 } });
  await page.getByRole("button", { name: "刷新列表" }).click();
  await page.getByLabel("当前 Workspace").selectOption("22222222-2222-4222-8222-222222222222");
  await expect(page.getByRole("button", { name: "查看 空间B独有.pdf" })).toBeVisible();
  await page.waitForTimeout(1000);
  await expect(page.getByRole("button", { name: "查看 能源预测方法研究.pdf" })).toHaveCount(0);
  await expect(page.locator("pre")).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "能源预测方法研究.pdf" })).toHaveCount(0);
});

test("no text, failure retry, safe filename rendering and memory-only session", async ({ page }) => {
  await login(page);
  await page.getByRole("button", { name: "查看 扫描草稿.pdf" }).click();
  await expect(page.getByText("未发现可提取文字，可能需要 OCR。", { exact: false })).toBeVisible();
  await page.getByRole("button", { name: "查看 损坏实验笔记.pdf" }).click();
  await page.getByRole("button", { name: "重试解析", exact: true }).click();
  await expect(page.getByText("解析完成，逐页文本已就绪。")).toBeVisible();
  const unsafe = "<img src=x onerror=alert(1)>.pdf";
  await page.locator("#pdf-upload").setInputFiles({ name: unsafe, mimeType: "application/pdf", buffer: Buffer.from("pdf") });
  await expect(page.getByRole("heading", { name: unsafe })).toBeVisible();
  await expect(page.locator(".detail-panel img")).toHaveCount(0);
  expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain("mock-owner");
  const urls: string[] = [];
  page.on("request", (r) => urls.push(r.url()));
  await page.getByRole("button", { name: "刷新列表" }).click();
  await expect(page.getByRole("button", { name: "查看 " + unsafe })).toBeVisible();
  expect(urls.every((u) => !u.includes("mock-owner") && !u.includes("Synthetic-Only"))).toBe(true);
  await page.reload();
  await expect(page.getByRole("heading", { name: "登录文献工作台" })).toBeVisible();
  await expect(page.locator(".paper-row")).toHaveCount(0);
});

test("create workspace, empty state, keyboard confirmation and responsive bounds", async ({ page, request }, info) => {
  await request.post(API + "/__test__/settings", { data: { empty: true } });
  await page.goto("/legacy-library");
  await page.getByLabel("邮箱", { exact: true }).fill("owner@example.test");
  await page.getByLabel("密码", { exact: true }).fill("Synthetic-Only");
  await page.getByRole("button", { name: "登录工作台" }).click();
  await expect(page.getByRole("heading", { name: "为你的研究创建一个空间" })).toBeVisible();
  await page.getByLabel("创建 Workspace", { exact: true }).fill("新合成研究");
  await page.getByRole("button", { name: "创建空间", exact: true }).click();
  await expect(page.getByRole("heading", { name: "这里还没有文献" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: info.outputPath("empty-workspace.png"), fullPage: true });
});

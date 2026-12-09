import { test, expect } from "@playwright/test";
test("P2-01 production legacy endpoint cannot serve the independent library",async({page})=>{
 const raw=await page.request.get("/legacy-library",{maxRedirects:0});expect(raw.status()).toBe(307);expect(raw.headers().location).toBe("/library");
 await page.goto("/legacy-library");await expect(page).toHaveURL(/\/library$/);await expect(page.locator(".library-app, .workspace-shell, .auth-layout")).toHaveCount(0);await expect(page.getByRole("button",{name:"\u767b\u5f55\u5de5\u4f5c\u53f0",exact:true})).toHaveCount(0);await expect(page.getByText("ISOLATED MOCK API",{exact:false})).toHaveCount(0);
});
test("P2-01 production logout and cached navigation do not expose an old session",async({page})=>{
 await page.request.post("http://127.0.0.1:8766/__test__/reset");await page.request.post("http://127.0.0.1:8766/__test__/research-mode");
 await page.route("http://localhost:8000/**",async route=>{const response=await route.fetch({url:route.request().url().replace("http://localhost:8000","http://127.0.0.1:8766")});await route.fulfill({response});});
 await page.goto("/library");await page.getByLabel("Email",{exact:true}).fill("owner@example.test");await page.getByLabel("Password",{exact:true}).fill("Synthetic-Only-Password");await page.getByRole("button",{name:"Sign in",exact:true}).click();await page.getByRole("button",{name:/Solar forecasting methods.pdf/}).click();await expect(page.getByLabel("Document details",{exact:true})).toBeVisible();await page.getByRole("button",{name:"Sign out",exact:true}).click();await expect(page.getByRole("heading",{name:"Welcome back",exact:true})).toBeVisible();
 await page.goto("/legacy-library");await expect(page).toHaveURL(/\/library$/);await expect(page.locator(".r-paper, .paper-row, .r-detail, .detail-panel")).toHaveCount(0);await page.goBack();await expect(page.getByRole("heading",{name:"Welcome back",exact:true})).toBeVisible();await expect(page.locator(".r-paper, .paper-row, .r-detail, .detail-panel")).toHaveCount(0);
});

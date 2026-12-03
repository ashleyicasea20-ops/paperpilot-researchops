import { test, expect } from "@playwright/test";
import { ApiClient } from "../src/app/lib/library-api";

test("scope disposal rejects a slow result even when transport ignores abort", async () => {
  let finish!: (r: Response) => void;
  const transport = (() => new Promise<Response>((resolve) => { finish = resolve; })) as typeof fetch;
  const api = new ApiClient("synthetic-token", () => {}, transport);
  const promise = api.json("/api/v1/workspaces");
  api.dispose(); api.activate();
  finish(new Response(JSON.stringify({ old: true }), { status: 200 }));
  await expect(promise).rejects.toMatchObject({ name: "AbortError" });
});
test("disposed unauthorized response cannot expire the next account", async () => {
  let finish!: (r: Response) => void;
  let expirations = 0;
  const transport = (() => new Promise<Response>((resolve) => { finish = resolve; })) as typeof fetch;
  const api = new ApiClient("old-token", () => expirations++, transport);
  const promise = api.json("/api/v1/workspaces");
  api.dispose();
  finish(new Response("{}", { status: 401 }));
  await expect(promise).rejects.toMatchObject({ name: "AbortError" });
  expect(expirations).toBe(0);
});

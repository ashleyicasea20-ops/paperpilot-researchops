import { test, expect } from "@playwright/test";

test("API defaults to same-origin without a public build address", async () => {
  const previous = process.env.NEXT_PUBLIC_API_BASE_URL;
  delete process.env.NEXT_PUBLIC_API_BASE_URL;
  try {
    const source = await import("node:fs/promises").then(fs => fs.readFile("src/app/lib/library-api.ts", "utf8"));
    const ts = await import("typescript");
    const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
    const loadedModule = { exports: {} as Record<string, unknown> };
    new Function("module", "exports", "process", compiled)(loadedModule, loadedModule.exports, process);
    expect(loadedModule.exports.apiBase).toBe("");
    const calls: { url: string; authorization: string | null }[] = [];
    const Client = loadedModule.exports.ApiClient as new (token: string, unauthorized: () => void, transport: typeof fetch) => { json: (path: string) => Promise<unknown> };
    const client = new Client("synthetic-unit-token", () => {}, async (url, init) => {
      calls.push({ url: String(url), authorization: new Headers(init?.headers).get("Authorization") });
      return new Response(JSON.stringify({ status: "ok" }), { headers: { "Content-Type": "application/json" } });
    });
    await expect(client.json("/api/v1/health")).resolves.toEqual({ status: "ok" });
    expect(calls).toEqual([{ url: "/api/v1/health", authorization: "Bearer synthetic-unit-token" }]);
  } finally {
    if (previous === undefined) delete process.env.NEXT_PUBLIC_API_BASE_URL;
    else process.env.NEXT_PUBLIC_API_BASE_URL = previous;
  }
});

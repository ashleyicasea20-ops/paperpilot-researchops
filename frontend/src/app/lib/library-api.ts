export type Role = "owner" | "admin" | "editor" | "viewer";
export type User = { id: string; email: string; is_active: boolean };
export type Workspace = { id: string; name: string; effective_role: Role };
export type Status = "pending" | "processing" | "ready" | "failed";
export type Paper = { id: string; workspace_id: string; original_filename: string; file_size: number; created_at: string; status: Status };
export type Detail = Paper & { page_count: number | null; has_text: boolean | null; parser_version: string | null; error_code: string | null; text_outcome: string; ocr_recommended: boolean };
export type PageResult = { status: Status; pages: { page_number: number; text: string }[]; next_page: number | null; page_count: number | null };
export type PaperList = { items: Paper[]; total: number; offset: number; limit: number; has_more: boolean };
export const testApi = process.env.NEXT_PUBLIC_TEST_MODE === "mock";
// Empty means same-origin /api; NEXT_PUBLIC values are fixed during the build.
export const apiBase = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "").replace(/\/+$/, "");
export const canWrite = (role: Role) => ["owner", "admin", "editor"].includes(role);
export const canDelete = (role: Role) => ["owner", "admin"].includes(role);

export class ApiError extends Error {
  constructor(public status: number, public detail = "") { super("API request failed"); }
}
export function messageFor(error: unknown): string {
  if (!(error instanceof ApiError)) return "无法连接 API，请检查服务配置后重试。";
  if (error.status === 401) return "登录已失效，请重新登录。";
  if (error.status === 403) return "当前权限不允许此操作，角色可能已变更。";
  if (error.status === 404) return "对象不存在或已无法访问，请刷新列表。";
  if (error.status === 409) return error.detail.includes("already exists") ? "此空间已存在相同 PDF，请查看已有文献。" : "文献正在使用或处理中，请稍后刷新重试。";
  if (error.status === 413) return "文件或请求超出服务限制，请选择较小的 PDF。";
  if (error.status === 415) return "PDF 无效、已加密或不受支持，请检查原文件。";
  if (error.status === 422) return "输入无效，请检查文件和表单内容。";
  if (error.status === 408 || error.detail.includes("commit outcome is unknown")) return "操作结果尚未确认，请刷新状态确认后再重试。";
  if (error.status === 503) return "服务暂不可用，记录已保留，请稍后重试。";
  return "请求失败，请刷新状态后重试。";
}
export const isAbort = (error: unknown) => error instanceof DOMException && error.name === "AbortError";
type Options = RequestInit & { timeoutMs?: number };

/** One memory-only user/workspace scope. No persistent cache or token URL. */
export class ApiClient {
  active = true;
  private generation = 0;
  private controllers = new Set<AbortController>();
  constructor(private token = "", private unauthorized: () => void = () => {}, private transport: typeof fetch = (...args) => fetch(...args)) {}
  setUnauthorized(handler: () => void) { this.unauthorized = handler; }
  activate() { this.generation++; this.active = true; }
  dispose() { this.active = false; this.generation++; for (const c of this.controllers) c.abort(); this.controllers.clear(); }
  private current(generation: number) {
    if (!this.active || generation !== this.generation) throw new DOMException("Scope changed", "AbortError");
  }
  private async run<T>(path: string, options: Options, read: (r: Response) => Promise<T>): Promise<T> {
    const generation = this.generation;
    this.current(generation);
    const controller = new AbortController();
    this.controllers.add(controller);
    const { signal, timeoutMs = 30000, ...init } = options;
    const abort = () => controller.abort();
    signal?.addEventListener("abort", abort, { once: true });
    if (signal?.aborted) controller.abort();
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs);
    try {
      const headers = new Headers(init.headers);
      headers.set("Accept", "application/json");
      if (this.token) headers.set("Authorization", "Bearer " + this.token);
      const response = await this.transport(apiBase + path, { ...init, headers, signal: controller.signal, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer" });
      this.current(generation);
      if (signal?.aborted) throw new DOMException("Request changed", "AbortError");
      if (!response.ok) {
        let detail = "";
        try { const body = await response.json(); if (typeof body.detail === "string") detail = body.detail; } catch {}
        this.current(generation);
        if (signal?.aborted) throw new DOMException("Request changed", "AbortError");
        if (response.status === 401) this.unauthorized();
        throw new ApiError(response.status, detail);
      }
      const value = await read(response);
      this.current(generation);
      if (signal?.aborted) throw new DOMException("Request changed", "AbortError");
      return value;
    } catch (error) {
      this.current(generation);
      if (timedOut) throw new ApiError(408);
      throw error;
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", abort);
      this.controllers.delete(controller);
    }
  }
  json<T>(path: string, options: Options = {}): Promise<T> {
    return this.run(path, options, async (r) => {
      if (r.status === 204) return undefined as T;
      try { return await r.json() as T; } catch { throw new ApiError(502); }
    });
  }
  blob(path: string, options: Options = {}): Promise<Blob> {
    return this.run(path, { timeoutMs: 120000, ...options }, async (r) => {
      if (!r.headers.get("content-type")?.startsWith("application/pdf")) throw new ApiError(502);
      return r.blob();
    });
  }
}

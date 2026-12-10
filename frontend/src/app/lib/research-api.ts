import { ApiError, type Paper, type Role } from "./library-api";
export type Member = { user_id: string; role: Role; joined_at: string | null };
export type PageList<T> = { items: T[]; total: number; offset: number; limit: number };
export type ChunkPage = { document_id: string; result_version: string; chunk_count: number; next_offset: number | null; chunks: { id: string; page_number: number; text: string; start_offset: number; end_offset: number }[] };
export type Embedding = { status: string; generation_enabled: boolean; usable_for_configured_space: boolean; embedding_count: number | null; chunk_count: number | null; embedding_result_version: string | null };
export type Hit = { document_id: string; chunk_id: string; ordinal: number; page_number: number; text: string; start_offset: number; end_offset: number; truncated: boolean; chunk_result_version: string; embedding_result_version: string; cosine_distance: number };
export type Citation = Hit & { citation_id: string };
export type Answer = { status: "answered" | "insufficient_evidence"; answer: string; citations: Citation[] };
export const docPath = (workspace: string, id?: string) => `/api/v1/workspaces/${workspace}/documents${id ? "/" + id : ""}`;
export function researchError(error: unknown): string {
  if (!(error instanceof ApiError)) return "Could not reach the API. Check your connection and try again.";
  const admissionMessages:Record<string,string>={registration_closed:"Registration is closed. Existing accounts can sign in.",invitation_invalid:"The invitation is invalid, expired, revoked or exhausted.",models_disabled:"Model operations are disabled. Your library remains accessible.",user_quota_exhausted:"Your model quota is exhausted. Check the UTC reset time.",global_budget_exhausted:"The model service budget is exhausted. No new provider attempt was sent.",admission_unavailable:"Quota service unavailable. No automatic retry was made.",demo_expired:"Demo access has expired or been revoked."};
  if(admissionMessages[error.detail])return admissionMessages[error.detail];
  const messages: Record<number, string> = { 401: "Your session has expired. Sign in again.", 403: "Your current role does not permit this action. Refresh permissions.", 404: "This resource no longer exists or is outside your access.", 409: "The source, version or operation state changed. Refresh before trying again.", 413: "The file, selected scope or request exceeds the service limit.", 415: "This PDF is invalid, encrypted or unsupported.", 422: "The input was rejected. Check the form values.", 429: "The service is busy or rate limited. Submit again only when ready.", 502: "The model service returned an invalid response. No answer was published.", 503: "This service is unavailable or not configured. No automatic retry was made.", 504: "The model request timed out. Check state before submitting again.", 408: "The waiting deadline expired. The server may still be working; refresh state before retrying." };
  if (error.status === 409 && error.detail.toLowerCase().includes("email")) return "An account with this email already exists. Sign in instead.";
  return error.status === 409 && error.detail.includes("already exists") ? "This resource already exists in the workspace." : messages[error.status] || "The request failed. Refresh state before trying again.";
}
export function validateResearch(text: string, topK: number, ids: string[] | null): string {
  if (!text.trim() || text.includes("\0") || new TextEncoder().encode(text).length > 2048 || /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u.test(text)) return "Enter a nonempty question of at most 2048 UTF-8 bytes.";
  if (!Number.isInteger(topK) || topK < 1 || topK > 20) return "Top-K must be an integer from 1 to 20.";
  if (ids !== null && ids.length > 32) return "Select at most 32 documents.";
  return "";
}
export function safeAnswer(value: Answer): Answer {
  if (!value || !["answered", "insufficient_evidence"].includes(value.status) || typeof value.answer !== "string" || !Array.isArray(value.citations) || value.citations.length > 20) throw new ApiError(502);
  const ids = new Set<string>();
  for (const c of value.citations) {
    if (!/^S[1-9][0-9]*$/.test(c.citation_id) || ids.has(c.citation_id) || !/^[0-9a-f-]{36}$/i.test(c.document_id) || !/^[0-9a-f-]{36}$/i.test(c.chunk_id) || !Number.isInteger(c.page_number) || c.page_number < 1 || typeof c.text !== "string" || !Number.isInteger(c.start_offset) || !Number.isInteger(c.end_offset) || c.start_offset < 0 || c.end_offset < c.start_offset) throw new ApiError(502);
    ids.add(c.citation_id);
  }
  // Presentation guard only; production server owns authority and citation validation.
  const inline = [...value.answer.matchAll(/\[(S[1-9][0-9]*)\]/g)].map(m => m[1]);
  const remainder = value.answer.replace(/\[S[1-9][0-9]*\]/g, "");
  if (/[\[\]]/.test(remainder) || inline.some(id => !ids.has(id)) || [...ids].some(id => !inline.includes(id)) || (value.status === "answered" && !ids.size) || (value.status === "insufficient_evidence" && ids.size)) throw new ApiError(502);
  return value;
}
export const paperName = (papers: Paper[], id: string) => papers.find(p => p.id === id)?.original_filename || `Document ${id}`;

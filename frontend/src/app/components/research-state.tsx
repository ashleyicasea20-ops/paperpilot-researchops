"use client";
import { createContext, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, useCallback, type ReactNode } from "react";
import { usePathname } from "next/navigation";
import { ApiClient, ApiError, isAbort, type User, type Workspace } from "../lib/library-api";
import { researchError, type PageList } from "../lib/research-api";
export type Session = { token: string; user: User; key: string; expiresAt: number };
type State = { activePath: string; session: Session | null; accept: (s: Session) => void; logout: () => void; message: string; spaces: Workspace[]; total: number; selected: string; select: (id: string) => void; created: (workspace: Workspace) => void; moreLoading: boolean; api: ApiClient; authApi: ApiClient; refresh: () => void; more: () => Promise<void>; loading: boolean; error: string };
function clearDocumentLink() {
  if (typeof window === "undefined") return;
  const url = new URL(window.location.href);
  if (!url.searchParams.has("document")) return;
  url.searchParams.delete("document"); url.searchParams.delete("workspace");
  window.history.replaceState(null, "", url.pathname + url.search + url.hash);
}
const Context = createContext<State | null>(null);
export function ResearchProvider({ children }: { children: ReactNode }) {
  const activePath = usePathname();
  const [session, setSession] = useState<Session | null>(null);
  const current = useRef<Session | null>(null), scope = useRef<ApiClient | null>(null), authScope = useRef<ApiClient | null>(null);
  const [message, setMessage] = useState("");
  const [spaces, setSpaces] = useState<Workspace[]>([]), [total, setTotal] = useState(0), [selected, setSelected] = useState("");
  const [loading, setLoading] = useState(false), [error, setError] = useState(""), [revision, setRevision] = useState(0);
  const selectedRef = useRef(""), listEpoch = useRef(0), nextOffset = useRef(0);
  const pageRequest = useRef<AbortController | null>(null), pageLock = useRef<object | null>(null);
  const [moreLoading, setMoreLoading] = useState(false);
  const invalidateList = useCallback(() => { listEpoch.current++; pageRequest.current?.abort(); pageLock.current = null; setMoreLoading(false); }, []);
  const choose = useCallback((id: string) => {
    if (selectedRef.current === id) return;
    if (selectedRef.current) clearDocumentLink();
    scope.current?.dispose(); selectedRef.current = id; setSelected(id);
  }, []);
  const clear = useCallback((message: string) => {
    invalidateList(); clearDocumentLink(); selectedRef.current = ""; scope.current?.dispose(); authScope.current?.dispose(); current.current = null;
    setSession(null); setSpaces([]); setTotal(0); setSelected(""); setMessage(message); setError(""); setLoading(false);
  }, [invalidateList]);
  const expire = useCallback((key: string | undefined) => { if (current.current?.key === key && key) clear("Your session expired. Sign in again."); }, [clear]);
  const authApi = useMemo(() => new ApiClient(session?.token), [session]);
  const api = useMemo(() => { void selected; return new ApiClient(session?.token); }, [session, selected]);
  useLayoutEffect(() => { authScope.current = authApi; authApi.setUnauthorized(() => expire(session?.key)); authApi.activate(); return () => authApi.dispose(); }, [authApi, expire, session]);
  useLayoutEffect(() => { scope.current = api; api.setUnauthorized(() => expire(session?.key)); api.activate(); return () => api.dispose(); }, [api, expire, session]);
  useEffect(() => {
    if (!session) return;
    const timer = setTimeout(() => expire(session.key), Math.max(0, session.expiresAt - Date.now()));
    return () => clearTimeout(timer);
  }, [session, expire]);
  useEffect(() => {
    if (!session) return;
    const c = new AbortController(), epoch = ++listEpoch.current;
    const valid = () => !c.signal.aborted && authApi.active && epoch === listEpoch.current;
    void (async () => {
      try {
        const data = await authApi.json<PageList<Workspace>>("/api/v1/workspaces?limit=100&offset=0", { signal: c.signal });
        if (!valid()) return;
        const id = selectedRef.current;
        let preserved: Workspace | undefined;
        let inaccessible = false;
        if (id && !data.items.some(w => w.id === id)) {
          try { preserved = await authApi.json<Workspace>(`/api/v1/workspaces/${id}`, { signal: c.signal }); }
          catch (e) {
            if (e instanceof ApiError && [403, 404].includes(e.status)) inaccessible = true;
            else throw e; // A transient failure must not silently select another workspace.
          }
        }
        if (!valid() || id !== selectedRef.current) return;
        nextOffset.current = data.offset + data.items.length;
        setSpaces(preserved ? [...data.items, preserved] : data.items); setTotal(data.total);
        if (!id || inaccessible) choose(data.items[0]?.id || "");
        setError("");
      } catch (e) { if (valid() && !isAbort(e)) setError(researchError(e)); }
      finally { if (valid()) setLoading(false); }
    })();
    return () => c.abort();
  }, [session, authApi, revision, choose]);
  function accept(s: Session) { invalidateList(); scope.current?.dispose(); authScope.current?.dispose(); current.current = s; selectedRef.current = ""; nextOffset.current = 0; setSession(s); setSpaces([]); setSelected(""); setLoading(true); setMessage(""); }
  function select(id: string) { choose(id); }
  function refresh() { invalidateList(); setLoading(true); setRevision(n => n + 1); }
  function created(workspace: Workspace) { setSpaces(old => [...old.filter(w => w.id !== workspace.id), workspace]); choose(workspace.id); refresh(); }
  async function more() {
    if (pageLock.current || loading) return;
    const lock = {}, epoch = listEpoch.current, offset = nextOffset.current, c = new AbortController();
    pageLock.current = lock; pageRequest.current = c; setMoreLoading(true);
    const valid = () => pageLock.current === lock && listEpoch.current === epoch && authApi.active && !c.signal.aborted;
    try {
      const data = await authApi.json<PageList<Workspace>>(`/api/v1/workspaces?limit=100&offset=${offset}`, { signal: c.signal });
      if (!valid()) return;
      nextOffset.current = data.offset + data.items.length;
      setSpaces(old => [...old, ...data.items.filter(x => !old.some(w => w.id === x.id))]); setTotal(data.total); setError("");
    } catch (e) { if (valid() && !isAbort(e)) setError(researchError(e)); }
    finally { if (valid()) { pageLock.current = null; setMoreLoading(false); } }
  }
  return <Context.Provider value={{ activePath, session, accept, logout: () => clear("Signed out. Your temporary research data has been cleared."), message, spaces, total, selected, select, created, moreLoading, api, authApi, refresh, more, loading, error }}>{children}</Context.Provider>;
}
export function useResearch() { const value = useContext(Context); if (!value) throw new Error("ResearchProvider missing"); return value; }
export function useResource<T>(api: ApiClient, path: string | null) {
  const [data, setData] = useState<T | null>(null), [error, setError] = useState("");
  const [failure, setFailure] = useState<unknown>(null);
  const [revision, setRevision] = useState(0), [loading, setLoading] = useState(true), [loadedPath, setLoadedPath] = useState<string | null>(null);
  useEffect(() => {
    if (!path) return;
    const c = new AbortController();
    api.json<T>(path, { signal: c.signal }).then(x => { setData(x); setLoadedPath(path); setError(""); setFailure(null); }).catch(e => { if (!isAbort(e)) { setData(null); setLoadedPath(path); setError(researchError(e)); setFailure(e); } }).finally(() => { if (!c.signal.aborted && api.active) setLoading(false); });
    return () => c.abort();
  }, [api, path, revision]);
  return { failure: loadedPath === path ? failure : null, data: loadedPath === path ? data : null, error: loadedPath === path ? error : "", loading: loadedPath !== path || loading, reload: () => { setLoading(true); setData(null); setRevision(n => n + 1); } };
}
export function useTask() {
  const active = useRef(true), counter = useRef({n: 0}), controller = useRef<AbortController | null>(null), locked = useRef(false);
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  useEffect(() => { active.current = true; return () => { active.current = false; counter.current = {n: 0}; controller.current?.abort(); locked.current = false; }; }, []);
  async function run<T>(operation: (signal: AbortSignal) => Promise<T>, done?: (value: T) => void) {
    if (locked.current) return;
    locked.current = true; const epoch = counter.current; const id = ++epoch.n; const c = new AbortController(); controller.current = c; setBusy(true); setError("");
    try { const value = await operation(c.signal); if (active.current && epoch === counter.current && id === epoch.n && !c.signal.aborted) done?.(value); }
    catch (e) { if (active.current && epoch === counter.current && id === epoch.n && !isAbort(e)) setError(researchError(e)); }
    finally { if (active.current && epoch === counter.current && id === epoch.n) { window.dispatchEvent(new Event("paperpilot-quota-refresh")); setBusy(false); locked.current = false; } }
  }
  function cancel() { counter.current = {n: 0}; controller.current?.abort(); locked.current = false; setBusy(false); setError(""); }
  return { run, busy, error, cancel, setError };
}

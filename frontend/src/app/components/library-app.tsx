"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { ApiClient, ApiError, canDelete, canWrite, isAbort, messageFor, testApi,
  type Detail, type PageResult, type Paper, type PaperList, type User, type Workspace } from "@/app/lib/library-api";

type Session = { token: string; user: User; key: string; expiresAt: number };
const labels = { pending: "待解析", processing: "解析中", ready: "已就绪", failed: "解析失败" };
const roles = { owner: "所有者", admin: "管理员", editor: "编辑者", viewer: "只读成员" };
const formatSize = (n: number) => n < 1048576 ? (n / 1024).toFixed(1) + " KB" : (n / 1048576).toFixed(1) + " MB";
const formatDate = (value: string) => new Date(value).toLocaleDateString("zh-CN");
const pathFor = (wid: string, did?: string) => "/api/v1/workspaces/" + wid + "/documents" + (did ? "/" + did : "");
function useApi(token: string, expire: () => void) {
  const [api] = useState(() => new ApiClient(token, expire));
  useEffect(() => { api.activate(); return () => api.dispose(); }, [api]);
  return api;
}
function Brand() { return <div className="brand"><span className="brand-mark">PP</span><div><strong>PaperPilot</strong><small>RESEARCHOPS</small></div></div>; }
function StatusBadge({ status }: { status: Paper["status"] }) { return <span className={"status status-" + status}><i />{labels[status]}</span>; }
function Notice({ text, error = false }: { text: string; error?: boolean }) {
  return text ? <div className={"notice " + (error ? "notice-error" : "")} role={error ? "alert" : "status"}>{text}</div> : null;
}

export function LibraryApp() {
  const [session, setSession] = useState<Session | null>(null);
  const [loginMessage, setLoginMessage] = useState("");
  const expire = useCallback((key: string) => {
    setSession((current) => current?.key === key ? null : current);
    setLoginMessage("登录已失效，请重新登录。");
  }, []);
  useEffect(() => {
    if (!session) return;
    const timer = setTimeout(() => expire(session.key), Math.max(0, session.expiresAt - Date.now()));
    return () => clearTimeout(timer);
  }, [session, expire]);
  const logout = () => { setSession(null); setLoginMessage("已安全退出。"); };
  return <><a className="skip-link" href="#library-main">跳至主要内容</a>
    {testApi && <div className="test-banner">隔离测试 API · 仅合成数据 · 非真实业务环境</div>}
    {session ? <WorkspaceShell key={session.key} session={session} expire={() => expire(session.key)} logout={logout} /> :
      <Login key="login" message={loginMessage} onLogin={(value) => { setLoginMessage(""); setSession(value); }} />}
  </>;
}

function Login({ message, onLogin }: { message: string; onLogin: (s: Session) => void }) {
  const api = useApi("", () => {});
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError("");
    const secret = password; setPassword("");
    try {
      const token = await api.json<{ access_token: string; expires_in: number }>("/api/v1/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email, password: secret }) });
      if (typeof token.access_token !== "string" || !Number.isFinite(token.expires_in) || token.expires_in <= 0) throw new ApiError(502);
      const identity = new ApiClient(token.access_token);
      let user: User;
      try { user = await identity.json<User>("/api/v1/auth/me"); } finally { identity.dispose(); }
      if (!api.active) return;
      if (!user.is_active) throw new ApiError(401);
      onLogin({ token: token.access_token, user, key: crypto.randomUUID(), expiresAt: Date.now() + Math.min(token.expires_in, 3600) * 1000 });
    } catch (e) { if (!isAbort(e)) setError(e instanceof ApiError && e.status === 401 ? "邮箱或密码不正确，或账号已停用。" : messageFor(e)); }
    finally { if (api.active) setBusy(false); }
  }
  return <main id="library-main" className="login-shell"><section className="login-story"><Brand /><div>
    <p className="eyebrow">YOUR RESEARCH, IN CONTEXT</p><h1>让每一页，<br /><em>都有出处。</em></h1>
    <p className="story-copy">从原始 PDF 到可追踪的逐页文本。<br />把文献整理好，让研究继续向前。</p>
    <div className="story-lines"><span>01&nbsp; 收集原始文献</span><span>02&nbsp; 保留物理页码</span><span>03&nbsp; 回到可信出处</span></div>
  </div><small>Built for rigorous, reproducible research.</small></section>
  <section className="login-form-panel"><form onSubmit={submit} className="login-card">
    <p className="eyebrow">WELCOME BACK</p><h2>登录文献工作台</h2><p className="muted">使用已有 PaperPilot 账号继续。</p>
    <Notice text={message} /><Notice text={error} error />
    <label htmlFor="email">邮箱</label><input id="email" type="email" autoComplete="username" required maxLength={320} value={email} onChange={(e) => setEmail(e.target.value)} />
    <label htmlFor="password">密码</label><input id="password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
    <button className="primary" disabled={busy}>{busy ? "正在登录…" : "登录工作台 →"}</button>
    <p className="small muted">会话仅保存在内存中，刷新页面后需要重新登录。<br />请先由现有注册流程准备账号。</p>
    <a className="text-link" href="/status">查看 API 连接状态</a>
  </form></section></main>;
}

function WorkspaceShell({ session, expire, logout }: { session: Session; expire: () => void; logout: () => void }) {
  const api = useApi(session.token, expire);
  const [items, setItems] = useState<Workspace[]>([]);
  const [total, setTotal] = useState(0);
  const [selected, setSelected] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [name, setName] = useState("");
  const [creating, setCreating] = useState(false);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const c = new AbortController();
    api.json<{ items: Workspace[]; total: number }>("/api/v1/workspaces?limit=100&offset=0", { signal: c.signal })
      .then((data) => { setItems(data.items); setTotal(data.total); setSelected((id) => data.items.some((w) => w.id === id) ? id : data.items[0]?.id || ""); setError(""); })
      .catch((e) => { if (!isAbort(e)) setError(messageFor(e)); }).finally(() => { if (!c.signal.aborted && api.active) setLoading(false); });
    return () => c.abort();
  }, [api, revision]);
  async function create(event: FormEvent) {
    event.preventDefault(); setCreating(true); setError("");
    try {
      const value = await api.json<Workspace>("/api/v1/workspaces", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }) });
      setItems((old) => [...old, value]); setTotal((n) => n + 1); setSelected(value.id); setName("");
    } catch (e) { if (!isAbort(e)) setError(messageFor(e)); }
    finally { if (api.active) setCreating(false); }
  }
  async function more() {
    try { const data = await api.json<{ items: Workspace[] }>("/api/v1/workspaces?limit=100&offset=" + items.length); setItems((old) => [...old, ...data.items]); }
    catch (e) { if (!isAbort(e)) setError(messageFor(e)); }
  }
  const refreshRole = useCallback(async (id: string) => {
    try { const current = await api.json<Workspace>("/api/v1/workspaces/" + id); setItems((old) => old.map((w) => w.id === id ? current : w)); }
    catch (e) {
      if (e instanceof ApiError && e.status === 404) { setItems((old) => old.filter((w) => w.id !== id)); setSelected((old) => old === id ? "" : old); }
    }
  }, [api]);
  const workspace = items.find((w) => w.id === selected);
  const refreshCurrentRole = useCallback(() => { if (selected) void refreshRole(selected); }, [refreshRole, selected]);
  return <div className="workspace-shell"><aside className="sidebar"><Brand /><div className="space-navigation">
    <label htmlFor="workspace">当前 Workspace</label><select id="workspace" value={selected} onChange={(e) => setSelected(e.target.value)} disabled={loading}>
      <option value="">选择 Workspace</option>{items.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}</select>
    {items.length < total && <button className="quiet" onClick={more}>加载更多空间</button>}
    <div className="nav-active"><span>▤</span> 文献库 <small>LIBRARY</small></div>
    <form onSubmit={create} className="create-space"><label htmlFor="workspace-name">创建 Workspace</label><div className="inline-input"><input id="workspace-name" required maxLength={150} value={name} onChange={(e) => setName(e.target.value)} placeholder="研究课题名称" /><button type="submit" disabled={creating} aria-label="创建空间">{creating ? "…" : "+"}</button></div></form>
    <Notice text={error} error />{error && <button className="quiet" onClick={() => { setLoading(true); setRevision((n) => n + 1); }}>重新加载空间</button>}
  </div><div className="account"><span className="avatar">{session.user.email[0]?.toUpperCase()}</span><div><strong title={session.user.email}>{session.user.email}</strong><button onClick={logout}>退出登录</button></div></div></aside>
    <main id="library-main" className="work-area">{loading ? <div className="empty">正在加载 Workspace…</div> : workspace ?
      <WorkspaceLibrary key={session.user.id + ":" + workspace.id} session={session} workspace={workspace} expire={expire} refreshRole={refreshCurrentRole} /> :
      <div className="empty welcome-empty"><span className="empty-icon">▤</span><h1>为你的研究创建一个空间</h1><p>从左侧创建 Workspace，然后上传第一篇 PDF。</p></div>}</main>
  </div>;
}

function WorkspaceLibrary({ session, workspace, expire, refreshRole }: { session: Session; workspace: Workspace; expire: () => void; refreshRole: () => void }) {
  const api = useApi(session.token, expire);
  const [list, setList] = useState<PaperList | null>(null);
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const uploadRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const c = new AbortController();
    let recovering = false;
    api.json<PaperList>(pathFor(workspace.id) + "?limit=10&offset=" + offset, { signal: c.signal })
      .then((data) => {
        const lastOffset = Math.max(0, Math.floor((data.total - 1) / 10) * 10);
        if (offset > lastOffset) {
          recovering = true;
          setLoading(true); setList(null); setError("");
          setOffset(lastOffset);
          return;
        }
        setList(data); setError("");
      })
      .catch((e) => { if (!isAbort(e)) { setError(messageFor(e)); if (e instanceof ApiError && e.status === 403) refreshRole(); } })
      .finally(() => { if (!recovering && !c.signal.aborted && api.active) setLoading(false); });
    return () => c.abort();
  }, [api, workspace.id, offset, revision, refreshRole]);
  const reload = () => { setLoading(true); setRevision((n) => n + 1); };
  async function upload(file: File | undefined) {
    if (!file) return;
    setNotice(""); setError("");
    if (!file.name.toLowerCase().endsWith(".pdf") || !file.size) { setError("请选择非空 PDF 文件。"); return; }
    setBusy(true);
    try {
      const data = new FormData(); data.append("file", file);
      const paper = await api.json<Paper>(pathFor(workspace.id), { method: "POST", body: data, timeoutMs: 360000 });
      setNotice("上传成功，原始 PDF 已保存。现在可以主动解析。"); setOffset(0); setSelected(paper.id); reload();
    } catch (e) { if (!isAbort(e)) { setError(messageFor(e)); if (e instanceof ApiError && e.status === 403) refreshRole(); } }
    finally { if (api.active) { setBusy(false); if (uploadRef.current) uploadRef.current.value = ""; } }
  }
  return <><header className="workspace-top"><span>研究空间 / <strong>{workspace.name}</strong></span><span className="role">{roles[workspace.effective_role]}</span></header>
    <div className="library-heading"><div><p className="eyebrow">LITERATURE LIBRARY</p><h1>文献工作台<span className="heading-dot">.</span></h1><p className="muted">收集、阅读，回到每一页的原始出处。</p></div>
      {canWrite(workspace.effective_role) && <div><input ref={uploadRef} id="pdf-upload" tabIndex={-1} className="sr-only" type="file" accept=".pdf,application/pdf" onChange={(e) => void upload(e.target.files?.[0])} disabled={busy} />
        <button className="primary" onClick={() => uploadRef.current?.click()} disabled={busy}>{busy ? "正在上传…" : "＋ 上传 PDF"}</button><label className="small muted upload-hint" htmlFor="pdf-upload">PDF · 默认 20 MiB，实际以服务限制为准</label></div>}</div>
    {!canWrite(workspace.effective_role) && <Notice text="你拥有只读权限，可以阅读逐页文本和下载原 PDF。" />}
    <Notice text={notice} /><Notice text={error} error />
    <div className="library-grid"><section className="paper-list" aria-label="文献列表"><div className="section-title"><h2>全部文献 <span>{list?.total ?? "—"}</span></h2><button className="quiet" onClick={reload}>刷新列表</button></div>
      {loading ? <div className="empty" role="status">正在加载文献…</div> : error && !list ? <div className="empty">加载失败，请重试。</div> : !list?.total ?
        <div className="empty"><span className="empty-icon">▤</span><h3>这里还没有文献</h3><p>{canWrite(workspace.effective_role) ? "上传 PDF，开始整理你的研究资料。" : "空间成员上传后，文献将显示在这里。"}</p></div> :
        <><div className="table-label"><span>文献名称</span><span>状态</span><span>大小 / 上传时间</span></div>
        {!list.items.length && <div className="empty">当前页暂无文献，请刷新列表。</div>}
        {list.items.map((paper) => <button key={paper.id} className={"paper-row " + (selected === paper.id ? "selected" : "")} onClick={() => setSelected(paper.id)} aria-pressed={selected === paper.id} aria-label={"查看 " + paper.original_filename}>
          <span className="paper-name"><span className="pdf-icon">PDF</span><span><strong>{paper.original_filename}</strong><small>原始 PDF · 查看详情 →</small></span></span>
          <StatusBadge status={paper.status} /><span className="paper-meta">{formatSize(paper.file_size)}<small>{formatDate(paper.created_at)}</small></span></button>)}
        <div className="pagination"><span>共 {list.total} 篇 · 第 {Math.floor(offset / 10) + 1} 页</span><div><button disabled={!offset} onClick={() => { setLoading(true); setOffset((n) => Math.max(0, n - 10)); }}>上一页</button><button disabled={!list.has_more} onClick={() => { setLoading(true); setOffset((n) => n + 10); }}>下一页</button></div></div></>}
    </section>{selected ? <DocumentPanel key={session.user.id + ":" + workspace.id + ":" + selected} session={session} workspace={workspace} id={selected} expire={expire} refreshRole={refreshRole} onClose={() => setSelected("")} onChange={reload} /> :
      <aside className="detail-placeholder"><span>↗</span><h2>从一篇文献开始</h2><p>选择文献，查看解析状态，<br />按原始页码阅读文本。</p><div>原始文件 · 逐页可追踪</div></aside>}</div>
    <footer className="workspace-footer"><span>PaperPilot ResearchOps</span><span>保留原始文件，让引用有迹可循。</span></footer></>;
}

function DocumentPanel({ session, workspace, id, expire, refreshRole, onClose, onChange }: { session: Session; workspace: Workspace; id: string; expire: () => void; refreshRole: () => void; onClose: () => void; onChange: () => void }) {
  const api = useApi(session.token, expire);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [confirm, setConfirm] = useState(false);
  const header = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    const c = new AbortController();
    api.json<Detail>(pathFor(workspace.id, id), { signal: c.signal }).then((data) => { setDetail(data); setError(""); })
      .catch((e) => { if (!isAbort(e)) { setError(messageFor(e)); if (e instanceof ApiError && [403,404].includes(e.status)) { setDetail(null); refreshRole(); } } });
    return () => c.abort();
  }, [api, workspace.id, id, revision, refreshRole]);
  useEffect(() => { if (detail?.id && window.innerWidth < 1100) header.current?.focus(); }, [detail?.id]);
  async function action(kind: "parse" | "download" | "delete") {
    setBusy(kind); setError(""); setNotice("");
    try {
      if (kind === "download") {
        const blob = await api.blob(pathFor(workspace.id, id) + "/download");
        if (!api.active) return;
        const url = URL.createObjectURL(blob); const link = document.createElement("a");
        link.href = url; link.download = detail?.original_filename || "document.pdf"; link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000); setNotice("原始 PDF 已准备下载。");
      } else if (kind === "parse") {
        const result = await api.json<Pick<Detail, "status" | "ocr_recommended">>(pathFor(workspace.id, id) + "/parse", { method: "POST", timeoutMs: 90000 });
        setNotice(result.status === "ready" ? result.ocr_recommended ? "解析完成，未发现可提取文字，可能需要 OCR。" : "解析完成，逐页文本已就绪。" : "解析失败，可检查下方原因后重试。");
        setRevision((n) => n + 1); onChange();
      } else {
        await api.json<void>(pathFor(workspace.id, id), { method: "DELETE" });
        setConfirm(false); onChange(); onClose();
      }
    } catch (e) { if (!isAbort(e)) { if (kind === "delete") setConfirm(false); setError(messageFor(e)); if (e instanceof ApiError && e.status === 403) refreshRole(); } }
    finally { if (api.active) setBusy(""); }
  }
  const errorLabels: Record<string, string> = { timeout: "解析超时", page_limit: "页数超限", page_text_limit: "单页文字量超限", total_text_limit: "总文字量超限", output_limit: "解析输出超限", resource_limit: "解析资源超限", storage_error: "原文件暂不可用", invalid_pdf: "PDF 无效或与原记录不符", environment_error: "解析服务暂不可用", internal_error: "解析未完成" };
  return <aside className="detail-panel" aria-label="文献详情"><div className="section-title"><span className="eyebrow">DOCUMENT DETAILS</span><button className="quiet" onClick={onClose} aria-label="关闭详情">×</button></div>
    <Notice text={error} error /><Notice text={notice} />
    {error && !detail && <button className="quiet" onClick={() => setRevision((n) => n + 1)}>重试加载详情</button>}
    {!detail ? <div className="empty">{error ? "详情暂不可用，请刷新。" : "正在加载详情…"}</div> : <>
      <h2 ref={header} tabIndex={-1} className="detail-name">{detail.original_filename}</h2><StatusBadge status={detail.status} />
      <dl className="metadata"><div><dt>文件大小</dt><dd>{formatSize(detail.file_size)}</dd></div><div><dt>上传时间</dt><dd>{formatDate(detail.created_at)}</dd></div><div><dt>原始页数</dt><dd>{detail.page_count ?? "尚未解析"}</dd></div><div><dt>解析器</dt><dd>{detail.parser_version || "—"}</dd></div></dl>
      <div className="detail-actions"><button onClick={() => void action("download")} disabled={!!busy}>{busy === "download" ? "正在下载…" : "↓ 下载原 PDF"}</button>
      {canWrite(workspace.effective_role) && (detail.status !== "ready" || detail.text_outcome === "unavailable") && <button className="primary" onClick={() => void action("parse")} disabled={!!busy}>{busy === "parse" ? "正在解析…" : detail.status === "failed" ? "重试解析" : detail.status === "processing" ? "重试 / 恢复解析" : "开始解析"}</button>}
      <button className="quiet" onClick={() => setRevision((n) => n + 1)}>刷新状态</button>
      {canDelete(workspace.effective_role) && <button className="danger-link" disabled={!!busy} onClick={() => setConfirm(true)}>删除文献</button>}</div>
      {detail.status === "failed" && <Notice error text={(errorLabels[detail.error_code || ""] || "解析失败") + "。原 PDF 保留，可在条件允许后重试。"} />}
      {detail.status === "processing" && <Notice text="正在解析或等待恢复。活动任务不会被抢占；可刷新状态，或尝试恢复已中断的任务。" />}
      {detail.ocr_recommended && <Notice text="未发现可提取文字，可能需要 OCR。本阶段不提供 OCR，空白页和图像页仍保留原始页码。" />}
      {detail.status === "ready" ? <PageReader key={id + ":" + revision} api={api} path={pathFor(workspace.id, id)} /> : <div className="reading-empty">逐页文本将在完整解析成功后显示。</div>}
      {confirm && <DeleteDialog filename={detail.original_filename} busy={busy === "delete"} onCancel={() => setConfirm(false)} onConfirm={() => void action("delete")} />}
    </>}
  </aside>;
}

function PageReader({ api, path }: { api: ApiClient; path: string }) {
  const [after, setAfter] = useState(0);
  const [data, setData] = useState<PageResult | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const c = new AbortController();
    api.json<PageResult>(path + "/pages?limit=1&after_page=" + after, { signal: c.signal }).then((value) => { setData(value); setError(""); })
      .catch((e) => { if (!isAbort(e)) { setData(null); setError(messageFor(e)); } }).finally(() => { if (!c.signal.aborted && api.active) setLoading(false); });
    return () => c.abort();
  }, [api, path, after, retry]);
  return <section className="reader" aria-label="逐页文本"><div className="section-title"><h3>逐页文本</h3><span>原始物理页码</span></div><Notice text={error} error />{error && <button className="quiet" onClick={() => { setLoading(true); setRetry((n) => n + 1); }}>重试读取页面</button>}
    {loading ? <p className="muted" role="status">正在读取页面…</p> : data?.pages.map((page) => <article key={page.page_number} className="text-page"><p className="page-label">第 {page.page_number} 页 / 共 {data.page_count} 页</p>{page.text.trim() ? <pre>{page.text}</pre> : <p className="blank-page">本页没有可提取文本，页码位置已保留。</p>}</article>)}
    <div className="pagination"><button disabled={!after || loading} onClick={() => { setLoading(true); setAfter((n) => n - 1); }}>上一物理页</button><button disabled={!data?.next_page || loading} onClick={() => { setLoading(true); setAfter(data?.next_page || 0); }}>下一物理页</button></div></section>;
}

function DeleteDialog({ filename, busy, onCancel, onConfirm }: { filename: string; busy: boolean; onCancel: () => void; onConfirm: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { const dialog = ref.current; dialog?.showModal(); return () => dialog?.close(); }, []);
  return <dialog ref={ref} className="delete-dialog" onCancel={(event) => { event.preventDefault(); if (!busy) onCancel(); }} aria-labelledby="delete-title">
    <p className="eyebrow">DELETE DOCUMENT</p><h2 id="delete-title">确认删除文献？</h2><p className="confirm-filename">{filename}</p><p className="muted">文献及逐页文本将不可恢复。已开始的下载可能继续完成。</p>
    <div className="dialog-actions"><button type="button" autoFocus disabled={busy} onClick={onCancel}>取消</button><button className="danger" type="button" disabled={busy} onClick={onConfirm}>{busy ? "正在删除…" : "确认删除"}</button></div></dialog>;
}

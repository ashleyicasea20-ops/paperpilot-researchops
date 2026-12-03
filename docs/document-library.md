# 文献工作台与安全生命周期（Stage 04D）

Stage 04C 已经 PR #16 合并，main 基线为 6890ebefc514f65b2cf90436928d3a8f89ac799d。本阶段沿用六张业务表和 revision 20261203_0004，不新增 Schema，不改写 0001–0004。当前为离线开发验收，真实数据库没有升级。

## 接口与权限

所有接口使用正式 Bearer JWT、启用账户校验和既有 Workspace 权限。非成员、不可访问 Workspace、缺失文献及跨空间文献 ID 统一返回 404 / Workspace not found。无效 JWT 或禁用账户为 401，已授权空间内角色不足为 403。

| 操作 | 路径（均在 /api/v1/workspaces/{workspace_id}/documents 下） | Owner/Admin | Editor | Viewer |
| --- | --- | --- | --- | --- |
| 列表 | GET 空路径 | 可 | 可 | 可 |
| 详情 | GET /{document_id} | 可 | 可 | 可 |
| 原文件下载 | GET /{document_id}/download | 可 | 可 | 可 |
| 删除 | DELETE /{document_id} | 可 | 拒绝 | 拒绝 |
| 既有上传 | POST 空路径 | 可 | 可 | 拒绝 |
| 既有解析 | POST /{document_id}/parse | 可 | 可 | 拒绝 |
| 既有逐页读取 | GET /{document_id}/pages | 可 | 可 | 可 |

列表参数 limit 默认 20、范围 1–100；offset 默认 0、范围 0–100000。按 created_at DESC、id DESC 稳定排序，返回 items、total、limit、offset、has_more。超界固定 422。排序稳定不意味着多次查询具有同一数据库快照；并发新增/删除后需刷新。

公开元数据包括 id、workspace_id、uploader_id、original_filename、file_size（字节）、sha256、status、created_at、updated_at。详情额外返回 page_count、has_text、parser_version、error_code、text_outcome、ocr_recommended。四种 status 均有独立 DTO；服务在 Session 内构造响应，不在序列化时查询关系。列表没有页全文；所有响应均不含 storage key、路径、运行 UUID 或内部异常。

例如（只用于另行授权的实际环境，令牌只放请求头）：

~~~http
GET /api/v1/workspaces/<workspace>/documents?limit=20&offset=0
Authorization: Bearer <ACCESS_TOKEN>

GET /api/v1/workspaces/<workspace>/documents/<document>
Authorization: Bearer <ACCESS_TOKEN>
~~~

## 下载的资源所有权

先短事务验证权限和文献，再取得安全目录保护及对象独占租约，随后在第二个短事务复核账户、空间、权限、文献归属和 storage key。短暂 Document 共享行锁覆盖安全句柄打开，随后释放数据库连接；发送阶段只读取已打开的受保护描述符，每块最多 64 KiB，按记录大小发送。不在发送时按路径重新打开文件。

请求及响应共同持有可幂等关闭的资源所有者。即使同步准备阶段被取消，迟到注册的句柄/租约也立即关闭。正常完成、头部/正文发送失败、任务取消、客户端断开及迭代器未开始均释放描述符、目录保护和租约。

响应为 application/pdf、Cache-Control: private, no-store、nosniff 及 Content-Length。附件头使用 ASCII document.pdf 回退和 RFC 5987 UTF-8 编码，支持中文，CR/LF、引号等不进入原始响应头。JWT 不放 URL。文件缺失、硬链接/不安全路径、大小不符或存储不可用返回固定 503 / Document file is unavailable，保留元数据，不重建文件。活动独占租约返回 409 / Document file is busy; retry later。

已复核授权并打开句柄的下载可在文献删除后完成；删除提交后的新请求为 404。维护入口发现活动租约会等待后续重试，不删除活动对象。独占租约也使同一对象的下载与解析相互忙碌；本阶段不支持并发多下载、HTTP Range 或断点续传。

## 删除、提交未知与恢复

删除在短写事务中按 User → Workspace → WorkspaceMember → Document 的既有顺序锁定及复核 RESOURCE_DELETE，随后将 storage key 写入独立 cleanup outbox，再删除 Document，由 FK 级联删除页。入队及元数据删除共同提交/回滚。该请求不读取存储配置、不取得文件租约、不直接删 PDF；不会持有数据库锁等待文件租约。

成功为 204；再次删除为统一 404。失败回滚保留文献、页及原有队列状态。提交 ACK 未知固定返回 503 / Document delete commit outcome is unknown; read status before retrying，不猜测成功，不补偿删文件。先读取实际状态；若仍存在可受控重试，若已不存在则由持久队列及既有维护恢复协议处理。解析最终发布必须复核行及运行 UUID，不复活已删除文献或页。

维护继续使用 [上传与恢复说明](pdf-uploads.md) 中已审核的显式入口：租约在先、cleanup 行锁和引用复核在后；活动租约及仍被引用的对象保留。没有新增自动维护或后台平台。本轮只在隔离内存数据库和临时存储测试中调用维护逻辑，未执行运维清理。

## 前端真实运行

需要已配置并另行验收的真实 API、账户、CORS 和 Windows 私有存储。首页 / 是文献工作台，/status 保留健康检查。默认 API 为 http://localhost:8000，前端默认 http://localhost:3000，后端 CORS 应明确允许实际浏览器 origin。

~~~powershell
Set-Location frontend
npm ci
$env:NEXT_PUBLIC_API_BASE_URL = 'http://localhost:8000'
Remove-Item Env:NEXT_PUBLIC_TEST_MODE -ErrorAction SilentlyContinue
npm run dev
# 生产构建时使用相同真实 API 配置：
npm run build
npm run start
~~~

NEXT_PUBLIC_* 在构建时写入浏览器包，修改 API 后需重新构建。配置中不放数据库或 JWT 密钥。正常模式只请求配置的 API；请求失败显示错误，不回退假数据。首次登录调用既有 /auth/login 与 /auth/me，不实现密码验证或令牌签发。没有注册、邀请、成员管理或账户设置页面。

会话和短期访问令牌只在内存中，退出、令牌过期及 401 返回登录；刷新页面需重新登录。密码提交后清空，不写 localStorage/sessionStorage，令牌不放 URL。切换账户/空间或退出时卸载旧视图、取消请求并递增作用域代次；即使传输忽略取消，也拒绝迟到响应。作用域键包含用户、Workspace 和所选文献。旧 401 不会退出新账户。

登录后选择 Workspace；没有空间时可创建。空间列表每批 100 个，提供继续加载。文献每页 10 条，上传后选择详情，主动解析或失败重试，按一页一个原始物理页码阅读，下载原 PDF，Owner/Admin 可确认删除。处理中可刷新状态或受控恢复；不会自动反复解析。按钮依据当前角色提示，后端拒绝后刷新角色，服务端始终最终鉴权。

ready/extracted 表示完整发布了可提取文字；ready/no_text 表示完整解析但没有文字，可能需要 OCR。空白页保留其物理页码，不能将它当作缺页。文本规范化沿用 Stage 04C：CRLF/CR 转 LF，去 NUL 及除 TAB/LF 外的 C0 控制字符，替换孤立 surrogate，Unicode NFC。文件名与文本均用 React 文本节点/pre 渲染，不执行 HTML。解析质量限制与固定错误见 [解析说明](pdf-text-extraction.md)。

前端下载通过带 Authorization 的 fetch 获取 PDF Blob 后创建临时附件 URL，完成后撤销 URL；不在附件 URL 携带 JWT。浏览器会缓冲完整 PDF，大小受服务上传配置限制；本阶段没有原生 PDF 预览、流式落盘或超大文件体验。

## 隔离前端验证

模拟 API 只在 frontend/tests/mock-api.mjs，由独立 Node 进程绑定 127.0.0.1:8766，合成身份和文件，不导入生产应用。它不是正式后端，也不证明密码/JWT、PDF 有效性或数据库事务。测试构建显式显示“隔离测试 API · 仅合成数据 · 非真实业务环境”，与正常模式区分。

在不同终端运行：

~~~powershell
# 终端 1：只用于前端隔离测试
Set-Location frontend
npm run test:mock-api

# 终端 2：测试用构建及服务器
Set-Location frontend
$env:NEXT_PUBLIC_API_BASE_URL = 'http://127.0.0.1:8766'
$env:NEXT_PUBLIC_TEST_MODE = 'mock'
npm run build
npm run start -- --hostname 127.0.0.1 --port 3100

# 终端 3：需要已安装 Microsoft Edge
Set-Location frontend
npm run lint
npm run typecheck
npm run test:e2e
~~~

Playwright 使用真实 Edge，桌面 1440×1000 和 iPhone 13 视口/触摸模拟；手机测试不是原生 Safari/iOS 验收。16 项包含 12 项浏览器场景和按两种配置执行的 4 项作用域客户端测试。交互涵盖登录失效、角色拒绝、上传反馈、解析、空白物理页、下载、删除取消/确认、空间切换及不可信文本；截图是辅助证据，断言实际驱动交互。

正式后端通过 ASGI + 内存 SQLite + 合成有效 PDF + 临时 Windows 存储验证。61 项定向通过；完整后端 1783 passed、38 skipped、0 failed、2 warnings，pytest 142.01 秒，退出码 0。两条警告是既有 SQLite 表达式索引反射警告。38 项为未授权 PostgreSQL 节点，重叠运行不相加。证据位于 PaperPilot-Workspace/reports/stage-04d-20261203-121314。

## 待真实环境验收

未启动/连接 PostgreSQL，未执行真实迁移、业务写入或运维清理。六表 user/workspace/member/document/cleanup/page 的实际 Schema、迁移 0002–0004、最小权限、READ COMMITTED 可见性、共享/排他行锁与 cleanup 锁竞争、授权撤销/删除/解析竞争、提交结果未知及跨进程恢复尚需单独授权的 PostgreSQL 验收。旧原生守卫仍限定三表/0001，本轮不放宽。

新增阶段不增加迁移或降级；0004 downgrade 仍会丢失全部逐页文本及解析元数据，并将有运行标识的文献恢复 pending；0003 downgrade 丢失清理意图，0002 丢失文献元数据。外部 PDF 不随降级删除，需事先单独审核备份及恢复策略。

还需真实 Windows 部署 ACL、文件系统持久性、代理发送/真实客户端断线、多进程服务、HTTPS/CORS 与备份联合验收。POSIX 仍禁用。OCR、复杂版面、Embedding、pgvector、LLM、RAG、刷新令牌、后台队列和 Stage 05 均未包含。

# PDF 上传与存储恢复（Stage 04B）

Stage 04B 已通过 PR #15 合并（main 2e074123f2910e94b567673d3348b9cc1157a685）；以下保留 Stage 04B 的验证记录。后续解析见 [Stage 04C 文本解析说明](pdf-text-extraction.md)。

本轮基于已合并 PR #14 的 main `ab22bc04fd81611cada61df2efdcda2a862d357d`。实现上传及必要的存储一致性，不包含列表/下载页面、全文提取、Embedding、RAG 或 Stage 04C。本阶段仅离线验证，未启动/连接 PostgreSQL 或应用迁移。Stage 04B 本地上传、PDF 校验与存储维护仅支持 Windows 10 / Server 2016 或更新版本；POSIX/Linux 后端已禁用。

## 接口与公开契约

`POST /api/v1/workspaces/{workspace_id}/documents` 接受 `multipart/form-data`，恰好一个名为 `file` 的文件，不接受其他表单字段。复用 JWT、当前启用账户和 `RESOURCE_CREATE`：Owner/Admin/Editor 可上传，Viewer 为 403，非成员/跨空间/不存在空间同为 404；缺失、无效 Token 或禁用账户为 401。

以下是请求契约示例，未向实际数据库服务发送；使用前必须完成目标环境的迁移和权限验收：

```powershell
$api = 'http://127.0.0.1:8000'
$workspaceId = '<WORKSPACE_UUID>'
$token = '<ACCESS_TOKEN>'
curl.exe -X POST "$api/api/v1/workspaces/$workspaceId/documents" -H "Authorization: Bearer $token" -F 'file=@C:\example\paper.pdf;type=application/pdf'
```

成功返回 201、`Cache-Control: no-store`，公开字段恰好为：`id`、`workspace_id`、`uploader_id`、`original_filename`、`file_size`、`sha256`、`status`、`created_at`、`updated_at`。`status` 固定为 `pending`。归属、上传者、存储 key、实际大小、SHA-256 和初始状态由服务器确定；响应没有 `storage_key`、物理目录或驱动诊断。客户端声明长度不作为真实文件大小。

| HTTP | 固定 detail / 含义 |
| --- | --- |
| 401 | `Invalid access token`，保留 Bearer challenge |
| 403 | `Insufficient workspace permissions` |
| 404 | `Workspace not found`，不可访问与不存在一致 |
| 409 | `Document already exists`，只匹配当前空间 SHA 唯一约束 |
| 413 | `Upload limit exceeded`，文件/请求/分段头部超限 |
| 415 | `Invalid or unsupported PDF`，伪造类型、损坏/加密/无页/不支持版本或超过 PDF 资源限制 |
| 422 | `Invalid upload input`，文件名、multipart 数量/字段/结构、空文件、中断或上传超时 |
| 503 | `Upload storage is unavailable`，配置、配额、存储或校验运行环境不可用 |
| 503 | `Database is unavailable`，已识别连接/数据库可用性错误 |
| 503 | `Document commit outcome is unknown; reconcile before retrying` |
| 500 | `Document upload failed`，其他内部故障 |

错误响应为 `{"detail":"固定内容"}`，不回显请求值、路径、SQL、异常链或其他空间文件信息。其他数据库唯一约束不能冒充同空间重复文件。提交应答丢失后不要自动重试；需先核对已提交记录，重试可能得到 409。

## 流式验证与配置

直接解析 `request.stream()`，不调用 `request.body()`/`request.form()`，避免框架额外保存一个完整上传副本。每次向 multipart 和磁盘处理至多 64 KiB，并同步计算 SHA-256；实际文件字节计数与总请求计数始终执行，缺少 Content-Length、谎报更小长度或分块发送也不能绕过。声明超大的长度可提前拒绝。

文件名必须是 1–255 字符的 UTF-8 安全 basename、扩展名 `.pdf`（大小写不敏感）。拒绝路径分隔符、盘符/UNC、控制/格式字符、Windows 保留名、特殊路径符号和百分号编码；不通过截断或去路径来修正恶意名字。声明 MIME 必须为 `application/pdf`，同时要求实际 `%PDF-1.0`–`%PDF-1.7` 或 `%PDF-2.0` 签名、尾部 EOF 和严格 PDF 结构可读。

pypdf 在独立子进程中检查页面树、页面尺寸及内容指令可读性，不提取/存储全文、不执行动作或渲染。所有加密文件（含空密码）、损坏文件、零页面、超出页数/时间/内存限制的文件均拒绝。基本可读性不等于病毒扫描、内容净化或渲染正确性证明。

上传配置延迟加载，健康检查、认证及 Workspace 删除无需读取/验证上传配置。必须预先创建专用、非公开、仅服务账户可写的本地根目录；不会由请求自动创建或修复它。禁止把目录当作静态资源发布，不支持把网络共享或不可信本地用户作为安全边界。所有使用同一数据库的本地实例必须共享同一存储命名空间和根目录，不能直接改配置切换既有文件位置。

| 环境变量（统一前缀 `PAPERPILOT_UPLOAD_`） | 默认/限制 |
| --- | --- |
| `STORAGE_ROOT` | 必填绝对路径，根目录已存在；拒绝当前 checkout 内及 public/static/wwwroot 路径 |
| `MAX_FILE_BYTES` | 20971520（20 MiB），1 字节–100 MiB |
| 总请求限制 | 文件上限 + 65536 字节 multipart 开销，始终按实际接收字节限制 |
| 分段头部限制 | 固定库每行 4224 字节、应用累计 16 KiB；仅 Content-Disposition/Content-Type |
| `MAX_TOTAL_BYTES` | 1073741824（1 GiB），不得小于文件上限；包含 `.part` 和已发布对象 |
| `MAX_OBJECTS` | 4096，包含活动/已提交/待恢复对象的 journal，限制元数据文件数量 |
| `MAX_ACTIVE_UPLOADS` | 4，跨本地进程通过 OS 文件锁计数 |
| `UPLOAD_TIMEOUT_SECONDS` | 60，1–300 秒 |
| `PDF_TIMEOUT_SECONDS` | 5，1–30 秒 |
| `PDF_MAX_PAGES` | 2000，1–10000 |
| `PDF_MEMORY_BYTES` | 268435456（256 MiB），64–512 MiB |

配置示例仅供后续已授权环境准备，不在本任务执行：

```powershell
$env:PAPERPILOT_UPLOAD_STORAGE_ROOT = 'D:\PaperPilotData\documents' # 预先配置私有 ACL 的本地目录
$env:PAPERPILOT_UPLOAD_MAX_FILE_BYTES = '20971520'
$env:PAPERPILOT_UPLOAD_MAX_TOTAL_BYTES = '1073741824'
```

Windows 逐级打开并持有不允许删除共享的目录句柄，拒绝 reparse/junction/symlink 祖先；叶节点拒绝重解析、非普通文件及额外硬链接。对象名只由服务器生成的 32 位小写 UUID key 加固定后缀组成。独占创建和不覆盖发布避免意外覆盖；客户端文件名永不参与路径拼接。已移除 POSIX dirfd 和 link/unlink 发布分支。非 Windows 平台在构造存储或启动校验前拒绝，不打开、创建或删除存储对象；上传固定存储不可用 503，维护固定不可用并退出 1。健康/认证等不依赖上传的功能不因此禁用。

`.gate` 是跨进程配额锁；`<key>.lease` 是持久化 journal 与 OS 活动租约，成功文件也保留该小文件供对账发现；`<key>.part` 是唯一上传临时文件，`<key>.pdf` 是已发布对象。配额检查和写入在全局 gate 中串行，活动上传持有 key 租约；维护只尝试非阻塞租约，不按文件年龄删除活动上传。

父进程独占持有未命名、不可继承的 Job，设置内存、单进程和 JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE。CreateProcessW 通过 PROC_THREAD_ATTRIBUTE_JOB_LIST 在创建时原子绑定，探针执行前已受监督，无先启动后 Assign 空档；子进程不持有 Job 句柄。父强杀由内核关闭最后 Job 句柄并终止阻塞探针，不依赖父继续 wait。正常超时终止 Job 并有界等待，初始化/绑定/创建失败拒绝，无降级。接口版本见 [Microsoft JOB_LIST 文档](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute)。

同版本基础解释器和 -I -S -B 直接启动，加载本阶段 venv 包目录，避免 redirector 遗留。继承白名单仅验证文件专用副本和 NUL 标准流，原 fd 继承属性不变，不传 DB/JWT 配置。这是资源隔离，不是完整 OS 沙箱。

## 文件、事务和 outbox 顺序

1. 短只读 Session 检查当前身份/Workspace/RESOURCE_CREATE，随后关闭连接。
2. 在私有目录建立 key 租约/journal。短事务提交 `FileCleanupTask` 候选，确认提交后才创建数据文件；初始提交不确定时不继续接收文件。
3. 没有 DB 连接或写事务地流式写 `.part`、计算大小/SHA、执行受限 PDF 验证。完整数据 fsync 后以不覆盖方式发布 `.pdf`。
4. 最终短事务按既有 User → Workspace → Member 锁顺序复核权限和资源状态，再锁候选任务，插入 `Document`、构造公开响应并删除初始候选任务。两项 DB 变更原子提交，只有 ACK 后返回 201。
5. 已知失败可尝试同步的安全对账清理；其失败不替代原错误。提交结果不确定时不执行请求内删除，保留对象和 journal，让显式维护确认引用。

同空间重复由 `(workspace_id,sha256)` 唯一约束裁决（SQLite 离线竞争也覆盖），只清理失败请求的新 key。跨空间相同 SHA 使用独立 key。新 key 还检查 DB 是否已被任何文献引用，即使对应旧文件/journal 丢失也不复用。

`file_cleanup_tasks` 是 revision `20261201_0003` 新增的独立表：`storage_key` 主键、`created_at`、非负 `attempts`、固定 `last_error`（storage_error/invalid_key/referenced_missing）。没有 Workspace/Document 外键，不能被 Workspace CASCADE 删除。0001/0002 原文不变。

现有 Workspace DELETE 在已授权并锁定的同一写事务中，先收集该空间的 storage keys 并分批幂等入队，再 DELETE Workspace，让文献记录级联删除；没有文件操作或存储配置依赖。事务回滚则入队和删除一并回滚；提交结果不确定时保持原 UNKNOWN 响应。上传/删除竞争仍须原生 PostgreSQL 验证。

0003 downgrade 只删 outbox 表，保留文献等四表，但会丢失尚未完成的清理意图和诊断。降级前必须另行审核、排空或导出队列并保存文件清单，不能假设数据库降级会删除或恢复对象；更早的 0002 downgrade 会丢失全部文献元数据。

## 显式恢复与清理入口

从 backend 使用已配置的阶段解释器运行以下维护命令，会读写目标数据库并可能删除确认无引用的对象；需要针对实际环境的独立授权，本轮未向 PostgreSQL 执行：

```powershell
.\.venv\Scripts\python.exe -m app.storage_maintenance --limit 100
# 输出 next_cursor 非空时原样传入，遍历完后从无 cursor 开始下一轮，重试 busy/deferred。
.\.venv\Scripts\python.exe -m app.storage_maintenance --limit 100 --after-key '<NEXT_CURSOR>'
```

入口合并持久任务与本地 journal/对象清单，按稳定 key 游标分批；不需要 Redis/Celery，不由应用启动或健康检查自动调用。结果只有计数、processed 和下一游标，没有物理路径；deferred/invalid_key/referenced_missing 使 CLI 退出 1，其余退出 0。`--help` 不加载配置或连接 DB。

维护顺序为：取得 key OS 租约 → 在事务中幂等补建/锁定候选任务 → 在 READ COMMITTED 下读取所有文献对该 key 的引用 → 有引用则保留文件，无引用才移除 `.part/.pdf` → 删除任务并提交。候选 upsert/行锁必须等待未决上传/删除事务结局，不能仅因为任务不存在或请求失败就判定孤儿。删除文件发生在任务完成提交前，重复执行可重试已不存在的对象；清理提交未知仍保留 journal。确认无对象且完成提交后才回收 journal。

| 失败/中断点 | 恢复行为 |
| --- | --- |
| journal 已建、初始候选未 ACK | 不开始数据文件；扫描 journal 后补建任务，等待事务结局再核对 |
| 接收中断、验证/写入失败 | 优先尝试安全清理；否则任务、part、journal 保留，后续维护重试 |
| 文件已发布但 Document 尚未提交 | 持久候选/journal 可发现对象；只有确认无引用才能删 |
| Document commit 未确认 | 请求保留对象；维护等待候选行事务锁后检查引用，已提交则保留、未提交则清理 |
| 校验期间父进程被强杀 | 内核关闭父持有的最后 Job 句柄，阻塞探针退出并释放文件句柄；OS 释放租约。重启后重试 busy/deferred，由维护核对引用并清理无引用对象，journal/任务仍在 |
| Workspace 删除成功或 ACK 丢失 | 任务不随空间删除；根据提交后实际文献引用决定文件命运 |
| 清理失败或 DB 不可用 | 保留任务/对象，记录固定错误码和尝试次数；不知道引用时不删 |
| 文件已删而任务提交失败/未知 | 幂等删除，journal 可补回候选，再次完成任务 |
| 文献仍引用但文件缺失 | 保留文献和任务，报告 referenced_missing，需人工恢复/调查 |
| 遗留非法 storage key | 保留 invalid_key 任务，绝不将它当路径解释 |

**旧 POSIX 目录处置：** 若旧版本留下同 inode、nlink=2 的 part/pdf，本阶段没有自动恢复，也不能搬到 Windows 后强行清理。停止旧写入，保留目录、DB 引用和队列快照，交由另行审核的恢复工具核对全部链接和引用；不得仅凭同 key/inode 降低 st_nlink==1 检查。外部硬链接仍拒绝，活动租约仍为 busy，引用存在或未知时仍保留。未来恢复 POSIX 支持须有恢复协议和真实 POSIX 定向验证。

对账检测引用/存在性，不重新计算每个文件 SHA，不自动修复缺失文件。目录必须由服务账户独占写入，磁盘/文件备份、断电后文件系统恢复和切换 root 属于运维责任；本轮的进程终止恢复不等于断电耐久性验收。

## 验证与待验范围

2026-12-02 复审修复后：定向 **79 passed、0 failed**；完整离线 **1656 passed、0 failed、38 skipped，135.19 秒，退出码 0**。38 项为未授权 PostgreSQL 节点。新增 10 项覆盖真实阻塞探针的父强杀（等待中及创建后）、句柄释放、维护恢复、非 Windows 拒绝、Job 设置失败关闭及外部硬链接保护。定向与全量不相加。日志、命令、指纹及保护核验位于 PaperPilot-Workspace/reports/stage-04b/20261202-review-lifecycle，上一轮 1646/38 结果保留在原报告目录。

复现边界：冻结的 Windows 修复前代码在真实探针读完 PDF 并到达无信号 Event 阻塞点后，强杀父进程，5 秒后仍存活、文件不能重命名、维护返回 deferred。修复后两个场景均在 5 秒内退出，重命名验证句柄释放，run_maintenance 在内存 SQLite 核对引用后清理孤儿并保留已提交文献。POSIX 缺口仅源码确认，无实际 POSIX 运行或恢复验收；后端已移除，模拟平台测试仅证明拒绝路径。

使用独立 `backend/.venv`，新增固定依赖 [pypdf 7.2.0](https://pypi.org/project/pypdf/7.2.0/) 和 [python-multipart 0.0.34](https://pypi.org/project/python-multipart/0.0.34/)，原始/归档 Python 环境未修改。测试只使用内存 SQLite、合成 PDF 和专项临时目录；覆盖真实 PDF 子进程、Windows junction/硬链接、上传中断、实际子进程终止、角色和租户隔离、字节/配额限制、重复竞争、已提交与未提交的 ACK 丢失、Workspace 删除事务与清理重试。

SQLite 竞争和 after_commit 人工故障不等于真实 PostgreSQL 锁/网络故障验收。旧 PostgreSQL 守卫仍固定原三表/revision 0001，拒绝 documents、file_cleanup_tasks 和新 revision，未扩大 SQL/权限/租约边界。历史37节点/47次不能证明当前上传或已修改的 Workspace DELETE；0002/0003 新 Schema 尚无原生验收。

真实部署前须另行审核并授权：新 Schema 的升级/降级/反射、五表最小权限、Task upsert/行锁和 READ COMMITTED 可见性、重复上传/撤权/空间删除竞争、提交应答丢失、进程/文件系统失败、跨进程配额和清理幂等性及受控数据清理。不得仅将旧守卫 revision 改成新 head。上述为 Stage 04B 交付时的边界记录；Stage 04B 后续已合并。当前 Stage 04C 的离线状态和待原生验收范围见解析说明。

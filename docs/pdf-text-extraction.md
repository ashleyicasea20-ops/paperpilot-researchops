# PDF 逐页文本解析与状态恢复（Stage 04C）

Stage 04B 已通过 [PR #15](https://github.com/ashleyicasea20-ops/paperpilot-researchops/pull/15) 合并。Stage 04C 基于 main 2e074123f2910e94b567673d3348b9cc1157a685，保留 Windows 10 / Server 2016 或更新版本的支持边界；POSIX 后端仍禁用。本阶段只实现主动触发的有界同步解析与逐页读取，不包含 OCR、布局识别、Embedding、LLM、RAG、后台队列或 Stage 04D 页面/列表/下载/删除功能。

Stage 04C 后续已通过独立审核，经 PR #16 合并为 main 6890ebefc514f65b2cf90436928d3a8f89ac799d。Stage 04D 文献工作台另见 [文献库说明](document-library.md)，本页保留解析契约及历史验证边界。

## 接口与授权

| 方法与路径 | 权限与行为 |
| --- | --- |
| POST /api/v1/workspaces/{workspace_id}/documents/{document_id}/parse | RESOURCE_UPDATE；Owner/Admin/Editor 可触发，Viewer 403。同步返回 ready 或 failed，已完整 ready 则直接复用 |
| GET /api/v1/workspaces/{workspace_id}/documents/{document_id}/pages | RESOURCE_READ；包括 Viewer。返回当前解析状态及已完整发布的页 |

继续使用正式 Bearer JWT 和启用账户校验。非成员、跨 Workspace 文献、不属于该 Workspace 或不存在的文献统一使用既有 404 / Workspace not found 契约。读取不能仅凭页 ID：所有查询都先按 Workspace 授权并限定 Document，再按 document_id 读取页。

GET 参数 after_page 默认为 0，范围 0–10000；limit 默认为 10，范围 1–20。页按原始物理页码排序；next_page 非空时，将其作为下一次 after_page。未 ready 时 pages 为空，不暴露部分结果。读取已发布文本不依赖上传/解析配置，不打开 PDF。

以下只展示未来已授权环境的请求方式，本轮未向真实数据库环境执行：

~~~powershell
$api = 'http://127.0.0.1:8000'
$workspace = '<WORKSPACE_UUID>'
$document = '<DOCUMENT_UUID>'
$headers = @{ Authorization = 'Bearer <ACCESS_TOKEN>' }
Invoke-RestMethod -Method Post -Uri "$api/api/v1/workspaces/$workspace/documents/$document/parse" -Headers $headers
Invoke-RestMethod -Method Get -Uri "$api/api/v1/workspaces/$workspace/documents/$document/pages?after_page=0&limit=10" -Headers $headers
~~~

解析响应字段：id、workspace_id、status、page_count、has_text、parser_version、error_code、text_outcome、ocr_recommended。GET 还包含 pages、after_page、limit、next_page；每页只有 page_number 和 text。不返回 storage key、路径、运行标识、异常或进程信息。上传仍使用独立的 pending-only 响应结构。

## 状态、重复请求与恢复

| 状态/情形 | 行为 |
| --- | --- |
| pending | 尚未解析，结果字段为空，GET pages 为空 |
| processing，租约活动 | POST 409，绝不因超过某个任意年龄就抢占 |
| processing，租约已释放 | 下一次有修改权限的 POST 在取得独占租约及行锁后认领新运行标识并重试 |
| ready，存在完整解析元数据 | 默认复用，既不重跑进程，也不读取存储配置 |
| ready，但升级前旧记录没有解析元数据 | GET 固定 503，提示重试解析；POST 在租约保护下重建，绝不伪报 no_text |
| failed | 页数/has_text 为空、固定错误码；允许通过 POST 重试 |

状态链为 pending → processing → ready / failed。中断、数据库不可用或最终权限复核失败可能留下 processing；它不是永久互斥标志。系统以 OS 租约判断真实活动性，授权重试取得空闲租约后更换 parse_run_id。没有后台定时恢复，也没有超时抢占活进程。运行标识用于最终写入的条件核验；旧标识迟到回写会返回 409，不能覆盖新结果。

ready 表示全部物理页处理完成且页记录与状态原子提交，不证明抽取质量或阅读顺序正确。has_text 为是否存在非空白文本；text_outcome 为 extracted 或 no_text。全篇没有可提取文字时仍为 ready，保留每个空页，error_code 为 null、ocr_recommended 为 true，明确表示可能需要 OCR；本阶段不会执行 OCR 或伪造文字。

POST 的解析执行失败通常返回 HTTP 200 的 failed 状态，由 error_code 说明结果。401/403/404 为身份和权限错误，409 为活动/被替代任务，422 为无效请求，503 为配置/存储/数据库不可用或提交未知，其他故障固定 500。所有响应 no-store，内部诊断不进入公开内容。

固定执行错误码：invalid_pdf、page_limit、page_text_limit、total_text_limit、output_limit、timeout、resource_limit、storage_error、environment_error、internal_error。限额触发明确失败，不截断后宣布完整成功。

## 原始页码与规范化

DocumentPage 使用 document_id + page_number 复合主键，物理页码从 1 开始；封面、空白页和图像页都占原位置。PDF 的罗马页标签或印刷页码不参与重编号。Document 删除时由 FK CASCADE 删除对应页；不共享不同 Document 的页结果。

逐页保存完整文本，空字符串合法。规范化规则为：

- CRLF 和 CR 统一为 LF。
- 删除 NUL 及其他 C0 控制字符，保留 TAB 与 LF。
- 未配对 UTF-16 surrogate 替换为 U+FFFD，避免生成 PostgreSQL 无法存储的文本。
- Unicode 使用 NFC；保留其余字符、空格和换行，不猜测阅读顺序，不拼接或过滤空页。

单页上限同时检查原始抽取字符串与规范化字符串；总字符数按规范化结果累计。无文本包括空白页、图像扫描页以及 pypdf 无法得到文字的页面，不等于程序崩溃。真实文档可能有字体映射、旋转、表格、多栏和断行问题，本阶段没有版面质量保证。

## 配置与进程边界

上传目录继续由 PAPERPILOT_UPLOAD_STORAGE_ROOT 配置，必须沿用私有本地根目录与既有安全检查。解析配置延迟加载，统一使用 PAPERPILOT_PARSE_ 前缀：

| 配置后缀 | 默认值 | 允许范围 |
| --- | --- | --- |
| TIMEOUT_SECONDS | 15 | 1–60 秒，提取进程墙钟上限 |
| MEMORY_BYTES | 268435456 | 64–512 MiB，Job 进程内存上限 |
| MAX_PAGES | 2000 | 1–10000 |
| MAX_PAGE_CHARS | 100000 | 1–1000000，且不大于总字符上限 |
| MAX_TOTAL_CHARS | 1000000 | 1–5000000 |
| MAX_OUTPUT_BYTES | 8388608 | 1024–33554432，包含 JSONL 协议开销 |

原始 PDF 大小及 SHA 与上传元数据核对。pypdf 7.2.0 的版本标识为 pypdf-7.2.0/text-v1。升级解析器需要单独审核版本行为；已有完整 ready 结果默认保留。

复用 Stage 04B 的父持有 Job 和 CreateProcessW JOB_LIST 原子绑定，禁止先启动后绑定的监督空档。单进程、内存与 kill-on-close 在子进程执行前已生效。只继承 PDF 专用句柄、NUL 标准流和结果传输句柄，不传数据库/JWT 配置；不改变调用方原句柄继承位。

结果通过 delete-on-close 临时文件传输。子进程每次写入前核对总字节；父进程在等待期间额外监控大小，并只做有上限的读取和帧解析，stdout/stderr 指向 NUL，不调用无限缓冲的 communicate。只有退出成功、页码连续、页数/版本正确且结束帧完整才接受结果。父强杀时内核关闭最后 Job 句柄，阻塞子进程退出，PDF/输出句柄及临时传输文件释放。该机制不是完整 OS 安全沙箱。

## 文件与事务顺序

1. 短只读事务授权并取得 Document 的内部存储信息。
2. 取得对象独占 OS 租约；维护清理和其他解析不能取得同一租约。
3. 初次认领短事务遵守 User → Workspace → Member → Document 锁顺序，复核权限、等待旧未决事务、复用完整 ready 或写入新 parse_run_id/processing；确认 ACK 后才提取。
4. 保持文件租约，在不占用数据库连接、不持有事务行锁的阶段运行受限子进程。
5. 最终短事务再次锁定和复核账户、Workspace、修改权限及运行标识，整体插入连续页并与 ready 一同提交。失败结果只有 failed 与固定诊断，没有部分页。
6. 释放租约。Workspace 已被删除时返回不可访问，不回写或重建记录，原 outbox 仍负责无引用 PDF 的恢复清理。

维护沿用文件租约 → cleanup row → 引用读取的顺序；解析不增加 cleanup row 的反向锁依赖。最终事务已知失败会回滚全部页，保留可恢复状态。

任何认领或最终提交 ACK 未确认时，返回固定 503 / Document parse commit outcome is unknown; read status before retrying。不得做补偿删除或强制 failed。先 GET 状态；ready 则复用。后续 POST 拿到空闲租约后通过行锁等待旧事务结局，只有确认不是完整 ready 才重试。数据库不可用时保留状态和页，不猜测提交结果。

## Schema 与降级

新增自包含 revision 20261203_0004，接在 20261201_0003 后；0001、0002、0003 原文不变。

- document_pages：document_id 外键、正页码、非空 TEXT、复合主键和单页硬上限约束。
- documents：可空 parse_page_count、parse_has_text、parse_version、parse_error、parse_run_id，以及页数/版本/错误码约束。
- 不添加运行年龄/心跳字段；恢复依据实际 OS 租约及运行标识。

downgrade 删除全部页文本和解析元数据/诊断，将本阶段认领过（parse_run_id 非空）的文献重置为 pending；上传元数据、原 PDF 和 file_cleanup_tasks 保留。重新升级不会恢复文本，需要主动重新解析。真实降级前需另行审核并备份文本与 DB+文件。

## 离线验证与待原生验收

最终修正后定向回归 **143 passed、0 failed、0 skipped，XML 36.873 秒，退出码 0**；完整后端离线回归 **1722 passed、0 failed、38 skipped，pytest 117.91 秒（XML 117.899 秒），退出码 0**。38 项均为未授权 PostgreSQL 节点；全量另有两条 SQLite 既有表达式索引反射警告。真实父强杀、超时、内存和输出上限、文本页码、权限、提交未知、迁移往返及原上传/清理回归已覆盖。各重叠运行不相加。完整证据位于 PaperPilot-Workspace/reports/stage-04c-20261203-000238。状态 PASS_OFFLINE_READY_FOR_INDEPENDENT_REVIEW。

真实进程回归使用实际 PdfReader 和 extract_text，在真实文字已抽取、文件句柄仍打开后进入受控 Event 阻塞，再强杀父进程。内存 SQLite 中预置持久 processing 认领状态，因为它不跨 OS 进程共享；真实父子进程负责文件租约、提取和 Job 生命周期。重试通过正式 API 验证状态恢复，不能将这一组合描述为原生 PostgreSQL 跨进程验收。

测试通过既有物理隔离守卫和网络审计运行，只用内存 SQLite、合成 PDF 和专项临时目录。应用导入路径来自本工作树。复用 Stage 04B 兼容解释器且禁止字节码写入，没有修改原始或历史虚拟环境。

仍需另行授权的原生 PostgreSQL 验收包括：0004 升/降级和约束/索引反射、六表最小权限、Document/Page 批量写入原子性、原 cleanup outbox 锁顺序及 READ COMMITTED 可见性、解析/撤权/Workspace 删除竞争、认领与最终提交 ACK 丢失、跨进程租约和恢复、真实磁盘/进程故障、备份恢复。SQLite 测试不替代这些结论。旧原生守卫继续固定三表/revision 0001，并拒绝 document_pages 和 0004；本轮没有扩大授权、启动/连接 PostgreSQL、执行真实迁移或运维维护清理。

状态：待独立审核。未暂存、提交、推送或创建 PR，未开始 Stage 04D。

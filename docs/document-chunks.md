# Stage 05A：文本 Chunk 与来源追踪

本阶段从 PR #17 合并后的 main 297fce2cf0767627b0e26527b1e7f1b548b69693 继续。
仅使用已经持久化的 DocumentPage，不读 PDF，也不依赖上传存储配置。
不增加前端、OCR、Embedding、LLM、pgvector、RAG 或任务平台；尚未部署。

## 切分与来源契约

切分器 `fixed-codepoint-v1` 按物理页码升序、页内偏移升序切分。
每次窗口最多 chunk_size 个 Python Unicode 码点，推进 chunk_size-chunk_overlap；
到达页尾立即停止。纯空白页或纯空白窗口不输出，含非空白字符的短尾块保留。
仅用 strip 判断有无文本，持久化文本始终使用原始切片，不再清洗或规范化。
因此所有非空白字符都被覆盖，空白页不会改变后续页码。

例如第 3 页 `甲😀乙\nA`，size=3、overlap=1：
ordinal 0 为 page_number=3、[0,3)、text=`甲😀乙`；
ordinal 1 为 page_number=3、[2,5)、text=`乙\nA`。
这些偏移不是字节、UTF-16 或 tokenizer 下标；每块必须满足
`chunk.text == page.text[start_offset:end_offset]`。

## 配置与资源上限

配置使用 `PAPERPILOT_CHUNK_` 前缀，按既有 BaseSettings 惰性加载方式读取。
配置必须满足 size>0、0<=overlap<size，禁止客户端指定。
配置非法为 503；超限明确返回 413，绝不发布截断结果。

| 字段后缀 | 默认 | 硬上限 |
| --- | ---: | ---: |
| CHUNK_SIZE | 1000 | 20000 |
| CHUNK_OVERLAP | 150 | 必须小于 size |
| MAX_PAGES | 2000 | 10000 |
| MAX_PAGE_CHARS | 100000 | 1000000 |
| MAX_TOTAL_CHARS | 1000000 | 5000000 |
| MAX_CHUNKS | 10000 | 50000 |
| MAX_CHUNK_CHARS | 2000000 | 10000000 |
| MAX_RESPONSE_BYTES | 524288 | 1048576 |

页数、逐页字符和总字符限制沿用解析阶段数量级；块数与累计输出字符限制约束 overlap 放大。
另有固定 20000000 码点窗口扫描预算，包含被跳过的空白窗口，避免高 overlap 的空白前缀造成无界计算。
纯空白整页直接跳过；窗口扫描预算恰好达上限允许，再多即拒绝。
源读取先聚合 count/sum(length)/max(length)，再逐页读取有界 substr；
完整物理页必须为 1..parse_page_count，无额外或缺失页，has_text 必须符合既有 strip 定义。
历史 ready 缺少解析版本、run、页数等可信元数据时拒绝生成，不能误认为成功零块。

GET limit 默认 10、范围 1..50，offset 范围 0..50000。
最多读取 50 个、每个不超过 20000 字符的块，并在返回前检查完整 DTO 的 UTF-8 JSON 字节数。
响应超限为 413，客户端可减小 limit；单块超限需调整服务端配置并重建。
POST 摘要字段固定且有界，不返回文本块。

## 数据模型与版本

`document_chunk_generations` 以 document_id 为主键，一篇文献保存一代发布结果。
记录公开随机 result_version、内部 source_parse_run_id、source_parse_version、
有序 page_fingerprints（页码/字符数/每页 SHA-256）、source_fingerprint、
splitter_version、config_fingerprint、chunk_count 和 generated_at。
哈希输入使用有明确结构的规范 JSON（键排序、ASCII 转义、固定分隔符），避免拼接歧义。
源摘要包含物理页码、文本摘要、字符数和总页数；来源 run/version 另行精确比较。
配置摘要包含切分器版本和全部服务端限制，因此修改限制也会使结果过期。
公开 result_version 是独立 UUID，不泄露解析 run。

`document_chunks` 保存 UUID、document_id、result_version、零起始 ordinal、
page_number、start_offset、end_offset 和 text。文献外键、复合 (document_id,page_number)
页面外键和复合生成外键确保来源归属同一文献与当前发布代。
唯一 (document_id,ordinal) 自带索引支持分页；生成表主键支持文献定位。
检查约束限制页码、顺序、字符范围及 text 长度；服务层确保与页面切片逐字相等。
外键 ON DELETE CASCADE 支持 Document/Workspace 删除及页面删除。
页面删除可以保留过期生成元数据，读取时校验失败；新解析完成后可重建。

无生成行=未生成；生成行且 chunk_count=0=成功零块；
生成元数据与当前 ready 来源和配置均匹配=有效，否则过期。
Document.status 始终只表达 PDF 解析状态。

## API、权限与分页

两种方法共用 `/api/v1/workspaces/{workspace_id}/documents/{document_id}/chunks`。
均需有效 JWT 和启用账户；文献查询限定已授权 Workspace。

| 方法 | 权限 | Owner | Admin | Editor | Viewer |
| --- | --- | --- | --- | --- | --- |
| POST | RESOURCE_UPDATE | 允许 | 允许 | 允许 | 403 |
| GET | RESOURCE_READ | 允许 | 允许 | 允许 | 允许 |

POST 无请求体或 `{}`；额外请求字段返回固定 422。
示例响应（UUID/时间为合成值）：

```json
{"document_id":"11111111-1111-4111-8111-111111111111","result_version":"22222222-2222-4222-8222-222222222222","chunk_count":2,"generated_at":"2026-12-03T08:00:00Z","reused":false}
```

GET 初页 `?limit=1` 返回 result_version、chunk_count、offset、limit、next_offset 和 chunks。
后页必须 `?offset=1&limit=1&result_version=<初页结果版本>`；offset>0 缺版本为 422。
建议初页后始终带版本；重建后旧版请求为 409 chunk_version_expired，客户端应从头重新读取。
空结果为 200、chunks=[]、chunk_count=0、next_offset=null。
Chunk 返回 id、ordinal、page_number、start_offset、end_offset、text。
不返回私有路径、存储 key、内部 parse run、源指纹、SQL 或异常栈。
所有响应使用既有 ProtectedRoute 的 Cache-Control:no-store。

## 固定错误契约

错误格式均为 `{"detail":"固定字符串"}`，详情如下。

| HTTP | detail / 条件 |
| --- | --- |
| 401 | Invalid access token：缺失/非法/过期 JWT、禁用或不存在账户 |
| 403 | Insufficient workspace permissions：可访问但权限不足 |
| 404 | Workspace not found：空间/文献不存在、非成员、跨空间及文献归属不符；不暴露存在性 |
| 422 | Invalid chunk input：UUID/分页参数或额外请求字段非法 |
| 422 | chunk_invalid_pagination：offset>0 未绑定版本 |
| 409 | chunk_source_pending / chunk_source_processing / chunk_source_failed：生成时未 ready |
| 409 | chunk_source_invalid：历史 ready 不可信、页码/页数/文本标记不一致 |
| 409 | chunk_not_generated：可信来源尚未生成 |
| 409 | chunk_result_stale：既有生成与当前来源/配置不符、重新解析或块数不完整 |
| 409 | chunk_version_expired：客户端分页版本已被重建替换 |
| 409 | chunk_source_changed：计算期间源或服务端配置变化 |
| 409 | chunk_result_changed：计算期间发布了另一代且当前结果不能安全复用 |
| 413 | chunk_resource_limit：输入、块数、输出字符或扫描预算超限 |
| 413 | chunk_response_limit：完整分页 JSON 超限 |
| 503 | chunk_configuration_unavailable：Chunk 服务配置非法或不可用 |
| 503 | Database is unavailable：数据库连接/操作暂时不可用（沿用现有判定） |
| 503 | Authentication is unavailable：认证配置不可用 |
| 503 | chunk_commit_unknown：事务提交未获确认；保留实际数据库状态并允许幂等重试 |
| 500 | Chunk request failed：其他内部错误，包含已知未提交的插入/元数据失败 |

GET 已有生成但 source 非 ready 时返回 stale；无生成时返回具体 source 错误。
可信源超过资源上限返回 413。旧版分页检查在源校验之前，明确提示换代。

## 事务、竞争与重试

A：按 User -> Workspace -> Member -> Document 取得现有锁，校验权限和可信源，
受限读取快照及旧结果版本；匹配完整结果直接复用，保留 ID/version/generated_at。
事务结束释放连接。B：纯切分在无数据库连接/锁时完成。
C：重新按相同顺序锁定，复核账号、成员权限、文献归属、ready、parse run/version、
逐页源摘要、配置摘要和当前结果版本；第二个相同请求发现已发布同结果时复用。
否则仅允许在旧结果版本仍符合快照时删除旧块、发布完整新块及元数据，并原子提交。

迟到旧来源、权限撤销、账户禁用、删除文献/空间不会回写或复活记录。
重新解析删除旧页面时块级联消失，旧元数据不能通过源与完整性校验。
GET 在同样短事务和锁范围内校验来源并物化全部 DTO，版本、总数、文本和有效性一致；
发布后的重建不会改变已经物化的响应，后续旧版分页明确拒绝。
Workspace 独占锁沿用既有写入协议，读取也使用同一协议以保证一致性，可能降低同空间吞吐量；
后续须在真实 PostgreSQL 验收锁等待与 READ COMMITTED 行为。

插入/元数据更新失败整事务回滚，保留旧代。commit() 开始后的错误沿用既有 unknown 策略，
返回 503，不补偿删除，也不假定一定未提交。客户端后续 POST 会重新锁定并检查实际状态，
已提交则复用，未提交则安全生成。未引入 processing/心跳/文件租约或通用任务表。
现有 cleanup outbox/journal 保持原实现。

## 迁移与验证边界

revision `20261203_0005`，down_revision `20261203_0004`；新增两个表，不改旧表和历史迁移。
旧文献没有生成行，因此初始状态为未生成。
downgrade 只删除 Chunk 与生成元数据，保留 Document、DocumentPage 和 cleanup task。
再次 upgrade 后，通过授权 POST 从已有页面重新生成；丢失的旧 Chunk ID/版本无法恢复。

离线验证包括内存 SQLite 实际迁移/约束/回滚、受控同步交错和故障注入，
以及 PostgreSQL 方言离线 SQL。旧原生数据库守卫仍限三表/revision 0001，并拒绝本阶段新增表和 revision。
SQLite 和故障注入不能代替 PostgreSQL 原生行锁、隔离、竞争和网络中断验收。
真实前端/API/JWT/CORS/HTTPS 集成、部署、代理和存储持久性也仍待单独授权。
后续 Embedding 可以通过公开结果版本和 Chunk ID 绑定来源；本阶段没有实现任何向量功能。

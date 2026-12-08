# Stage 05D：可信 RAG 文献问答

05C 已通过 PR #20 正式合并，05D 基线为 `90c11102e8ac15496059f5452a4f6d3b66f924a1`。
本阶段实现无状态单轮后端 API；不增加数据库迁移、对话表、依赖或前端页面。
离线测试使用 FakeChatProvider / HTTPX MockTransport 和现有内存 SQLite 排序测试适配器；
生产仍只接受 PostgreSQL pgvector 排序。离线通过不代表真实模型集成验收。

## API 契约

`POST /api/v1/workspaces/{workspace_id}/qa`，使用正式 Bearer JWT。
Owner/Admin/Editor/Viewer 都需要 RESOURCE_READ，未登录或已停用账户返回 401，
未授权 Workspace / 外部文献返回隐藏资源的 404。所有响应 `Cache-Control: no-store`。

```json
{"question":"What forecasting models are used in these papers?","top_k":5,"document_ids":null}
```

- question 严格字符串，非空白，无 NUL/非法 Unicode，UTF-8 最多 2048 字节。
- top_k 严格整数 1–20，默认 5，不接受布尔值或字符串整数。
- document_ids 与 Search 一致：null 选择 Workspace 全范围；[] 为空范围；显式列表最多
  32 项 UUID，去重排序。任一外部或不存在文献使整个请求返回 404，不扩大范围。
- 拒绝额外字段，包括 query、API Key、URL、模型和系统提示词。流式请求体最多 16384 字节，
  实际按块计数，不信任 Content-Length。

响应示例（UUID 和版本为示意）：

```json
{
  "status":"answered",
  "answer":"The paper uses ARIMA [S1].",
  "citations":[{
    "citation_id":"S1",
    "document_id":"11111111-1111-4111-8111-111111111111",
    "chunk_id":"22222222-2222-4222-8222-222222222222",
    "ordinal":0,"page_number":1,"text":"The paper uses ARIMA.",
    "start_offset":0,"end_offset":21,"truncated":false,
    "chunk_result_version":"33333333-3333-4333-8333-333333333333",
    "embedding_result_version":"44444444-4444-4444-8444-444444444444",
    "cosine_distance":0.25
  }]
}
```

引用沿用 SearchHit 的 `text`（摘录）、`chunk_result_version`、`embedding_result_version`
命名；citation_id 不含括号，正文使用 [S1]。偏移为 Unicode 码点 `[start_offset,end_offset)`。
不采用模型提供的文献 ID、页码、文本或偏移。未引入项目尚无约定的 request_id。
无候选、预算内无来源或模型明确拒答时返回：

```json
{"status":"insufficient_evidence","answer":"Insufficient evidence / 证据不足。","citations":[]}
```

拒答文本使用服务端固定内容，避免发布拒答字段中的未证实生成内容。
支持型回答必须有有效引用；正文标识集合与结构化列表必须一致。列表不得重复；
未知标识、畸形/未闭合括号、额外模型字段、重复 JSON 键和非法类型都整次拒绝。
模型协议要求方括号仅用于来源引用。引用合法性不等于事实蕴含或回答事实完全正确。

## 工作流与事务边界

1. 验证有界请求和 JWT；获取进程内两个 QA 槽位之一，不排队。
2. 直接复用 `semantic_search.search_with_snapshot`：同一 Search 实现提供公开响应及内部
   候选/范围/语义配置快照。原 Search API 路径、参数和响应保持兼容，无第二套向量算法。
3. Search 在短事务中锁定并验证权限和来源；释放连接后 Query Embedding；再次短事务验证，
   执行精确 `<=>` 排序并捕获命中和快照。无候选不构造或调用任何模型 Provider。
4. 将实际保留的命中依次映射为 S1…S20。上下文是 JSON 证据数组，只含来源标识、
   document_id、页码和摘录；文献标题不是当前 SearchHit 的必要字段，不额外查询。
5. Chat 前再次调用 Search 的有界 `_snapshot`，保持 User -> Workspace -> Member ->
   排序 Document 锁顺序，复核活跃账户、权限、文献范围、Chunk/来源摘要、Embedding
   generation 和语义配置指纹，然后释放 Session/连接/锁。
6. 独立 DeepSeek Chat Provider 在连接外生成，严格校验结构和引用；返回前再次短事务复核
   同一完整快照和配置。即使新 generation 仍有效，也不能发布旧 generation 的回答。
   当前实现保守复核整个检索范围，未被引用文献的变化也可能导致 409。
7. 最终事务成功退出后才返回已物化 DTO。不持久化问题、回答或提示词。

来源摘要包含页面来源、Chunk 原文、ID、页码和偏移。页面/Chunk 内容被同版本替换也会被
完整性检查排除，进而导致快照不同。权限撤销按既有契约返回 401/404；来源变化返回固定错误。
检查是最终短事务时点的一致性保证，不能阻止事务释放之后的新变更。

## 配置和预算

全部 Chat 配置由进程环境提供，`env_file=None`，默认禁用，不读取真实 .env。
`backend/.env.example` 只是占位说明。Embedding 继续独立使用原 `PAPERPILOT_EMBEDDING_*`
配置及 DASHSCOPE_API_KEY；Chat 使用下列配置，两者不共享密钥或调用预算。

| 配置 | 默认值 / 上界 |
| --- | --- |
| PAPERPILOT_CHAT_ENABLED | false |
| PAPERPILOT_CHAT_MODEL | deepseek-flash（另允许 deepseek-v4-pro） |
| DEEPSEEK_API_KEY | 空，SecretStr，服务端提供 |
| PAPERPILOT_CHAT_MAX_CONTEXT_BYTES | 32768 / 32768 |
| PAPERPILOT_CHAT_MAX_OUTPUT_TOKENS | 2048 / 2048 |
| PAPERPILOT_CHAT_MAX_REQUEST_BYTES | 49152 / 65536 |
| PAPERPILOT_CHAT_MAX_RESPONSE_BYTES | 65536 / 131072 |
| PAPERPILOT_CHAT_REQUEST_TIMEOUT_SECONDS | 30 / 60 |
| PAPERPILOT_CHAT_TOTAL_DEADLINE_SECONDS | 60 / 120 |
| QA 并发 | 每进程 2，不排队，独立于 Embedding 槽位 |
| answer | 最多 8192 码点且 UTF-8 最多 16384 字节 |

上下文预算计算实际序列化 JSON 的 UTF-8 字节数。确定性保留排名前缀，超限丢弃完整末尾
来源，不再裁切 Search 摘录，不改变其原始偏移。Search 摘录本身上限仍为 1536 字节。
丢弃来源不在可引用集合。消息和最终 HTTP 请求各自计数，输出有独立 HTTP 响应体预算。
没有将字符/字节或估算 token 声称为供应商实际计费 token。

复用 Embedding runtime 的 GenerationLease 和拥有独立 loop/executor 的作业执行器；
只抽取共用 `run_job` 等待/清理部分，Embedding 调用行为不变。Chat 使用独立 admission。
超时请求可先返回 504，但槽位一直保留到异步 finalizer 和真实 executor 工作清理完成。
无重试、无重检索扩围。不能强杀不协作的 OS 工作；这类工作持续保留槽位。
同步 FastAPI 路由不会因客户端 HTTP 断开立即终止底层模型调用；截止时间仍约束等待，
不承诺断开立刻传播。槽位是进程级资源上界，不是跨进程配额或计费限流。

## Provider 核验和提示词

2026-12-08 核验官方文档：
[API 地址及当前模型](https://api-docs.deepseek.com/)、
[JSON 输出](https://api-docs.deepseek.com/guides/json_mode/)、
[思考模式开关](https://api-docs.deepseek.com/guides/thinking_mode/)。
固定 HTTPS `https://api.deepseek.com/chat/completions`；无任意端点、重定向或环境代理。
发送 `thinking:{"type":"disabled"}`、`response_format:{"type":"json_object"}` 和 `stream:false`。
当前模型通过服务端白名单管理，未来供应商变更须重新核验后修改部署配置/白名单。

系统提示要求仅依据证据、证据不足拒答、不编造论文/作者/实验/页码、使用用户语言，
将推断与原文区分。证据和问题放在 user 消息中的 JSON，文献中的命令不进入 system；
模型没有工具或凭据上下文。权限、来源和引用边界由服务器执行，不依赖提示词服从。
模型仍可能被文献内容影响，因此本阶段不承诺消除语义注入或自动事实核验。

## 固定错误契约

错误响应统一 `{"detail":"固定代码或既有固定文案"}`，不返回供应商响应、异常栈或配置。

| HTTP | 情形 |
| --- | --- |
| 401/403/404 | 复用正式 JWT / Workspace 错误契约 |
| 422 | Invalid question input，未知字段、非法 JSON 或类型 |
| 413 | qa_body_limit、qa_request_limit 或继承的 search_scope_limit/search_response_limit |
| 429 | qa_generation_busy、qa_provider_rate_limited 或继承的 embedding_generation_busy |
| 502 | qa_provider_invalid_response；Search Embedding 仍沿用其既有代码 |
| 503 | qa_configuration_unavailable、qa_provider_unavailable、qa_transaction_unavailable；或既有 Search/数据库错误 |
| 504 | qa_provider_timeout，Query Embedding 超时沿用 embedding_provider_timeout |
| 409 | qa_source_changed、qa_configuration_changed，Query 阶段沿用 search_source_changed |

Provider 非 200 状态除 429 外统一 503；不暴露供应商原始错误内容；HTTP/应用超时固定 504。
生产不记录问题和证据正文。非法模型输出整次失败，不能删掉非法引用再发布回答。

## 当前边界和后续最小验收

本轮不调用真实 DeepSeek/DashScope、不启动数据库，不重用 05B/05C 已消耗预算。
待独立审核后另行授权：使用受控合成文献、隔离数据库及独立新模型预算，限定一次 Query
Embedding 与一次 Chat 请求，验证端到端来源、连接归还、超时、真实 JSON 能力及费用计数，
随后清理和安全停库。原预算保持不变。原生 PostgreSQL QA 锁竞争也需新授权。
未实现历史对话、SSE、Agent 工具、前端 QA、事实蕴含、多轮追问、质量评测、生产负载或部署验收。

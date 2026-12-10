# Stage 07C-1 生产准入与统一运维

[English](production-admission.md)。本文覆盖本阶段新增配置及运维契约，优先于旧阶段注册、迁移说明。当前仅验收隔离本地 Linux 和 Fake Provider；尚未验收云主机、公网 HTTPS、生产供应商连接及实时价格。

## 身份与迁移

迁移 `20261210_0007` 的父版本为 `20261203_0006`，新增 `admission_invites`、`admission_accounts`、`admission_counters`、`admission_controls`、`model_calls`、`admission_rates` 六表。保留原用户和业务数据；原用户使用普通成员限额。演示资格只限制个人，不赋予任何 Workspace 权限；每人独立邀请、账户，通过原 RBAC 创建独立 Workspace。登录、旧 JWT 鉴权及模型准入均检查过期或撤销。降级仅删除新增表，但会丢失预算和审计记录，禁止用于重置线上预算。

注册默认 `closed`，`invite_only` 要求有效随机邀请码。开发测试可显式 `open` 或关闭准入，但生产启动拒绝。邀请码只存 SHA-256 摘要；兑换行锁、次数消耗和用户创建在同一事务。维护 CLI 提交成功后仅展示一次原文，须私下传递，不记录输出、不放入 URL、日志或报告。前端仅在注册 JSON 中提交，不持久化。演示资格默认七天、每日 Embedding 5/Chat 2，还受普通用户上限约束。撤销不会删除私有数据，也不会授予维护者跨 Workspace 权限。

## 配置与可信来源

Compose 使用 `.env.production.example`；直接运行后端使用 `backend/.env.example` 的 `PAPERPILOT_ADMISSION_*` 进程变量，不自动读取真实 dotenv。以下均为有限默认值：

| Compose 变量 | 默认及含义 |
| --- | --- |
| REGISTRATION_MODE / REAL_MODELS_ENABLED | closed / false |
| USER_EMBEDDING_CALLS / USER_CHAT_CALLS | 每用户 UTC 日 20 / 5 |
| GLOBAL_EMBEDDING_CALLS / GLOBAL_CHAT_CALLS | 全局 UTC 日 200 / 30 |
| LIFETIME_MODEL_CALLS | 累计预占 Provider 尝试 1000 次，不按日重置 |
| DAILY_MODEL_INPUT_BYTES | 全局每日预占 UTF-8 输入 2000000 字节 |
| MODEL_INPUT_BYTES / MODEL_OUTPUT_TOKENS | 单次 65536 字节 / 最大输出 512 Token |
| MODEL_CONCURRENT_CALLS | 活动预占准入阈值 2；QA 顺序阶段的窄范围例外见下文 |
| RATE_WINDOW_SECONDS / RATE_MAX_ROWS | 固定窗口 60 秒 / 最多 10000 行 |
| RATE_REGISTER / RATE_LOGIN | 每来源每窗口 3 / 10 |
| RATE_UPLOAD / RATE_PARSE / RATE_EMBEDDING | 每认证用户每窗口 5 / 5 / 5 |
| RATE_SEARCH / RATE_QA | 每认证用户每窗口 15 / 5 |
| APP_SUBNET / CADDY_APP_IP | 172.30.71.0/24 / 172.30.71.10；每项目选不冲突网段 |

零、无限或非法数值失败关闭。真实模型还需 Provider enabled、`REAL_MODELS_ENABLED=true`、持久化 all 和对应类别开关同时开启。迁移及恢复均默认关闭。生产拒绝不安全注册/代理策略、自动重试、超出准入上限的已启用 Chat 输出配置及 Fake Provider。

Caddy 用真实连接来源覆盖 `X-PaperPilot-Client-IP`，清除客户端转发头。后端只信任显式 Caddy 内网 `/32` 来源的单个该头，忽略不可信 X-Forwarded-For/X-Real-IP；新增 CDN/代理须重新配置和验收。来源、用户及分类使用带密钥哈希，不长期保存原始 IP。PostgreSQL 跨进程串行保护限流，超限返回 429/Retry-After；准入数据库不可用时失败关闭。请求时清理旧窗口并限制总行数；CLI `prune` 清理过期限流桶、90 天前日计数、180 天前可清理的已结算账目，保留累计预算、未结算和待核对记录。需自行安排同部署身份的定时维护，本轮未增加调度器。

## 计费保护契约

API 请求数、Chunk/批次对象数、Provider HTTP 尝试数、UTF-8 字节、预留最大输出 Token、供应商报告 usage 分开记录。文献每个 Embedding 批次、Search Query、RAG Query、Chat 各消耗一次尝试。QA 在任何 Provider 调用前预占两个阶段，Chat 按最大请求/输出边界保守预留；没有证据无需 Chat 时可释放确认未发出的预占。生产重试为零，底层 HTTP 需要内部一次性许可。外部调用期间不持有数据库事务。

先提交 `reserved`，调用前再提交 `possibly_sent`；成功为 `succeeded`。确定的供应商失败为 `failed_may_bill`；超时、取消及模糊结果为 `reconcile`。进程崩溃或结算失败保留 `possibly_sent`。这些可能发送的状态均不退预算。仅能证明未发送的 `reserved` 可转为 `released_unsent` 并原额归还。重启不清空、不自动重试，未结算记录继续占并发和预算，须停 worker 后维护核对。合法且有界的供应商 Token usage 仅为可选元数据，缺失或异常即未知，不用于冲减预占；次数及边界不是精确货币账单，本轮没有伪造价格表或费用。

UTC 日窗口按每条尝试的**预占时间**确定，不按发送或结算时间。跨午夜不迁移或退还预占；QA 跨日预占时两阶段可能属于不同日期。这是准入账本，不冒充供应商账单日期。

QA 共享执行名额的例外范围有限：仅第二个顺序 Chat 阶段在准入时排除其已验证的兄弟 Query 预占；同一 QA 的两个 Provider 不并行执行。其他请求仍统计所有 `reserved`/`possibly_sent`，包含该 QA 的两条记录，因此可能暂时少用并发容量，不保证“每个 QA 始终只占一行”。阈值 1 允许一个 QA 成对预占，但阻止其他普通调用或第二个 QA。阈值 2 可容纳普通调用与 QA；若 QA 先占两行，其他调用须等某阶段结算。新增真实 PostgreSQL 混合并发及阶段边界测试验证该保守语义，不重构已审核记账设计。

`GET /api/v1/admission/me` 只返回本用户 Embedding/Chat 限额、已用、开关及 UTC 重置时间，不泄露全局预算或其他用户。`GET /api/v1/auth/policy` 只返回注册模式。前端任务完成刷新额度，支持手动刷新、过滤旧账户/Workspace 异步结果，对 429 和模型关闭显示明确提示，不自动重试收费操作。

## 运维入口与维护 CLI

所有操作在同一规范工作树使用相同 project、env-file、mode。`--mode production` 对 config/build/start/status/logs/migrate/backup/restore/stop/clean 一律使用基础加 production 配置；development 是旧本地默认模式，acceptance 独立。production 的 `--local-simulation` 仅用于显式回环 HTTP 演练；真实授权部署去掉该参数，配置域名及 ACME。演练通过不代表公网 TLS 通过。

```text
python deploy/manage.py config --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG
python deploy/manage.py build --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG
python deploy/manage.py start --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG
python deploy/manage.py status --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG
python deploy/manage.py logs --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG
python deploy/manage.py migrate --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG
python deploy/manage.py backup --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG --backup-dir NEW_PRIVATE_BACKUP
python deploy/manage.py restore --mode production --project DIFFERENT_NEW_PROJECT --env-file NEW_PRIVATE_CONFIG --backup-dir VERIFIED_BACKUP --confirm DIFFERENT_NEW_PROJECT
python deploy/manage.py stop --mode production --project YOUR_PROJECT --env-file PRIVATE_CONFIG
```

维护命令统一经过主机入口，保证单次解析的项目、内核锁、派生部署身份、Compose 文件集及配置一致，无公开管理 API，不提升运行角色。`--cli` 须放最后，其后参数归维护 CLI：

```text
python deploy/manage.py admission --mode production --project paperpilot-YOUR_PROJECT --env-file PRIVATE_CONFIG --cli invite-create --purpose demo --hours 24 --uses 1 --demo-days 7 --embedding 5 --chat 2
```

同前缀执行 `invite-list`、`invite-revoke INVITE_UUID`、`demo-revoke USER_UUID`、`status`、`calls`、`prune`。禁止记录创建邀请的输出。紧急执行 `models all disable`；也可 `models embedding disable` 或 `models chat disable`。持久开关阻止新准入并在发送前复核，无法撤销已经获准/发出的请求；停止全部写服务才能终止在途活动，再检查未结算记录。

恢复后保持模型关闭，先核对备份之后供应商及外部消费，再用 `reconcile-lifetime --at-least CONSERVATIVE_TOTAL` 只增不减累计底线；同时核对日用量、邀请码和演示资格的备份后变化，CLI 无法重建丢失的外部事实。日快照低估时等待新 UTC 日或另行审核策略。全部 worker 已停止时，执行 `reconcile-call CALL_UUID --workers-stopped` 将活动记录转为保守待核对且不退预算。完成下文主机 `recovery-confirm` 确认并核对有限配置、预算和资格后，明确执行 `models embedding enable --reconciled`、`models chat enable --reconciled`、`models all enable --reconciled`。该标记是维护者确认，不是供应商账单自动校验。

## 恢复预检、互斥和空间

每个 manage 操作只解析一次参数，在获取锁前拒绝重复值参数（包括相同项目重复）、非法项目及缩写歧义，支持 `--project=paperpilot-name`。同一个已校验项目用于锁及 Compose 命令，渲染后的项目、部署身份和只读状态挂载再次核验。“规范工作树根路径＋项目”内核锁跨模式互斥，不同项目隔离。Windows msvcrt/Linux flock 在实际持锁进程退出后释放；遗留空文件不代表占用。裸 Docker、另一工作树/主机和外部数据库写入不在锁保护中，但直接后端启动、模型启用和发送仍独立检查恢复屏障。

## 持久化恢复安全屏障

`manage.py initialize` 或首次 `start` 只有确认项目数据库/PDF 卷不存在才创建 `.runtime/recovery/PROJECT/state.json`。主机使用受保护目录（Windows ACL 或 POSIX 写权限），后端只读挂载为 `/run/paperpilot-recovery`。`PAPERPILOT_DEPLOYMENT_PROJECT`、由规范工作树根及项目派生的 `PAPERPILOT_DEPLOYMENT_ID`、`PAPERPILOT_RECOVERY_STATE_DIR` 为内部部署设置，由 manage 注入并核验，不是供应商秘密。禁止任意设置身份、复制其他部署状态或删除重建。状态缺失、格式错误或身份不符失败关闭；已有数据卷或已初始化目录不能静默重新接管，须保留证据并使用不同空项目。

恢复在停写和任何破坏性动作/降级前，将 `restoring` 状态原子写入并刷盘，状态不在数据库或 PDF 卷中。分阶段标记 pg_restore、迁移、模型关闭、PDF 导入、一致性检查。捕获异常保存 `failed`；强制终止保留 `restoring` 和最后阶段标记。旧 dump 无法覆盖该文件，应用及容器重建后仍有效，普通 start 不会清除。后端启动、每次业务 HTTP 请求、模型 CLI enable、预占、发送前及真实传输许可均拒绝未完成恢复；健康接口存活不等于业务就绪。

Windows 原子替换只对共享/访问冲突做最多八次、有界等待的重试。永久失败保留上一次持久屏障并失败关闭，不以进程内成功替代，不删除状态。诊断阶段是最后成功落盘的标记，不证明被中断命令已经完成。

只有数据库恢复、迁移、PDF 导入、版本/行数/文件一致性全部成功，且重新查询确认三项模型开关均关闭后，才持久化 `verified`。此时允许受控业务启动，但模型保持关闭。注册被强制关闭，模型 enable/发送继续被额外阻止，直到主机明确确认准入核对完成。不会自动删除源、备份或部分目标；不宣称数据库与 PDF 有跨介质原子事务。

中断后使用 `python deploy/manage.py recovery-status --mode production --project PROJECT --env-file PRIVATE_CONFIG` 及同项目 logs/status 诊断，保留失败目标状态与数据并停服。`restoring`/`failed` 不允许确认；不得删除状态或普通 start 重试部分目标。修复原因后恢复到另一个新建空项目；正常恢复自行完成全部验证并写 verified，之后 start 才允许且模型仍关闭。

账户核对期间保持入口私有或受限。旧备份除消费外，还可能回退邀请码使用次数、邀请撤销、演示资格撤销/期限变更和用户状态。与外部保留审计核对；无法确认有效的恢复邀请码和演示资格一律保守撤销，核对后才发新的个人邀请。不确定时保留 `REGISTRATION_MODE=closed`。核对供应商/外部消费并提高累计底线，按前文核对日用量或等待新 UTC 日。程序不能重建丢失的外部事实。

三项模型开关仍关闭且预算、账户准入都已核对后执行：

```text
python deploy/manage.py recovery-confirm --mode production --project PROJECT --env-file PRIVATE_CONFIG --confirm PROJECT --reconciled
```

此命令仅确认 **verified** 恢复，解除额外的注册/模型准入保持；不会打开数据库模型开关。仍需经 `manage.py admission ... --cli` 明确逐项 `models ... enable --reconciled`。确认参数只表明维护者承担核对，不是自动对账。部署时必须保留状态目录并备份其配置；scoped clean 不清除该状态，删除状态不是支持的恢复动作。本轮是本地 Linux 故障边界测试，不是公网生产事故验收。

恢复在停写前校验准确 confirm、项目/数据库身份、严格 Manifest、普通文件、流式 SHA-256、私有验证快照、完整 PDF 只读归档和可用空间。快照精确源文件总量加 64 MiB；私有卷和数据库分别估算归档/转储五倍加 64 MiB。数据库膨胀和并发磁盘使用无法精确预测，不保证绝不耗尽。停写前后各检查目标空库/空卷，仅容许四行关闭的初始控制项。100 MiB 单对象、2 GiB 总量、100000 对象及路径/链接防护不变。

schema-6 旧备份恢复到空 schema-7 目标时，仅在两次空目标校验后删除目标新增空表，恢复旧数据再升级到 7；Manifest 只包含部分新增表时停服前拒绝。新备份保留账本及计数，两种恢复均强制关闭模型。核验版本、行数和全部 PDF 哈希；旧备份只允许新增表为空及四个关闭控制项的差异。破坏性恢复后失败记录部分状态并保持停服；备份也保持停写，须明确 start。不得利用旧备份重置消费。

正式公网前仍需授权服务器/域名/DNS/TLS，配置独立强秘密、有限额度及 Provider 输出边界、供应商侧费用保护，核对预算，准备独立邀请，另行授权真实价格/连接验证，并安排备份保留及监控。本阶段真实模型调用为零。

# Stage 07 部署与运维指南

Stage 07C-1 当前操作请先阅读[生产准入与统一运维](production-admission-zh.md)（[English](production-admission.md)）。迁移 head 现为 `20261210_0007`，注册默认关闭，模型需有限预算、显式真实开关及持久开关共同开启。下文保留 Stage 07 历史结果；所有正式运维命令须加 `--mode production` 并使用同一 project/env-file。恢复预检已移至停服前，停服后再次校验空目标，且恢复后强制关闭模型；预算核对和重新启用步骤以新指南为准。

集中整改新增数据库之外的持久化恢复屏障：未完成恢复禁止普通启动、业务访问及模型启用/发送。首次部署须由 manage 在无现有数据卷时初始化；缺失状态不能静默重新生成。正常恢复 verified 后允许受控启动，但注册与模型准入仍须经预算/账户核对及 `recovery-confirm`，数据库开关保持关闭。项目参数只解析一次，锁与 Compose 使用同一已校验项目，重复项目被拒绝。详细诊断和安全操作见新指南，禁止删除状态绕过屏障。

Docker Desktop、WSL2 及 Hypervisor 环境问题已解决。2026-12-10 已完成真实 Linux 容器核心验收：17 项 Linux 存储专项测试、PostgreSQL/pgvector、完整科研工作流、重启持久化及数据库/PDF 正常备份恢复均通过。Stage 07 使用隔离 Fake Provider，真实 DashScope 调用为 0，真实 DeepSeek 调用为 0。历史状态为 `PASS_STAGE07_CONTAINERIZATION_READY_FOR_REVIEW`，后续独立审核给出条件通过；Stage 07B-R 集中整改的实际结果见新的整改报告。

本地容器验收不等于公网正式上线：尚未部署实际云服务器，未验证公网域名、DNS、TLS 或 HTTPS。正式生产部署需要后续明确授权。

## 架构及前置条件

浏览器 → Caddy → Next.js standalone；`/api/v1/*` 保留前缀转发 FastAPI。后端使用 PostgreSQL 17 / pgvector 0.8.7 及 `/private` 私有 PDF 卷。migrate 单次任务使用非超级用户 schema owner，API 使用独立 `paperpilot_app`。数据库和应用网络为 internal；只有 Caddy 映射 `127.0.0.1:8080`，不发布数据库、后端或前端端口。

需要 Docker Linux Engine、Compose **2.24.4+**（支持 `!override`）、镜像 Registry 网络，以及主机浏览器演练所用 Python 3.11+、Node 24、锁定前端依赖。Windows 使用已安装 Edge；Linux 需可用的 Playwright Chromium 和其系统库。不要把 Windows node_modules 复制进 Linux。

16GB 主机应保留主机内存余量，顺序构建并设置 `COMPOSE_PARALLEL_LIMIT=1`。Next worker 限制为 2；容器有内存/PID/临时目录/日志轮转上限。历史真实 Docker 验收已核对这些配置，本轮继续复用构建缓存，不擅自停止无关用户服务。

基础镜像为 Python 3.11.14 slim bookworm、Node 24.21.0 bookworm slim、Caddy 2.10.2 alpine、pgvector 0.8.7 pg17 bookworm。本轮已在官方 Registry 查得并固定 manifest digest，不使用 latest。固定摘要用于重现，后续安全更新需重新核验，不能无限期冻结过期镜像。

参考：[pgvector 官方项目](https://github.com/pgvector/pgvector)、[Compose 文档](https://docs.docker.com/compose/)、[Caddy 代理文档](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)。

## Windows 本地启动

只在已安装并启动 Docker Desktop、选择 WSL2 后端与 Linux 容器模式之后执行：

```powershell
Set-Location -LiteralPath 'C:\Users\梁博\Desktop\PaperPilot-Workspace\worktrees\paperpilot-stage-07'
docker version
docker compose version
python deploy/init-secrets.py .runtime/secrets
Copy-Item -LiteralPath .env.production.example -Destination .runtime/local.env
python deploy/manage.py config --project paperpilot-stage07 --env-file .runtime/local.env
python deploy/manage.py build --project paperpilot-stage07 --env-file .runtime/local.env
python deploy/manage.py start --project paperpilot-stage07 --env-file .runtime/local.env
```

访问 `http://127.0.0.1:8080`。如端口被占用，只改本轮 local.env 的 HTTP_PORT。SECRET_DIR 的相对路径以 Compose 项目目录解析，也可填显式绝对路径。使用唯一项目名，不使用历史数据库或真实 `.env`。

`init-secrets.py` 仅接受不存在的新目录，生成随机 admin/owner/app 数据库密码和 JWT key，两个供应商 key 文件为空且模型默认关闭。不打印秘密。Windows 设置仅当前用户与 SYSTEM 的 DACL；Linux 目录为 0700。不同容器 UID 需要读取各自的本地文件型 secret 挂载，因此文件本身可读，但宿主机父目录私有、各服务仅挂载所需文件且只读。不要将秘密移出私有目录或放入 Git、镜像、NEXT_PUBLIC、普通日志、备份说明或审核 ZIP。

`.runtime` 已被 Git 和 Docker context 排除。本机 Docker、WSL2 和 Hypervisor 已就绪，本轮直接复用，不重新安装或修改这些组件。新主机仍须独立核验实际 Linux Engine，不能仅凭 `wsl.exe` 存在判断环境可用。

## Linux 与生产环境配置

先完成下述隔离演练，再在未来独立上线授权中使用服务器。Stage 07C 可从 2–4 vCPU、4–8GB RAM、足够的加密 SSD 与独立备份空间开始；实际容量由 PDF、解析并发和访问量决定。本轮不采购云资源。

Linux 同样运行 init-secrets 和 manage 命令。API UID/GID 为 10001；permissions 单次任务只设置 `/private` 卷根属主及 0700，不递归接管未知历史文件。不用 chmod 777 绕过错误。

| 配置 | 契约 |
|---|---|
| 数据库 | 内部 postgres:5432；独立新卷；admin、owner、app 三套随机秘密 |
| 迁移 | 显式 migrate 任务；非超级用户 owner；revision `20261203_0006`，字段 `vector(1024)` |
| JWT | 32 随机字节的十六进制 key；issuer 固定 `paperpilot-researchops`，audience 固定 `paperpilot-api`，不修改已有契约 |
| PDF | `/private` 非静态目录；仅通过带 Bearer 的授权 API 下载 |
| CORS | 同域默认空 allowlist；额外来源必须逐项填写，不填通配符 |
| Host | ALLOWED_HOSTS 为实际域名及健康检查地址，拒绝 `*` |
| 代理头 | 默认不信任 forwarded headers；未来若需要真实客户端 IP，先定义可信代理边界 |
| 模型 | 独立显式启用、运行时 secret、零重试；本轮不配置真实 key |
| 日志 | API access log 关闭，Caddy 不记录访问日志；禁止正文/Authorization/key，容器日志有轮转 |

生产入口拒绝测试/Fake 标志、缺失秘密、错误应用角色及不安全私有目录。production 镜像不包含 offline.py 或测试目录。不要绕过入口启动未验证命令。密钥通过 `*_FILE` 进入进程内存，不能作为构建参数。

## 前端、代理及 HTTPS

浏览器默认使用相对 `/api/v1/*`，不访问 backend:8000、postgres 或浏览器自己的 localhost:8000。NEXT_PUBLIC 在构建时固定；启动容器后改环境变量不能修改 Bundle。Dockerfile 强制 API base 与 test flag 为空，使用 npm ci、多阶段构建、standalone/static/public 和非 root 用户。原生分端口开发须显式指定公开 API base 或使用同域代理。

Caddy 保留 API 前缀，允许 22MB HTTP 请求体，代理超时 360 秒匹配现有有界操作，添加 nosniff、no-referrer 等响应头；没有公开私有文件目录。默认仅本地 HTTP。

`compose.production.yaml` 与 `Caddyfile.production` 是未来域名/ACME 示例，需实际 DOMAIN 与 ACME_EMAIL。生产覆盖仍保留回环映射；真正上线必须另外授权并配置公网 ingress、防火墙、80/443 和 ACME 可达性。仅叠加示例不代表已完成公网 HTTPS。不要本地使用 example.invalid 申请证书。本轮没有申请证书或部署公网。

## 健康、迁移、日志、停止与回滚

`/api/v1/health` 表示存活；`/api/v1/ready` 查询数据库；容器入口的 `/api/v1/storage-ready` 检查私有目录与锁。健康检查不调用模型。backend health 同时要求数据库和存储就绪。

start 等待数据库健康及 migrate/permissions 完成，不让多个 API worker 自动并发迁移。升级前先备份；人工显式迁移可在准确项目/配置下 `docker compose ... run --rm migrate`，不得指向历史环境。

```powershell
python deploy/manage.py status --project paperpilot-stage07 --env-file .runtime/local.env
python deploy/manage.py logs --project paperpilot-stage07 --env-file .runtime/local.env
docker stats --no-stream
python deploy/manage.py stop --project paperpilot-stage07 --env-file .runtime/local.env
```

后端有 35 秒退出宽限，解析 worker 会被回收。只操作准确项目，不运行 system/volume prune，不停止无关 Docker Desktop 服务。回滚使用上一组已核验镜像摘要和相匹配的数据库/PDF 备份；不先覆盖原环境、不自动执行未经验证的 downgrade。

## 备份与恢复

`manage.py backup` 停止 Caddy 和全部 API 写入，再产生 pg_dump custom 格式和受安全文件检查约束的 PDF 归档，记录二者哈希、所有私有文件哈希及数据库行数。备份目录私有。完成或失败后写服务均保持停止，需显式 start 恢复业务。

```powershell
python deploy/manage.py backup --project paperpilot-stage07 --env-file .runtime/local.env --backup-dir .runtime/backup-001
```

恢复必须针对**不同的新项目**，先生成新秘密、相同 DB 名和空数据库/卷。按下列顺序执行，任何前置失败都不得执行破坏性数据库恢复或目标私有卷写入：

1. 严格读取 Manifest，拒绝重复 JSON 键、类型错误、非法身份及哈希；`files` 必须恰好包含 `database.dump`、`private.tar`。两个文件必须为无链接的普通文件，路径祖先不得是符号链接或 Windows reparse 对象。
2. 使用固定 1 MiB 缓冲区流式计算两个完整 SHA-256，同时复制到具有私有权限的临时快照。检查打开前后文件身份与修改时间；后续恢复只读取已校验的快照，原始备份保持不变。
3. 对快照中的 `private.tar` 完整只读预检，不打开目标存储，不写 `.gate` 或对象。读取全部实际对象数据、填充及结束标记，检查对象哈希与 Manifest 一致；拒绝路径穿越、绝对路径、符号/硬链接、特殊对象、扩展类型、重复名称、非法名称、截断、声明长度异常和非零尾随数据。
4. 核验源项目与目标项目不同、数据库名称相同，目标所有业务表为空且目标私有卷无对象。不得复用历史数据库或绕过空目标检查。
5. 执行数据库恢复，然后按同一套对象验证规则安全导入 PDF 归档，不调用 `extractall`。
6. 比对迁移版本、所有业务表行数和所有私有对象哈希，再显式 `start`，完成实际登录、文献、向量和 PDF 下载验收。

导出、预检、导入共享 `backend/deploy/archive_contract.py` 中的容量及名称契约，上限均包含边界：单对象 100 MiB、累计对象数据 2 GiB、100,000 个对象。只接受现有私有存储名称（32 位小写十六进制加 `.pdf`、`.part`、`.lease`）和普通文件，`.gate` 不导出。导出阶段先检查对象清单与容量，再流式读取；只读预检与导入复用同一解析器。默认值不能通过删除防护来扩大；测试可注入小上限。

应用默认 1 GiB 配额由 `LocalStorage` 对同一配置存储根中的 `.pdf` 与 `.part` 累计计算，因此是该存储根的文件数据配额，不是单 Workspace 配额。默认单实例通常共享一个 `/private` 根。备份额外包含 `.lease`，其 2 GiB 是归档中所有对象的累计上限；增加应用根配额或积累大量 lease 可能触发备份上限，必须据实处理，不能宣称任何存储配置都能导出。

备份目录必须新建且私有。导出、只读预检、哈希和行数检查全部成功后，才将临时 Manifest 原子重命名为 `manifest.json`。导出超限或读取失败只留下不完整诊断产物，没有成功 Manifest；写服务保持停止，禁止将该目录视为可恢复备份。保留已有备份，检查原因后使用新的备份目录重试。

```powershell
# 先为这个新项目建立独立配置和空环境
python deploy/manage.py restore --project paperpilot-stage07-restore --env-file .runtime/restore.env --backup-dir .runtime/backup-001 --confirm paperpilot-stage07-restore
```

恢复后必须通过实际 API 登录、读取恢复文献、校验 PDF 和 pgvector。历史容器正常备份恢复已经真实完成；本轮对新版恢复逻辑重新执行正常及异常备份定向复验，结果以本轮机器证据为准。文件存在或工具打印字节校验完成不等于完整恢复成功。

PostgreSQL 与文件系统之间没有跨介质原子事务。数据库恢复开始后，PDF 导入或一致性检查失败会记录 `RESTORE_STATE`：已完成阶段、失败阶段、数据库是否已恢复及 `partial_restore`。整体状态为失败，backend/Caddy 保持停止，不自动删除源项目、原始备份或执行破坏性回滚。保留日志与目标环境供诊断；核验备份后，经明确选择另一个全新空项目重新恢复。部分恢复的目标不能绕过空目标保护直接重试，也不能直接启动对外业务。

## 零收费完整容器演练

`compose.acceptance.yaml` 使用单独 acceptance 镜像，仅替换模型 Provider，前端不拦截或伪造业务响应；实际 API/JWT/RBAC/Linux 文件/PostgreSQL/pgvector 均正常执行。Fake 固定单位向量只用于集成验收，不代表语义质量。验收网络移除 backend egress，进程只允许数据库地址，禁止真实供应商 key。

需要重新执行当前 Stage 07C-1 隔离验收时，从项目根执行（需要专属回环端口和不冲突的 10.231.71–74.0/24 网段）：

```powershell
npm --prefix frontend ci --no-audit --no-fund
python deploy/acceptance.py --evidence-dir .runtime/evidence-001 --port 8098
```

当前脚本要求真实 Linux Engine，顺序创建四个本轮独立项目及随机合成秘密。执行准入/运维定向测试、真实 PostgreSQL 并发及迁移往返，浏览器经 Caddy 完成受邀注册→Workspace→PDF→解析→Chunk→Fake Embedding→真实 pgvector Search→Fake QA→Citation→鉴权 PDF→切换→退出；验证双用户预算、拒绝零发送、未结算崩溃状态及重启，再分别恢复新版备份和 schema-6 旧备份。历史 17 项存储专项结果不冒充本轮重跑结果。

最后只删除本次创建的项目/卷；清理成功后删除其合成秘密与备份，失败保留私有运行目录供诊断，绝不纳入 ZIP。镜像标签可依据资源清单另行精确清理，禁止全局 prune。实际测试结果和早期失败记录均以本轮机器证据为准。

## 存储与解析安全边界

Linux 根须存在、属于服务 UID 且为 0700。逐级 O_DIRECTORY/O_NOFOLLOW 打开并保留祖先 fd，文件打开/枚举/删除/发布均相对根 fd；拒绝非普通文件、硬链接、错误属主或权限、跨根设备对象。临时文件 0600，写 fsync 后 renameat2(NOREPLACE) 原子发布，再 fsync 目录；不使用 link/unlink 回退。flock 保留现有 gate/lease、配额、事务和 outbox 清理契约。

Linux worker 仅继承明确 PDF/输出 fd，设置父进程死亡信号、进程组、内存/CPU/输出限制、no-new-privileges，且不继承数据库或模型秘密。Windows 句柄/reparse/Job 防护保留。

服务 UID、root、内核及挂载管理员属于可信边界，不声称抵御同账户任意写入。显式根路径祖先上的已有挂载可接受且被 fd 固定，对象不能跨根设备；建议本地 ext4/xfs Docker volume，NFS/SMB 未验收。缺少 renameat2 或文件系统不支持时失败关闭。Windows 上跳过 Linux 测试不是 Linux PASS。

## 常见错误与后续

- Docker 缺失/Engine 未启动/Windows 容器模式：由用户安装并启动 Linux Engine，不削弱文件安全防护。
- 存储 503：核验 UID=10001、0700、无链接和异常对象，不用 chmod 777。
- 数据库初始化失败：核验三套非空 secret 及专用新卷，不能直接删除现有卷。
- migrate 失败：检查脱敏日志、身份、vector 和 revision，不提升 app 为超级用户。
- 浏览器访问 localhost:8000：检查旧构建/NEXT_PUBLIC；重新核验同域代理和构建，不用 Docker 内部服务名。
- PDF：Edge 环境的 iframe 与新标签页原文显示均已确认。历史灰色截图属于原生 PDF 查看器异步绘制时机问题；同一 blob 在等待 2.5 秒后无需修改 CSS 即显示原文。历史证据保留，本轮不重复验证该已关闭问题。
- 恢复失败：保持目标停止，保留私有备份/日志，不能以备份文件存在宣称恢复通过。

Stage 07C–07D 再处理云主机、域名、TLS、定时备份、监控及正式上线。本轮不暂存、提交、推送、创建 PR 或部署云服务。

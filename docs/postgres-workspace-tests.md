# PostgreSQL Workspace 事务与并发测试

Stage 03C-4B-2 已于 2026-12-01 完成真实 PostgreSQL 验收，结果为 `PASS_4B2_COMPLETE_AND_STOPPED`；恢复只读后置验收为 `PASS_RECOVERY_COMPLETE_AND_STOPPED`。本阶段修改测试守卫和测试代码，没有修改生产业务实现、ORM 或 Alembic migration。后续为 Stage 03C-4C。

## 已执行的范围

| 组 | 不同节点 | 执行次数 | pytest 结果 | 退出码 |
| --- | ---: | ---: | --- | ---: |
| A：基础事务及精确清理 | 11 | 11 | 11 passed in 9.02s | 0 |
| B：Workspace、成员、JWT/RBAC | 12 | 12 | 12 passed in 22.61s | 0 |
| C1：真实双连接并发 | 14 | 14 | 14 passed in 34.59s | 0 |
| C2：预先计划的关键竞争重复 | 与 C1 重叠 | 5 | 5 passed in 15.97s | 0 |
| C3：预先计划的关键竞争重复 | 与 C1 重叠 | 5 | 5 passed in 16.20s | 0 |

共 37 个不同节点、47 次执行，五次均输出 `STARTUP_GUARD_ACTIVE; SESSION_PERMISSION_ENDED`。pytest 汇总耗时 98.39 秒，不含实例启动、本地密码输入和前后验收。PG-BASE-06 精确清理节点作为 A 组首项通过。可复核的节点、编号、分组与重复计划见 [执行计划](postgres-workspace-test-plan.json)。C2/C3 是事先安排的重复，不是失败重试。

并发覆盖同空间更新、重复/不同成员添加、重复移除、角色更新、撤权与写入的三种顺序、空间删除与成员添加、Owner 保护、共享用户排序加锁和锁等待超时后的事务恢复。每个 worker 使用独立 Session；实际 PostgreSQL backend PID 不同。需要锁等待的场景记录 `pg_stat_activity` 与 `pg_blocking_pids`，使用有界 Event 同步，不以单纯 sleep 推断竞争发生。

## 默认离线与可信入口

真实测试默认不启用。普通 pytest 不能通过 `--pg-test` 取得许可；真实连接只能从既有 `backend/run_pg_tests.py` 可信入口进入。可信入口在导入 pytest 前安装守卫、隔离子进程、禁用自动加载插件并清除应用连接环境。

以下是维护时的命令参考，本阶段完成后无需再次执行验收。从 `backend` 目录使用已配置的 Python 环境：

```powershell
# 默认离线；不申请真实 PostgreSQL 连接。
python -B run_pg_tests.py -q

# 仅收集业务节点；收集阶段没有数据库连接许可。
python -B run_pg_tests.py --pg-test --collect-only -q -p tests.postgres._startup_probe tests/postgres_workspaces
```

离线通过或收集通过不能代替真实执行；默认 skipped 也不能计为真实 PASS。

## 再次真实运行所需前提

必须取得本轮明确授权，并通过已审查的本地运维入口校验独立实例身份、管理员/app 最小权限、完整 Schema、数据库 Owner、环境 UUID、环境用途和唯一 revision。实际设置须符合 `tests/postgres/settings.py`，不能连接开发库或历史迁移库，不能继承 libpq `PG*` 环境或读取应用 `.env`。

技术开关要求可信入口 `--pg-test` 与精确 `PAPERPILOT_PG_TEST_ENABLE=1` 同时满足；故障测试另需独立授权和双重故障开关。本阶段没有执行故障注入、连接损坏、网络中断或提交应答丢失测试。

专用配置为 `PAPERPILOT_PG_TEST_HOST`、`PORT`、`DB_NAME`、`USER`、`PASSWORD`、`ENVIRONMENT_ID`（各字段完整前缀均为 `PAPERPILOT_PG_TEST_`）。实际密码和 UUID 仅由批准的本地入口提供；不将密码写入 Git、命令历史、完整 DSN、日志或示例文件。不要复制正式实例的身份标识来建立另一环境。

本批已验证组合为 Python 3.11.6、SQLAlchemy 2.1.8、Psycopg 3.3.9、pytest 9.2.0、Alembic 1.20.1、PostgreSQL 17.12。隔离级别为 READ COMMITTED，服务端禁用 prepared transactions。

### 证据目录与运行计划

当前业务辅助代码中的证据根目录门禁固定于 Windows 运维目录结构，定义在 `tests/postgres_workspaces/_support.py` 和 `conftest.py`；这是一项可移植性限制。本批保持正式通过源码原样，没有把它描述为任意路径或通用 CI 均可直接运行。证据目录必须位于批准根目录下、名称以 `4b-2-` 开头，且在运行前创建；已有用例回执以独占创建方式防止覆盖。

本地入口还须为每组设置 `PAPERPILOT_PG_RUN_ID` 和 `PAPERPILOT_PG_RUN_DIR`。run ID 只允许字母数字、下划线及连字符，每组使用不同 run ID。缺少这些配置不得删掉门禁强行执行。

在所有前置验收通过且本地入口已安全配置上述环境后，测试阶段按计划选择节点。例如：

```powershell
$plan = Get-Content -LiteralPath '..\docs\postgres-workspace-test-plan.json' -Raw | ConvertFrom-Json
$group = $plan.groups | Where-Object { $_.name -eq 'A' }
$nodes = @($group.nodes)
python -B run_pg_tests.py -q --pg-test -p tests.postgres._startup_probe @nodes
```

完整顺序为 A → B → C1 → C2 → C3。每组必须同时核对退出码 0、精确通过数量、startup guard 标记、实际用例回执、清理、worker、dispose 和零借用状态；任何异常停止后续组，不自动重试。上面的节点选择示例只说明 pytest 阶段，不能替代管理员/app 验收、恢复只读检查、最终契约和安全停库流程。

## 数据隔离、清理与连接生命周期

每项测试从三张业务表零行开始，使用 run ID、随机 UUID 和合成邮箱隔离数据，在写入前登记归属。测试结束先等待所有 worker 退出并关闭 Session，再按已登记主键、归属字段及外键顺序精确清理。发现未知数据、活动事务、借出连接或 Engine 熔断时停止；不得删除不明归属数据，也不得绕过守卫清理。

逻辑业务租约在 `Connection.close()` 开始时撤销。SQLAlchemy 关闭期间的合法内部复位仅对确切 checkout、线程、Engine、driver 及真实方言回调发放短期许可，且只允许有序的 `autocommit=False` 与 `READ_COMMITTED` 设置，不能执行业务 SQL 或提交。归还发布前结束该许可，避免另一线程重新借用后被旧归还流程撤销；复位和回收异常仍 fail-stop。

最终验收核对：所有 Session 无活动事务、所有 worker 完成、47 份回执清理通过、每次 dispose 借出连接数为 0；前后完整 Schema、角色权限、环境 UUID、revision 与环境标记不变，`users`、`workspaces`、`workspace_members` 最终均为 0。随后核验专用实例安全停止，端口无监听、PID 文件不存在、pg_control 为 `shut down`。

## 历史验证与交付边界

初始离线验证共 423 个不同用例。生命周期修复新增 24 项回归；后续不同离线用例共 461 项，包含 447 项相关回归及 14 项本机恢复辅助回归。423、24、461 是包含/交叠集合，不能相加。JSON 回执格式修复另有 12 项本地运维定向回归，也不累计为仓库独立用例总数。

历史恢复曾依据精确账本和二次本地授权删除 8 个测试用户及 1 个 Workspace，事务为 ACKNOWLEDGED，提交后受保护连接确认三表零行。本次正式运行只核验恢复结果，没有再次删除历史数据。历史 FAIL/BLOCKED 记录保留，其后新运行的 PASS 不改写旧状态。

本机恢复节点 `tests/postgres/test_owned_recovery.py` 绑定特定历史账本、路径和授权，不属于这份 37 节点计划，也不在本次可复用提交清单；保留在本地，通用化前不得直接交付。实际 PowerShell/Python 运维入口、实例身份清单、凭据配置、`.local/`、恢复账本和原始运行证据均留在 Git 外；本文件及脱离机器身份的执行计划保留必要运行说明。

本次覆盖内未观察到意外死锁、越权写入或部分提交；异常轨迹包含预期约束拒绝和 SQLSTATE 55P03，不等于 pytest 失败。Owner 保护不代表“最后管理员”规则；排序加锁与有限次竞争通过不证明全局无死锁。未覆盖生产部署、恶意 Python 沙箱、网络隔离证明、故障提交结果及任意负载。完整机器回执由本地运维归档保留，不能以本文代替原证据。

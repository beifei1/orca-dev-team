# Orca Dev Team · 刘一手研发团队

基于 Orca 原生调度的多 Agent 研发团队。统一管理需求分析、开发修复、独立评审、测试、验收、合并及发布交接，通过 Harness 控制派单权限、候选质量、并发写入和异常恢复。业务源码留在各项目仓库，研发状态和回执由 Orca 管理。

## 入口

**交给其他人**　运行 `uv run --script scripts/portable.py pack "$HOME/orca-dev-team-portable.zip"` 生成通用包。对方解压后让 AI 执行 [AI_INSTALL.md](AI_INSTALL.md)。不带本机项目、模型授权、审批、派单状态和发布目标。没有项目可先验证 Home，有一个模型也能分角色派单。

首次使用请读[安装与本机配置](INSTALL.md)。接入飞书或新增机器人请看[机器人配置步骤](BOTS.md)。已完成安装可直接看[精简使用说明](INSTALL.md#精简使用说明)和[切换本机模型](INSTALL.md#切换本机模型)。

| 入口 | 用途 |
| --- | --- |
| [AGENTS.md](AGENTS.md) | 团队公共规范及 Agent 加载入口。按角色、Task 和当前阶段读取规则。 |
| Orca Home · 研发总监 | 统一协调、咨询、查进度，为独立研发事项创建支线及 Run。 |
| 飞书私聊及群内 @狗头军师 | 所有人均可通过 Feishu Agent Bridge 发起业务分析、开发、修复、评审和测试，跟进原事项并接收结果。 |

详见[入站路由与渠道隔离](workflows/intake.md)。原生调度加载匹配运行端的 `orca-cli`、`orchestration` 技能，`SOUL.md` 定身份，Task 定授权。

## 团队分工

| 角色 | 职责 |
| --- | --- |
| [Coordinator · 研发总监](roles/coordinator.md) | 核实需求、授权、项目、风险及验收，创建 Run、拆分 Task、派单、裁定门禁并交付。 |
| [Analyst · 分析](roles/analyst.md) | 需求分析、详细设计、Bug 调查及影响评估。 |
| [Executor · 开发](roles/executor.md) | 在获批 Worktree 实现、修复、自测，提交候选，按批准范围合并及推送。 |
| [Verifier · 验证](roles/verifier.md) | 独立方案评审、代码评审、测试、回归及跨仓联调。 |

独立 Bot 通过 Orca 原生 handoff 协作。

- [知识库管理员](workflows/knowledge-maintenance.md) 维护项目知识及 QMD 索引。
- [运维管理](workflows/release.md) 承接获批的小院生产发布。
- [屎壳郎（工作区清理）](workflows/delivery.md#清理和关闭) 复核并清理获批 Worktree。

## 目录与配置

| 目录 / 文件 | 作用 |
| --- | --- |
| [roles/](roles/) | 四类研发角色的职责与权限。 |
| [workflows/](workflows/) | 入站、调度、独立评审、质量门禁、交付、发布、知识维护及本机运行流程。 |
| [policies/](policies/) | [strategies.md](policies/strategies.md) 专业策略，[harness.json](policies/harness.json) 派单白名单、预算及验证配置，[qmd.json](policies/qmd.json) 知识来源与索引策略。 |
| [schemas/](schemas/) | [Task spec](schemas/task-input.schema.json)、[worker_done 回执](schemas/task-result.schema.json)、[质量门禁计划](schemas/quality-gate.schema.json) 的 JSON Schema。 |
| [scripts/](scripts/) | Harness、权限、校验、质量门禁、巡检、知识同步等执行组件。 |
| [evaluations/](evaluations/) | 自动化测试，覆盖派单恢复、权限隔离、协议、质量门禁、监控及知识同步。 |
| [schedules/](schedules/) | macOS LaunchAgent 配置，每 15 分钟执行 Harness 集中巡检。 |
| [vendor/](vendor/) | 飞书桥接本地版的安装包、源码与开源声明，核验方法见 [AI 安装手册](AI_INSTALL.md#7-飞书桥接)。 |
| [projects.md](projects.md) / [projects.json](projects.json) | 项目查询入口及注册表，映射项目 ID、Repo UUID、仓库路径、基线分支、QMD Collection。 |
| [models.yaml](models.yaml) | 按角色及任务场景配置 Agent、Model、Effort 路由偏好。 |
| `.harness/` | 本地运行数据，含派单、审批、写锁、告警的 SQLite 记录及巡检日志、知识同步检查点。 |
| `.openidea/` | 本地 IDE 变更列表及搁置记录。 |
| [.gitignore](.gitignore) | 排除本地运行数据、IDE 数据及 Python 缓存。 |

### 执行组件

| 脚本 | 作用 |
| --- | --- |
| [portable.py](scripts/portable.py) | 生成空白交付包、发现目标机项目和模型、预览并初始化获准配置。见[新机配置](AI_INSTALL.md#生成新机配置)。 |
| [doctor.py](scripts/doctor.py) | 安装及修复自检。`uv run --script scripts/doctor.py --files-only` 查配置，省略选项核对本机 Orca 和项目，按需追加 `--feishu --qmd`。 |
| [harness.py](scripts/harness.py) | 受控派单入口，核验当前 Run、准入、审批及预算，支持原请求回放和恢复。 |
| [harness_state.py](scripts/harness_state.py) | SQLite 持久化派单请求、合并审批、预算与跨 Run 仓库写锁。 |
| [permissions.py](scripts/permissions.py) | 核验项目、角色、任务类型、Agent 与仓库权限，隔离构建和测试子进程。 |
| [quality_gate.py](scripts/quality_gate.py) | 核候选 SHA、变更路径、构建测试、同版本评审证据，合格后受控放行。 |
| [validate.py](scripts/validate.py) | 校验 Task、原生回执、Worker 正文及决策信号。 |
| [project_registry.py](scripts/project_registry.py) | 查询注册项目、仓库信息及 QMD 文档引用。 |
| [maintenance.py](scripts/maintenance.py) | 集中巡检，核对已登记派单、确认退出并释放写锁。 |
| [monitoring.py](scripts/monitoring.py) | 检查 Worker 存活、心跳、人工等待及用量，保存去重告警。 |
| [knowledge_sync.py](scripts/knowledge_sync.py) | 冻结稳定 Git 快照、增量检查、管理知识同步互斥及检查点、刷新 QMD。 |

## 工作流程

Orca 原生对象包括 Chat（事项上下文）、Run（研发事项）、Task（任务及授权）、Dispatch（派单尝试）、Worker（执行者）和 Gate（审批关卡）。各阶段回执、状态与证据留在原事项。

1. [入站](workflows/intake.md) — 核实来源、项目、需求及验收，研发事项建立独立支线和 Run。
2. [调度](workflows/coordination.md) — 冻结仓库基线，按 L1（局部低风险）、L2（单仓中等复杂度）、L3（多仓或高风险）分级，派 Analyst 分析，按需评审方案。
3. [实现](policies/strategies.md#实现与自测) — 受控启动 Executor，核对 Worktree 后放行写入，自测并锁定候选 SHA。
4. [评审与验证](workflows/review.md) — 经[质量门禁](workflows/quality-gates.md)派 Verifier 独立评审、测试。失败回原 Worktree 整改并复核新版候选。
5. [交付](workflows/delivery.md) — 验收通过后按明确授权逐仓快进合并、推送，核实目标 ref 和 SHA。
6. [发布](workflows/release.md)、[知识维护](workflows/knowledge-maintenance.md)及清理 — 按各自授权交接独立 Bot，记录结果和阻塞。

简单咨询和进度查询由 Coordinator 直接回复。纯分析或评审可在交付结论后结束。

## 安全边界

- **事项与身份隔离** — 每个研发事项一个 Run。按当前 Chat 和插件绑定隔离事项。日常研发不查 owner，合并等操作另核授权。禁止跨事项传递私密内容。
- **派单与写入** — 仅 Coordinator 走原生受控调度。Worker 限当前 Task，默认只读，禁止二级派单、轮询收信及外发消息。派单开关关闭时禁止启动或回放，禁止绕行 CLI。模型与运行端须核实并获授权。
- **版本与并发** — 冻结完整基线、候选 SHA 和文件白名单。同 Run 每仓一名写入负责人和一个开发 Worktree，跨 Run 写锁互斥。未知启动或退出未证实时保留锁，按原请求恢复。
- **质量与审批** — 公共模块、共享组件、接口契约、DDL 须事前评审放行。缺证据、版本不符或验证失败即暂停。合并、推送、生产发布、删除 Worktree、修改外部资源分别授权，版本或范围变化重新核批；推送远端与生产发布均可在飞书私聊或群组中明确授权，与 Orca 原生审批等效。
- **隔离与密钥** — 构建测试采用 macOS Seatbelt，源码只读，输出限指定目录，默认断网且不继承凭据。Harness 准入属于应用层控制，Worker 的完整工具、文件和凭据隔离须验证独立执行端或 VM。
- **知识与生产** — 知识同步限登记的本地稳定 ref 和授权知识目录。生产发布仅限登记的小院仓及 `master` 版本，由运维 Bot 复核并触发固定 Jenkins Job。

## 本机运行

依赖 Orca CLI、已登录的 Agent、Python、`uv` 和 Git。知识维护另需 QMD。派单与构建测试使用当前运行端已核验的能力和工具。

在团队根目录查询已接入项目及知识入口，`project` 取 [projects.json](projects.json) 中的项目 ID。

```sh
python3 scripts/project_registry.py "$project" --document MODULES.md
```

- [Harness 本机运行手册](workflows/harness-operations.md) — 初始化、派单、审批、模型核验、预算、恢复与巡检。
- [质量门禁手册](workflows/quality-gates.md#配置与调用) — 候选校验及放行命令。
- [结构化交接协议](workflows/coordination.md#结构化交接) — Task、Worker 回执和决策信号。
- [知识维护手册](workflows/knowledge-maintenance.md#命令与维护) — 增量同步、索引和检查点管理。

实际项目及基线见 [projects.json](projects.json)。通用包默认没有项目，接入后只检查本机登记项。

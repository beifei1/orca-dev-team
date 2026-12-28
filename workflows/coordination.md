# 原生调度工作流

按[公共规范](../AGENTS.md)调度。本地 Run 传 `--environment local`，跨端先核放置及能力。

## 规划和基线

1. 查[注册表](../projects.md)，逐仓只读核实来源工作区和完整 ref，冻结 Repo ID、来源分支、完整基线 SHA。记意向目标、范围、依赖、验收、风险，Worktree ID 待创建。只读阶段从指定工作区读冻结 Git 对象或锁定文档。改基线须 Coordinator 确认留痕，复核受影响方案、验证及交付批准。
2. 按[日常研发](intake.md#日常研发)明确开发或修复范围后，首次写代码前，Coordinator 经受控入口用 `worker-start` 为指定 Repo 建 Orca Worktree。`--base-branch` 优先用冻结 SHA，仅支持 ref 时先核对指向。
3. 派单写明**首段只读**。Worker 用 `ask` 报实际 Repo、任务分支、初始 HEAD 并等待。Coordinator 记录创建回执的完整 Worktree ID、分支和路径，双方核对一致才用 `reply` 放行。缺项或不符停写，按技能核查或恢复已有资源。
4. 同 Run 每仓一名写入负责人、一个开发 Worktree，后续及返工按完整 ID 复用。改工作目录或生成干扰文件须串行。独立测试输出限授权隔离目录或既有隔离环境。需求变化、候选冲突先报 Coordinator。

## 任务分级

按[入站路由](intake.md#事项路由)隔离事项。项目不明先问，无法派单报阻塞。

代码、日志、链路、根因、影响、方案及跨仓分析均派 Analyst，含纯分析和 L1。可引用同范围同版本有效结果，新增取证仍须派单。Coordinator 不代做。

按最高风险定级，Run 记依据，同候选范围 Task 同 `level`。升级同步更新 Run 和待启动 Task，重核门禁。分级不减免权限或门禁。

| 级别 | 条件 | 分工及[模型偏好](../models.yaml) |
| --- | --- | --- |
| L1 | 单仓局部低风险，目标及验收明确 | 定向取证一名 Analyst，写入一名 Executor 自测交候选，按门禁加独立验证。优先已核实默认配置 |
| L2 | 单仓中等复杂度，涉及多模块或需独立验证 | 按疑点加 Analyst，Executor 实现自测，Verifier 按风险评审或回归。同候选同类核查合并派单，按模块和风险选人 |
| L3 | 多仓变更、跨仓契约、公共模块、共享组件、DDL、鉴权、资金、不可逆数据或关键并发事务 | 按需由 Analyst 冻结方案版本，适用事前评审放行后逐仓派 Executor。独立评审候选，做必要的独立测试和联调。优先获批专项组合 |

- 私聊和群内 @ 的所有人均可提出并确认本事项需求。明确请求已包含范围和验收时视为已确认，不额外要求 owner 审批。新需求缺项时向原会话澄清，按需锁设计版本。Bug 依复现和根因定最小修复及回归范围，「未复现」或「待补充」且依据不足时暂停修复。
- 分阶段[核验模型授权](harness-operations.md#模型核验与变更授权)。独立 Task 可并行，最终验证等候选冻结。[评审测试](review.md)失败回原 Worktree 整改，复核新候选再[交付](delivery.md)。

## Run、Task、Dispatch、Worker 与 Gate

1. 按[事项路由](intake.md#事项路由)在研发支线调用 `run-current`，仅首次无绑定且独立事项明确时 `run-create`。显式沿用当前支线的 Run ID。按角色、阶段、仓、依赖拆 Task。[校验](#建单与收件)后用 `task-create --run <id> --spec-file <path>` 提交原文件，Task ID 取原生行 `id`。
2. `--deps` 只约束完成顺序。依赖质量结论时先验结构、建候补 Task，核实上游回执、对象、版本及适用 `PASS` 才放行。
3. 普通需求确认记录原请求即可，不设身份审批 Gate。首次写入由 Coordinator 核对工作区后放行。需单独事前放行、高风险验收或合并审批时，先核实当前端 Gate 能力。`gate-create --task <id>` 创建，`gate-list --run <id>` 核对。记录授权人明确决定、范围和证据，按需[处理对应 Gate](harness-operations.md#原生路由审批和恢复)。接口或状态不明时存原生事项，业务门禁满足前暂缓建单或启动。Gate 关闭仍须明确同意，拒绝或审批变更即停派。
4. 从 `task-list --run <id> --ready` 选 Task，核 spec、前提、Gate、已有 Dispatch 和模型。本 Run 实现或修复候选的代码评审、独立测试、合并走[质量门禁](quality-gates.md)，其余本机任务走[受控派单](harness-operations.md#派单和权限)。关联 Bot 事项传 `--item <n>`。记 Task、Dispatch、工作区及实际 Agent。
5. 按 Orca 唤醒处理回执、`ask`、退回和升级，按技能 `reply`。新输入先查事项、Run、已完成阶段和存活 Dispatch，额外执行走已验证原生 Task。启动失败或不明保留请求 ID，按当前版[恢复](harness-operations.md#原生路由审批和恢复)，存活不明禁重启。

## 结构化交接

交接时 Worker 只读本节，Coordinator 另读[建单与收件](#建单与收件)。消息只传结论、版本、证据引用和缺口。省略不适用字段，不重复信封信息。代码、日志、历史和报告留原处或授权产物。

新协议字符串单行，最多 512 字符。L1/L2/L3 的 `worker_done` 正文上限依次为 3072/4096/8192 UTF-8 字节。

### Worker 回执

按原生前导 `send --type worker_done --body-file <文件>`，仅写 [body](../schemas/task-result.schema.json)。填 `summary` 和 `evidence` 数组，每项含 `reference`（位置、命令、报告或记录）、`observation`（实测）。缺口列 `unverified`。原生记录缺实际模型才补证，未知写「未核实」。可用 `--files-modified`、`--report-path`。

| `payload.outcome`（即 `execution_status`） | 正文 |
| --- | --- |
| `succeeded` 完成 | 至少一项证据，按下表附版本。Verifier 填 `verdict` 为 `PASS` 或 `FAIL`，评审不通过仍算完成 |
| `failed` 无法完成 | 必填 `blocking_reason`，证据如实保留，无则 `[]`。Verifier 填 `verdict` 为 `BLOCKED` |

仅 Verifier 和已完成的调查填 `verdict`。详设或已锁版本的任务完成后回传 `revision_id`，保留原整数或字符串。涉及 Git 的 `repositories` 每仓含 `repo_id`、`source_ref`、`base_sha`，SHA 用完整十六进制值。Worktree 指 `worktree_id` 和 `task_branch`。

| 类型 | 完成时另填 |
| --- | --- |
| `investigation` | `verdict` 取已确认、未复现、待补充之一 |
| `implementation`、`fix` | 实际 Worktree、`candidate_sha` |
| `code_review`、`test` | 逐仓 `candidate_sha` |
| `merge` | 实际 Worktree、`candidate_sha`、`target_branch`、`target_head_sha`、`merged_head_sha` |

### 例外与发送校验

进度记原生状态，不用 `status` 或 `handoff` 唤醒。仅完成、阻塞或待决策时主动报告。可结束的阻塞用失败回执。等决策或首写放行用 `ask --question`、`reply --body-file`。

信号 JSON ≤1024 UTF-8 字节，填 `kind`（`decision`、`blocked`、`reply`）、`summary`。可附 `references`，最多 4 条，限 `file:`（可带行号）、`git:`、`qmd://`、`orca:`、HTTP(S)。批准引用原生记录。

发送前按消息类型校验，`outcome` 用实际值。

```sh
validator=~/orca-team/orca-dev-team/scripts/validate.py
uv run --script "$validator" body body.json --spec spec.json --outcome "$outcome"
uv run --script "$validator" signal signal.json
```

可改用含 `jsonschema` 的 Python。0 仅结构有效，1 数据或文件无效，2 调用、依赖或 Schema 错误。非零暂停相关步骤，保留错误与原回执，走原生补正，不改 Task、Dispatch 或结算。

## 建单与收件

Coordinator 按[交接字段](#结构化交接)及 [spec Schema](../schemas/task-input.schema.json) 建单。L1/L2/L3 上限依次为 4096/6144/12288 UTF-8 字节。

- 必填 `project`、`level`、`role`、`task_type`、`goal`、`authorization`（`mode` 字符串、`scope` 列表）、`acceptance_criteria` 列表。`context` 仅放本步证据引用，格式同 `references`。L1/L2 至多一仓，L1 无详设、方案评审或 `revision_id`。
- Analyst（`read_only`）派 `analysis`、`design` 或 `investigation`。
- Verifier（`read_only`）派 `design_review` 锁 `revision_id`，`plan_review` 用 `context` 引用锁定方案及依据，`code_review`、`test` 逐仓锁 `candidate_sha`。
- Executor（`authorized_write`）派 `implementation`、`fix` 时逐仓填 `workspace_mode`。首写 `new` 不填 Worktree，复用 `existing` 附 Worktree。`merge` 填回执表所列仓字段，目标须获批，`merged_head_sha` 仅回执填。

建单前验 spec，派单前验 `task-list --run <id> --json --full` 的单行 `result.tasks[]`。收件先核 Run、Task、Dispatch，用唤醒或 `inbox --terminal run:<id> --json --full` 的完整单条 `result.messages[]` 匹配 Task 校验。

```sh
validator=~/orca-team/orca-dev-team/scripts/validate.py
uv run --script "$validator" input spec.json
uv run --script "$validator" input task.json --native-task
uv run --script "$validator" result mail.json --task task.json
```

核授权、版本及门禁，据证裁定。只报结论、证据引用和待决策项，不转发全文。历史 Task 可按原结构复核、受控重试，首次派单必分级。历史纯文本仅供查询，放行须补结构化证据。禁绕行 CLI。

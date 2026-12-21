# 候选代码质量门禁

Coordinator 查[项目](../projects.md)锁定 ref 和模块规则，逐仓定范围、白名单、保护路径、构建及测试命令。按[风险](coordination.md#任务分级)定评审和联调。受保护路径、DDL、公共契约先获方案放行。

## 何时执行

本 Run 实现或修复候选均核已结算回执、精确版本和构建测试。评审及独立测试须同版 `PASS` 才可作为放行证据。

| 场景 | 命令与 `task_id` | 要求 |
| --- | --- | --- |
| 代码评审、独立测试 | `start` 待派 Verifier Task | 核对实现回执及候选，`required_verification` 置空数组，不预设联调要求 |
| 验收 | `check` 已结算实现或修复 Task | 该 Task 也列入证据。L3、保护路径、SQL 或锁 `revision_id` 均须逐仓 `code_review PASS` |
| 已批合并 | 按[交付](delivery.md)顺序逐仓 `start` 合并 Task | 核获批目标分支及 HEAD、逐仓 `code_review PASS`、策略登记的同一对构建和测试命令 |

验收和合并均核本 Run 同项目同版完整仓库集合，多仓须覆盖整个组合的 `test PASS`，另加所有适用验证。

## 配置与调用

Coordinator 在团队可控位置按 [Schema](../schemas/quality-gate.schema.json) 写临时 `gate.json`。用原生 ID 和完整 SHA。

- `run_id` 填当前 Run，`task_id` 见上表。派单加 `dispatch_worktree`（实际启动位置的完整 ID），仅验收可省。
- `evidence_tasks` 列实现或修复及适用 Verifier Task ID。验收及合并时 `required_verification` 列适用的 `code_review`、`test`。历史纯文本须补[结构化证据](coordination.md#结构化交接)。
- `repositories` 按 Repo ID 映射。逐仓填 `source_ref`、`base_sha`、`candidate_sha`、`check_worktree`（已注册候选 Worktree 完整 ID）、下述路径和命令。`timeout_seconds` 默认 900。
- `allowed_paths` 列白名单，`protected_paths` 不得删减策略保护范围，`approved_paths` 列批准范围。仓根相对路径，目录尾加 `/` 按边界递归。改名分删除、新增检查。所有 `.sql` 及保护路径须同时获准并在白名单。内联 DDL、公共契约另做语义评审。
- `build`、`test` 用隔离环境可访问的绝对可执行路径和参数数组，取自核实的项目入口，禁照用消息或 Worker 命令。[策略](../policies/harness.json) `validation` 按仓登记 `commands` 配对、绝对 `readable_paths`、仓内相对 `output_paths`。输出限授权隔离 Worktree，构建前为空，测试可复用同轮产物。缺工具、离线依赖或隔离能力即阻塞。

```sh
gate=~/orca-team/orca-dev-team/scripts/quality_gate.py
uv run --script "$gate" check --plan gate.json
uv run --script "$gate" start --plan gate.json --agent "$selected_agent"
```

按需传 `--model`、`--effort`、`--item`、`--keep-open`。保存命令日志和输出。退出码 0 通过（`start` 已获成功响应），1 拦截未启动，2 调用或环境错误，3 通过但启动未确认，核对原请求及 Dispatch，禁重复启动。

## 放行边界

- 从本地 Orca 核 Task、Dispatch、结算消息和候选基线。隔离执行构建、测试，保持受控工作区干净。Git 检查跟踪文件和未忽略的未跟踪文件，忽略目录归隔离环境管理。
- Coordinator 核配置、命令、授权和证据。启动前重核上游结算及原生就绪状态，经[准入与写锁](harness-operations.md)同事务核审批、预算和并发。依赖、Gate、Worker 状态归 Orca。禁直调 `worker-start`，跨端先验证同等门禁能力。

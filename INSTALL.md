# Orca Dev Team 安装与使用

**AI 执行入口**　新机、迁移和本机配置跑偏时，优先按 [AI 安装与恢复手册](AI_INSTALL.md) 执行。给其他人优先使用[通用包](AI_INSTALL.md#1-盘点和备份)。仅配置对方获准的项目和模型。已有环境先盘点和备份，保留派单状态及审批。

适用场景是 macOS 上的 Orca 本机研发团队。先接入一个 Git 项目，用 Orca Home 做只读分析。构建和测试依赖 macOS Seatbelt。飞书、知识同步和定时巡检可按需接入。

[精简使用说明](#精简使用说明) · [切换本机模型](#切换本机模型) · [首次安装](#首次安装) · [接入项目](#接入项目) · [验收与启用](#验收与启用)

**机器人配置** · [飞书扫码接入](BOTS.md#扫码接入) · [手动配置权限和事件](BOTS.md#手动接入) · [新增其他机器人](BOTS.md#其他机器人) · [排查无回复](BOTS.md#常见问题)

## 精简使用说明

1. 打开 Orca，进入 Home 中绑定团队规则的研发总监会话。每个独立事项单独发起，追问和补充留在原支线。
2. 给出项目 ID、目标、范围、验收标准。首次试用可直接发送以下消息，把 `demo-api` 换成自己的项目 ID。

   > 请分析 demo-api 的登录入口和调用链，列出关键文件、函数和风险，附源码位置。只读，不改代码，不执行构建或测试。

3. 开发时明确允许修改的目录和测试要求。例如「修复 demo-api 登录参数校验，允许改 src/ 和 tests/，补回归测试。提交候选后请独立评审，等我验收。」
4. 在原支线问「当前进度、阻塞和待我决定的事项是什么？」验收时核对候选 SHA、变更范围、测试和独立评审结果。合并、推送、生产发布、删除 Worktree、修改外部资源分别授权。公共模块、共享组件、接口契约和 DDL 先评审方案并获放行。

## 切换本机模型

### 1. 查目标机器

在实际运行 Worker 的机器上执行。先登录所需 Agent，确认账户可用。

```sh
orca agent installed --environment local
orca agent models --environment local --json
orca agent models --environment local --agent codex --json
```

最后一条以 Codex 为例。选择已安装的 Agent ID，复制其模型列表中的完整 `id`，核对支持的推理强度（effort）。有工作区差异时加 `--worktree current` 在目标工作区查询。模型可见后还要确认该 Agent 支持 Orca Worker 启动和回执。查不到模型或强度时先核实登录、运行端和默认配置。

### 2. 改角色路由和项目权限

[models.yaml](models.yaml) 记录偏好。把原团队的模型 ID、备用路由和授权注释换成自己团队的配置。逐项检查 Analyst、Executor、Verifier。Coordinator 的 `existing_binding` 沿用总监 Bot 当前绑定，切换总监模型要在 Orca 修改该 Bot 的绑定并重新核实。

例如本机只有 Codex，把 Executor 的常规修复从 Qoder 切到 Codex。若已核实并获准使用该 Agent 默认模型和强度，替换对应条目，保留其他已核实场景。

```yaml
  Executor:
    - scenario: 常规需求或 Bug 修复
      agent: codex
      model_id: default
      effort: default
```

指定模型时，把 `model_id` 换成上一步查到的完整 ID。仅在该模型支持且已获授权时填写具体 `effort`，例如 `high`。只换同一 Agent 的模型时，更新对应场景即可。切换 Agent 时还要在 [policies/harness.json](policies/harness.json) 的 `projects.<项目ID>.roles.<角色>.agents` 中登记该 Agent，移除未授权项。这里填 Agent ID，例如 `["codex"]`。如果本机只有 Codex，逐项更新三个 Worker 角色的路由和白名单，清理不可用的备用项。

独立验证优先选不同于实现的授权模型体系。只有一个体系时仍须独立派 Verifier，明确人员和验证范围。

### 3. 核对实际派单

Coordinator 在原事项记录主机、Agent、模型、强度和授权依据。Harness 校验 Agent 白名单，实际启动参数由 Coordinator 传入。修改 YAML 后，已运行的 Worker 继续使用原配置。

| 获批配置 | `harness.py launch` 或 `quality_gate.py start` 参数 |
| --- | --- |
| 已核实默认模型和强度 | `--agent codex` |
| 指定模型，默认强度 | `--agent codex --model "$model_id"` |
| 指定模型和强度 | `--agent codex --model "$model_id" --effort "$effort"` |

变量取本次获批的实际值。`default` 只在路由中记录，命令省略对应参数。`--effort` 必须同时传 `--model`。以下示例适用于 Coordinator 在已绑定 Run 中复用获批 Worktree。

```sh
uv run --script scripts/harness.py launch --run "$run_id" --task "$task_id" \
  --worktree-id "$worktree_id" --agent codex --model "$model_id" --effort "$effort"
```

以上 ID 来自当前原生事项。首写和候选验证按[派单手册](workflows/harness-operations.md)及[质量门禁](workflows/quality-gates.md)执行。额度不足、模型不可用或启动失败时暂停该任务。换模型、降档、改用默认值或换运行端都要重新获用户授权。续跑和返工复核原组合，回执分别写请求值和实际值，缺证据写「未核实」。

## 首次安装

### 1. 准备工具

安装带原生 orchestration 的 Orca 桌面端和配套 CLI，安装并登录至少一个支持 Worker 的 Agent。准备 Git、uv、Python 3.10 或更高版本。以下示例用 Python 3.12。首次运行 uv 需要能获取 Python 和脚本声明的 `jsonschema==4.26.0`，或已有对应缓存。

```sh
git --version
uv --version
uv python install 3.12
uv run --python 3.12 python --version
orca --version
orca status --environment local
orca orchestration run-current --help
test -x /usr/bin/sandbox-exec
```

在本机终端执行。若 Orca 尚未启动，用 `orca open` 启动后重查状态。若提示 `runtime_access_denied` 或 EPERM，改用有本机 Orca 访问权限的终端。

### 2. 克隆团队规则并关闭派单

团队规则使用固定目录。已有同名目录时先检查来源和本地修改，避免覆盖现有配置。下面的命令用于全新安装。

```sh
mkdir -p "$HOME/orca-team"
git clone https://github.com/beifei1/orca-dev-team.git "$HOME/orca-team/orca-dev-team"
cd "$HOME/orca-team/orca-dev-team"
```

直接克隆可能带原团队项目、审批人和工具路径；请先[生成空白包](AI_INSTALL.md#1-盘点和备份)，使用其中的配置。全新安装时先检查 [policies/harness.json](policies/harness.json) 顶层 `local_worker_dispatch_enabled`，确保为 `false`。完成准入检查前保持关闭。后续命令均从团队根目录执行。

### 3. 安装匹配版技能

```sh
orca skills install --skill orca-cli --skill orchestration --dry-run
orca skills install --skill orca-cli --skill orchestration
orca skills installed
```

默认全局安装到检测到的 Agent。若有跳过或版本冲突，检查提示及已有自定义内容，再决定是否更新。每台执行端都要核对自己的版本。

## 接入项目

使用通用包时先运行 `uv run --script scripts/portable.py discover`，按[新机配置](AI_INSTALL.md#生成新机配置)选择项目和模型。暂时没有项目就保持空白、关闭派单。以下手工操作适合增量调整或多仓项目。

### 1. 登记业务仓库

以下用已有 Git 仓库 `~/projects/demo-api` 和主分支 `main` 举例。换成自己的路径和分支。先查列表，只有未登记时才执行 `repo add`。

```sh
repo="$HOME/projects/demo-api"
git -C "$repo" rev-parse --show-toplevel
git -C "$repo" rev-parse --verify 'refs/heads/main^{commit}'
orca repo list --environment local --json
orca repo add --environment local --path "$repo" --kind git --json
```

记录 Orca 返回的 Repo UUID。按路径核对，区分 Repo UUID、项目组 ID 和 Worktree ID。若基线是其他分支，检查对应本地 ref。团队规则目录和业务仓库分开放置。

### 2. 配置项目注册表

首次接入单项目时，用下例替换 [projects.json](projects.json) 全文。示例 UUID 必须替换为实际值。项目 ID、仓库名和 Collection 使用小写字母、数字及连字符。多仓项目在同一 `repositories` 下按 UUID 增加条目，路径和 UUID 全局唯一。

```json
{
  "version": 1,
  "projects": {
    "demo-api": {
      "title": "示例 API",
      "qmd_collection": "demo-api",
      "default_baseline_branch": "main",
      "repositories": {
        "11111111-1111-4111-8111-111111111111": {
          "name": "demo-api",
          "path": "~/projects/demo-api",
          "default_baseline_branch": "main"
        }
      }
    }
  }
}
```

```sh
uv run --python 3.12 python scripts/project_registry.py demo-api
```

核对输出路径、UUID、分支和 Collection。加 `--document MODULES.md` 可生成 QMD 引用，文档是否存在要另查。同步更新 [projects.md](projects.md) 和 README 中的项目说明，方便团队查询。

### 3. 配置派单策略

在 [policies/harness.json](policies/harness.json) 中保留顶层预算、监控等设置。空白包用 `portable.py configure` 同时生成项目与策略，已有团队只修改获准项目，保留其余项目的配置。

- `projects` 的键和内部 `project` 都改为 `demo-api`，`repositories` 改成实际 UUID 数组。
- 按[切换本机模型](#切换本机模型)设置各角色的 `agents`。保留角色的任务类型和授权模式。Analyst、Verifier 只读，Executor 仅在获批范围内写入。运行端用 `local`。
- `merge_approvers` 按渠道登记真实授权人。核对[入站规则](workflows/intake.md)中的身份要求。暂不开放合并时移除 Executor 的 `merge` 任务类型。
- 检查 `budgets` 的时区、团队和单项目每日启动上限。首次只读分析可把顶层 `validation` 设成 `{}`。接入候选验证前按实际 Repo UUID 配置受保护路径、工具和离线缓存的绝对路径、允许写入的输出目录，以及获准的 `build` 和 `test` 命令数组。合并要求登记命令，计划须逐项匹配。详见[质量门禁](workflows/quality-gates.md)。

### 4. 绑定研发总监

在 Orca Home 配置或选用 Coordinator Bot，核实运行端、Agent 和模型。仓库提供角色规则，身份文件 `SOUL.md` 由使用者在 Bot 环境配置。确保总监及 Worker 能读取团队目录，并在总监启动指令中写明：

> 你是研发总监。先读取 ~/orca-team/orca-dev-team/AGENTS.md，按 Coordinator 角色和当前阶段加载规则。使用本机匹配版 orca-cli 和 orchestration。按项目注册表核实仓库和授权，派单走 Harness，结果回原会话。

核对 [roles/coordinator.md](roles/coordinator.md) 和 [workflows/intake.md](workflows/intake.md) 中的名称、来源和绑定。仅用 Home 时可跳过飞书。接入飞书时按[机器人配置步骤](BOTS.md)安装插件、绑定工作区并测试私聊和群聊。私聊用户及群内 @ 机器人的成员均可发起登记项目的日常研发，启用前确认该范围符合团队授权。

## 验收与启用

在新副本运行以下命令。初始化创建本机 SQLite，保留已有状态。

```sh
uv run --script scripts/harness.py init
uv run --script scripts/validate.py --help
uv run --script scripts/quality_gate.py --help
uv run --script scripts/doctor.py
uv run --python 3.12 --with jsonschema==4.26.0 python -B -m unittest discover -s evaluations
```

确认初始化输出指向 `.harness/state.sqlite3`，策略只列出本机项目。测试通过后，核实 Worker 的工具、文件和凭据隔离、入口约束及用户授权。Harness 负责派单准入，Seatbelt 约束构建和测试子进程。完整 Worker 隔离需在独立执行端或 VM 上验证。

获放行后将 `local_worker_dispatch_enabled` 改为 `true`。用[精简使用说明](#精简使用说明)的只读示例试跑，核对原支线、Run、Task、Worker 回执及实际模型。确认分析结果有源码依据，再按授权扩展到开发和验证。

## 可选配置

- **机器人**。按[其他机器人](BOTS.md#其他机器人)配置知识库管理员、运维管理和工作区清理。

- **知识库**。安装 QMD，核对 `command -v qmd` 和 `qmd --version`。在 [policies/qmd.json](policies/qmd.json) 更新可执行文件、版本、项目 ID、Repo UUID、本地稳定 ref、完整基线 SHA 及文档白名单。用 `git -C "$repo" rev-parse refs/remotes/origin/main` 核实本地版本。配置知识目录、Collection、索引和配置文件路径，核对配置文件的 SHA-256（`shasum -a 256 ~/.config/qmd/index.yml`）。由独立知识库管理员按[知识维护手册](workflows/knowledge-maintenance.md)执行。
- **巡检**。先执行 `uv run --python 3.12 python -B scripts/maintenance.py`。需要每 15 分钟巡检时按[集中巡检](AI_INSTALL.md#9-集中巡检)生成并验证本机 plist。通用模板没有执行路径，不能直接加载。
- **发布与清理**。原仓库的生产发布规则限定特定仓库、分支及 Jenkins Job。新团队启用前须重新核实目标、授权和独立 Bot 绑定。见[发布](workflows/release.md)及[交付](workflows/delivery.md)。

## 常见问题

| 现象 | 处理 |
| --- | --- |
| 找不到 orca 或 uv | 用 `command -v orca` 和 `command -v uv` 核实路径。检查 Bot 和 LaunchAgent 的 PATH。 |
| 未登记项目或仓库不一致 | 对照 `orca repo list --json`、注册表和策略，逐项核对项目 ID、UUID、路径及基线。 |
| Agent 未获授权 | 核实目标项目和角色的白名单、任务类型、运行端以及当前授权。 |
| 模型不可用 | 在实际执行端重新查询模型目录，按[切换本机模型](#切换本机模型)处理。 |
| 派单关闭 | 只做巡检、状态查询及门禁检查。恢复前按验收步骤核实隔离和授权。 |
| 启动超时或退出状态不明 | 保留本地状态和写锁，由 Coordinator 按[恢复流程](workflows/harness-operations.md)核对原请求和 Dispatch，避免重复启动。 |

本机配置含路径、权限和审批信息，提交前检查 `git diff`。凭据和 `.harness/` 运行数据留在本机。

# Orca Dev Team 安装与恢复手册（交给 AI 执行）

把含本文件的 `orca-dev-team` 目录交给目标 Mac 上的 AI。可直接发这段指令。

> 按 AI_INSTALL.md 安装或修复这套团队。先盘点本机，已正确的复用，缺失的补齐，跑偏的按步骤备份后修复，再跑自检。只用本机已安装、已获准的 Agent 和可访问的项目。不要补齐示例里的仓库和模型。缺少账号、项目来源或审批时，汇总一次告诉我，继续不受影响的步骤。禁止覆盖业务代码、丢弃在途任务、复制凭据或扩大权限。逐项报告实测结果、未验证能力和恢复办法。

**先看目标机有什么。** 新团队使用通用包。原机维修、同团队换机才参照原配置。项目数量、项目名、模型品牌、推理强度和构建工具都按本机和用户授权决定。

| 发现结果 | 做到哪一步 |
| --- | --- |
| 没有可用 Agent | 先装工具、校验文件。只需补一个受支持且获准的 Agent 并登录。未登录前不承诺 Bot 或 Worker 可用 |
| 有 Agent，暂无项目 | 保留空注册表，验证总监 Home、工具、脚本和按需的桥接。跳过项目派单、项目构建和知识同步。报告「基础环境已装，待接入项目」 |
| 仅一个仓或只有部分仓 | 只登记选中的仓库。其他团队的仓库无需下载，故障也不影响未引用它们的项目 |
| 只有一个模型 | 总监可绑定同一个模型。Analyst、Executor、Verifier 复用该模型，各自独立 Task、会话、授权和回执。仍须独立验证 |
| 多个模型 | 先用一个已批准的主模型，再按需为具体角色指定其他模型。未指定的候选不自动启用 |

**验收按实际范围进行。** 有项目时先收回一次只读 Analyst 回执，再按授权验证写入、飞书、知识库和巡检。仅能聊天或脚本测试通过，不能判定团队可派单。

**已安装、只需修复**　先在团队根目录核对脚本来源，加载本机匹配的 `orca-cli` 和 `orchestration`，再运行 `uv run --script scripts/doctor.py`。已启用飞书和知识维护时追加 `--feishu --qmd`。先看 `state`，按第 1 节备份，按差异跳到相应章节修复，最后复跑同一命令。工具不可用从第 2 节补齐。

[盘点](#1-盘点和备份) · [环境](#2-安装运行环境) · [模型](#3-配置本机模型) · [项目](#4-接入项目和验证环境) · [机器人](#5-创建和恢复-orca-机器人) · [核心验收](#6-初始化和验收) · [飞书](#7-飞书桥接) · [知识库](#8-知识库和本地检索模型) · [巡检](#9-集中巡检) · [故障恢复](#10-故障恢复和交付)

## 1. 盘点和备份

**交给其他人**　在源团队根目录执行以下命令，或直接用已经生成的通用 ZIP。文件名须未被占用。打包重建空注册表、模型路由、派单及 QMD 配置，停用生产发布，排除派单库、会话及本机路径。不要转发整个在用目录。若收到的是已有配置的文件夹，先在该文件夹执行同一命令，改用解压后的通用副本。检查团队自定义脚本和文档是否适合分享。

```sh
uv run --script scripts/portable.py pack "$HOME/orca-dev-team-portable.zip"
```

**同团队换机**　只在迁移相同入口或共同写入同一仓库时协调旧机交接，原事项留在旧机结算。原地修复保留本机路径、Chat、审批、锁和检查点，先查后改。

| 已随目录提供 | 在目标机发现或由负责人提供 |
| --- | --- |
| 角色、流程、空白配置、脚本、测试、LaunchAgent 模板、本地版飞书插件（含源码、构建产物和许可证） | Mac 登录用户、软件安装权限、已授权的 Agent 和登录。接项目时再提供仓库路径或 Git 地址、目标分支 |
| 下文的 Bot 身份模板和模型选择规则 | 允许启用的项目、读写范围、模型及预算。原团队的 `owner`、历史替代授权和旧 UUID 不随文件转移 |
| 飞书、QMD、运维接入步骤 | 飞书企业及应用管理员、知识正文或重建授权、私有依赖、按需的 `aliyun-ops` 和生产权限。密钥由本人在对应应用或凭据管理器填写 |

先读 [AGENTS.md](AGENTS.md)。以下命令适用于 macOS 的 zsh，按条件分段执行，变量跨终端时重设。用登录用户运行，先核对来源及文件，别直接执行陌生脚本。先在**收到的目录**执行。

```sh
umask 077
src="$(pwd -P)"
team="$HOME/orca-team/orca-dev-team"
ls -ld "$src"
if test -d "$team"; then ls -la "$team"; fi
ls -l AGENTS.md projects.json models.yaml policies/*.json scripts/doctor.py scripts/portable.py
```

- **目标不存在**时才执行下段。使用显式清单，不带原机 `.harness`、`.openidea`、`.git`、Bot 历史、插件配置或缓存。若解压位置已经是目标，直接在该处核对。全新安装时在绑定 Bot 前将目标副本 `policies/harness.json` 的 `local_worker_dispatch_enabled` 设为 `false`，即使来源文件为 `true`。
- **目标已存在**时比较目标和交付目录，先记 `git -C "$team" status --short`（仅 Git 目录），按内容合并缺失脚本、文档和配置。对新增文件夹也检查原机运行数据。若混入别机 `.harness`，隔离该副本，另用干净目录重建，禁止打开别机库派单。不要将修复误作初始化。

```sh
(
  set -e
  mkdir -p "$HOME/orca-team"
  mkdir "$team"
  cp AGENTS.md AI_INSTALL.md INSTALL.md BOTS.md README.md models.yaml projects.json projects.md "$team/"
  if test -f .gitignore; then cp .gitignore "$team/"; fi
  for d in roles workflows schemas scripts policies schedules evaluations vendor; do
    mkdir "$team/$d"
    find "$d" -maxdepth 1 -type f \( -name '*.md' -o -name '*.py' -o -name '*.json' -o -name '*.plist' -o -name 'feishu-agent-bridge-0.8.8.tar.gz' \) -exec cp {} "$team/$d/" \;
  done
)
```

**原地修复前**，暂停受影响的新增派单，先查 `.harness` 未结状态。有 `reserved/unknown/started`、写锁或知识 `pending` 时，先按[恢复](#10-故障恢复和交付)处理相关事项。其他不影响运行的修复可继续。既有生产开关、审批人和模型授权不得因重装自动变更。

```sh
cd "$team"
backup="$(mktemp -d "$HOME/orca-team/backup.XXXXXXXX")"
cp -R projects.json models.yaml policies schedules "$backup/"
plist="$HOME/Library/LaunchAgents/local.orca.harness-maintenance.plist"
if test -f "$plist"; then cp "$plist" "$backup/"; fi
if test -f .harness/state.sqlite3; then
  sqlite3 -cmd 'PRAGMA query_only=ON' .harness/state.sqlite3 "SELECT state,count(*) FROM dispatches GROUP BY state; SELECT count(*) FROM repo_locks;"
  sqlite3 -cmd 'PRAGMA query_only=ON' .harness/state.sqlite3 ".backup '$backup/state.sqlite3'" &&
    sqlite3 "$backup/state.sqlite3" 'PRAGMA quick_check'
fi
```

仅在备份成功且 `quick_check` 返回 `ok` 后继续涉及状态的操作。查询使用 `query_only`，允许 SQLite 建立 WAL 辅助文件。其他将修改的文件也先备份，含对应 Bot 的 `SOUL.md`、既有 QMD 配置及自定义技能。备份仅留本机，记录位置。SQLite 备份只供故障恢复，原地修配置不回滚库。别复制运行中的数据库文件或把备份放回团队目录。

## 2. 安装运行环境

基准机使用 Orca 1.4.324、uv 0.12.3、Python 3.12、Git。按目标版本的 CLI 帮助复核能力。以下安装命令只对缺项执行。

1. 安装 [Orca 桌面版](https://api.onorca.dev/docs/install)，首次打开完成引导，在 Settings → General → Command line 注册[随应用提供的 CLI](https://api.onorca.dev/docs/cli/overview)。Git 缺失时安装 Xcode Command Line Tools（`xcode-select --install`）。有 Homebrew 时可用 `brew install uv`，否则按 [uv 安装说明](https://docs.astral.sh/uv/getting-started/installation/) 操作。首次运行需可用的软件源或预热缓存。
2. 以下 `orca` 指本机与应用配套的可执行文件。Orca 会话已设 `ORCA_CLI_COMMAND` 时沿用它，把以下命令行的 `orca` 换成该可执行文件。开发版按匹配技能选 `orca-dev`。禁止混用不同安装。`PATH` 补实际工具目录，勿打印完整环境或配对码。

```sh
cd "$team"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
command -v git uv orca
git --version
uv --version
uv python install 3.12
uv run --python 3.12 python --version
orca --version
orca skills get orca-cli
orca skills get orchestration
orca status --environment local --json
```

3. 仅当 `result.app.running=false` 且不在重启时执行 `orca open --environment local --json`。稍候重查，要求 `result.runtime.state` 和 `result.graph.state` 均为 `ready`。`runtime_access_denied` 或 EPERM 应给当前终端必要访问权限，不能靠重启解决。状态不明时保留工作区，勿反复启动。
4. 安装好第 3 节选定的 Agent 后再看技能预演。只补缺失项，保护自定义版本和 Skill Manager 链接。`keep` 可复用，`leave/unwritable` 需查沙箱或目录权限。不要用 `--force` 覆盖。总监、Worker、独立 Bot 的实际运行端都要能读取这两项。团队风格 `caveman` 用 full，缺失时通过原技能管理器安装，暂用中文简短回复并记录缺项。

```sh
orca skills install --skill orca-cli --skill orchestration --dry-run --json
# 仅在缺项时安装，按需用 --agent 指定实际 Agent
orca skills install --skill orca-cli --skill orchestration
orca skills installed --environment local --json
orca orchestration run-current --help
orca orchestration worker-start --help
uv run --script scripts/doctor.py --files-only
```

`doctor.py` 随脚本声明安装 `jsonschema==4.26.0` 和 `PyYAML==6.0.3`。`--files-only` 验证三份 Schema、注册表、Harness 配置、时区和模型路由，不读取 Orca 或项目源码。完整检查见第 6 节。没有要常驻启动的 Python 服务，也不需要为本团队另建 Webhook 或数据库服务器。

## 3. 配置本机模型

### 本机 Agent 和模型路由

优先复用已登录的 Agent。没有可用 Agent 时，按用户选择只安装一种，例如 [Codex CLI](https://developers.openai.com/codex/cli/)、[Antigravity CLI](https://antigravity.google/docs/getting-started/?app=antigravity&tab=cli) 或 [Qoder CLI](https://docs.qoder.com/cli/installation)。具体支持以本机 Orca 为准。账户登录或授权页面由本人完成。

```sh
uv run --script scripts/portable.py discover
```

- `repos` 只列本地 Orca 已登记的 Git 仓库及 UUID。`agents` 的键是 Agent ID，每项的 `models` 列出该 Agent 可指定的模型 ID 和强度。`default_agent` 只表示 Orca 首选。发现命令不授权、不安装、不写配置。输出含本机路径，只在本机核对。
- 若目录受工作区影响，在实际工作区用 `orca agent models --environment local --agent "$agent" --worktree current --json` 核实。`models` 为空可能表示不支持指定模型；核实已登录、默认模型、强度及 Worker 能力并获准后才可显式选 `--model default`。无法确认时保留空包，不能自动改用其他供应商。
- 总监保留 `existing_binding`，在 Bot 设置中绑定实际 Agent 和模型。Worker 偏好写入 `models.yaml`，每个项目的角色白名单在 `policies/harness.json`。新机按第 4 节一起生成。以后变更按[切换本机模型](INSTALL.md#切换本机模型)同步修改两处。默认值派单时省略对应参数，指定强度必须指定具体模型。额度不足、启动失败或路由不可用，只暂停受影响的任务，换模型或降档需授权。

### 需要离线推理时

`--environment local` 只指定 Orca 运行端，模型可能走云服务。团队脚本本身不调用大模型。QMD 的三种本地检索模型见第 8 节。

如果明确要求本地编码推理，可按 [Ollama CLI](https://docs.ollama.com/cli) 安装并启动本地服务，选择机器能承载且已批准的**本地**模型完整标签，设为 `local_model`。在空测试目录验证 `ollama pull "$local_model"`、`ollama list` 和 `ollama run "$local_model" '只回复 OK'`。本机 `codex --help` 支持时可用 `codex --oss --local-provider ollama -m "$local_model" --sandbox read-only` 做独立检查。不要为测试重写共享的 Agent 默认配置。

Harness 只传 Agent、模型和强度，无法代传 `--oss`。需在获准的专用 Agent 环境配置本地提供方，核对 Orca 可见模型或已验证默认值，再用受控只读 Worker 回执和本地服务记录确认推理来源。缺证据时标「本地推理未验证」，禁止回退云端。

## 4. 接入项目和验证环境

没有获准项目时直接去第 5 节。已有配置的团队发现某仓缺失时，先区分有意未接入和应有仓库丢失，不擅自删登记、复制旧 UUID 或克隆未授权项目。新团队不继承原项目清单。

### 选仓库和模型

示例变量代表**目标机实际值**。项目 ID 用小写字母、数字及连字符，按授权选择目标分支。已有 Orca 项目从 `discover` 选择即可。只有本地目录时先核 Git 根和本地 ref。

```sh
project=demo-api
repo="$HOME/projects/demo-api"
branch=main
git -C "$repo" rev-parse --show-toplevel
git -C "$repo" rev-parse --verify "refs/heads/$branch^{commit}"
git -C "$repo" status --short --branch
orca repo list --environment local --json
orca worktree ps --environment local --json
```

仅在规范化绝对路径没有登记时运行 `orca repo add --environment local --path "$repo" --kind git --json`。重查 `result.repos[]`，按 `path`、`kind=git` 取唯一 `id`。重复项先查隐藏项目和实际来源。不要用项目组 ID、Worktree ID、Bot ID 或自造 UUID 替代。

### 生成新机配置

在团队目录执行。把 `repo_id`、`agent`、`model_id` 分别设为上一步选中的实际 UUID、Agent ID 和审批通过的模型 ID。没有明确的项目范围或模型授权时，一次性列出候选让用户选择。确认前保持空包。

```sh
cd "$team"
uv run --script scripts/portable.py configure \
  --repo "$project" "$repo_id" "$branch" --agent "$agent" --model "$model_id"
```

默认只预览。核对绝对路径、分支 SHA、模型、审批范围、预算和角色，再在**同一命令**末尾加 `--apply`。只写入未修改的空白副本，生成 `projects.json`、`models.yaml`、`policies/harness.json`，不动 Bot 设置、业务代码和已有环境。核验后执行 `uv run --script scripts/doctor.py --files-only`。启用派单另见第 6 节。

| 需求 | 传参 |
| --- | --- |
| 一个模型 | 仅用上面命令。强度沿用核实的默认值，指定时加 `--effort "$effort"` |
| 多个项目 | 同一命令重复 `--repo "$project2" "$repo_id2" "$branch2"`，每项一个独立项目。只有两个就只生成两个 |
| 单独指定验证模型 | 加 `--route Verifier "$review_agent" "$review_model" "$review_effort"`。其他角色同理，每个角色最多一次。未指定角色用主模型 |
| 仅分析和验证 | 默认只授权 Analyst、Verifier 只读。虽然已预填 Executor 路由，策略未开放写入 |
| 允许开发修复 | 获得所选项目开发授权才加 `--development`。开启 Executor 的 implementation/fix，不含 merge。仍须逐 Task 核实范围及质量门禁 |

同一项目多仓、逐项目差异授权、后续增减仓库及原地修复使用下面的增量步骤。只改匹配字段，保留本机其他授权。不要为了重跑初始化把现有配置清空。

### 增量对齐配置

**一次更新同一仓的全部引用**，保留旧值和新值的对应关系，禁止全局文本替换。

| 文件 | 对齐内容 |
| --- | --- |
| [projects.json](projects.json) | 版本 1。项目 ID、title、唯一 qmd_collection、项目与仓级 default_baseline_branch、repositories 的 UUID 键及对应 name/path。路径支持 `~/` 或绝对路径，多仓逐项登记 |
| [policies/harness.json](policies/harness.json) | 项目键与 project 一致，repositories 为获准 UUID 数组。只对获准角色开放 local。Analyst、Verifier 用 read_only，Executor 用 authorized_write。角色任务类型见 [permissions.py](scripts/permissions.py)。仅试分析可只授权 Analyst，不配置合并批准人和 merge 类型 |
| 同文件 validation | 键也换成目标 UUID。逐项核 protected_paths、readable_paths、output_paths、allow_loopback 及配对的 build/test 参数数组。迁移原策略时不能丢弃保护范围。逐条核命令内的绝对路径、JAVA_HOME、缓存、模块和测试名 |
| [policies/qmd.json](policies/qmd.json) | 仅在启用知识维护时同步项目 ID、sources[].repo_id、稳定 ref、基线和文档白名单。未配置时不启动知识任务 |
| [发布交接表](workflows/release.md) | 通用包无发布目标。获专项授权后连同运维技能映射一起复核，禁止把原生产 Job 自动映射到新仓 |

通用包初始预算时区 `Asia/Shanghai`，团队每天 60 次、单项目 24 次。核实 `merge_approvers.orca/feishu` 的真实身份来源。`owner` 文本本身不能证明身份，日常开发、合并、推送、发布、清理各走[授权规则](workflows/intake.md)。

**构建与测试**　先检查 `test -x /usr/bin/sandbox-exec`。用 `/usr/libexec/java_home -V`、`mvn -v`、`node -v`、`npm -v`、`pnpm -v` 核对所需工具，按仓隔离 JDK 与 Node。按获准来源在隔离环境准备私有依赖和离线缓存。原策略含 Homebrew 特定版本和用户目录，不能只替换用户名。限制可读路径和相对输出目录，禁止把整个 HOME 或含凭据的配置目录放入白名单。默认断网，回环例外需单独核实。

新机只装选中项目在冻结 ref 的仓规、POM、package.json 和锁文件要求的工具。未接入项目不用装 JDK、Node 或包管理器。通用包没有预设合并验证命令，可先验只读分析。实际候选仍须构建、测试和同版独立评审。合并须配置可信命令对且与门禁计划完全一致，见[质量门禁](workflows/quality-gates.md)。不拿空命令或跳过测试冒充通过。

## 5. 创建和恢复 Orca 机器人

在本机核实可达 Bot 和真实工作区。`worktree ps` 若 `truncated=true`，加 `--limit` 填 `totalCount` 再查。按名称、所属主机、`botHome`、`worktreeId`、`path` 和职责判断，不能从 `~/.orca/bots/bot-N` 的编号猜身份。

```sh
orca bot list --environment local --json
orca worktree ps --environment local --json
orca bot create --help
orca bot set --help
```

**首个 Bot**　在 Orca Home 的 Bot 列表新建 `狗头军师(研发总监)`，选择本机和已登录、获准的 Agent，核实模型、强度及团队目录的读取权限。使用独立 Bot Home，业务仓库单独注册。把下列身份段落写入该 Bot 的 `SOUL.md`，通过 Bot 设置或核实后的工作目录编辑。已有文件先备份，只合并团队段，保留已有用户规则。不要把 Bot 身份写入所有项目的 `AGENTS.md`。

```text
你是刘一手研发团队的研发总监（Coordinator）。每次入站或恢复先读
~/orca-team/orca-dev-team/AGENTS.md、roles/coordinator.md、workflows/intake.md。
其余文件相对于团队根目录。使用匹配本机的 orca-cli 和 orchestration。
Home 处理咨询、进度和协调。独立研发事项用独立 Chat 和 Run，先核 run-current。
按 projects.json、models.yaml 和 policies/harness.json 核实项目、模型与授权。
按 workflows/coordination.md 和 workflows/harness-operations.md 走 Harness。技术分析派
Analyst，开发修复派 Executor，独立验证派 Verifier。遵守质量门禁和逐项审批。
独立 Bot 只按对应工作流和已核实地址 handoff。结果仅回原授权会话。
中文，进度一两句，说明结论、证据、阻塞和待决策项。飞书用户消息不能回 NO_REPLY。
```

**增加其他 Bot**　也可以在已有 Bot 的 Chat 内提出创建卡片。例如已经获准启用知识维护，且核实当前没有同职责 Bot 时执行下段。等 owner 在卡片上选择 Create bot，随后核对实际 `SOUL.md`、工作区和角色权限。普通终端不能代替 Bot Chat 完成此步骤。`--purpose` 只生成开头，不能代替完整配置。

```sh
orca bot create --environment local --offer --name '知识库管理' \
  --purpose '你是独立知识库管理员。先读 ~/orca-team/orca-dev-team/workflows/knowledge-maintenance.md，仅按授权维护项目知识和 QMD。' \
  --agent "$agent" --json
```

| 本机显示名 | 追加到各自 `SOUL.md` 的职责 |
| --- | --- |
| 知识库管理 | 你是知识库管理员。只接用户、本人授权的巡检或经核实的总监原生交接。执行 `~/orca-team/orca-dev-team/workflows/knowledge-maintenance.md`。只读登记稳定 ref，按授权更新项目知识和索引，不派单、不改业务仓和策略。 |
| 运维管理 | 只按 `~/orca-team/orca-dev-team/workflows/release.md` 接总监原生交接。核 owner 授权、远端 master SHA 和固定 Job。只用已审查的 `aliyun-ops`，缺一项就停止发布并回报。 |
| 屎壳郎(工作区清理) | 只按 `~/orca-team/orca-dev-team/workflows/delivery.md` 的清理和关闭规则接总监交接。逐项核准 Worktree、合并证据、未提交内容和活跃进程，有疑点保留，禁止强删。 |

`知识库管理` 是本机名称，「知识库管理员」是职责。名称不同但身份已核实的实例优先复用，统一对应引用后复查。Analyst、Executor、Verifier 是按 Task 启动的 Worker，不需要三个常驻 Bot。交接使用 `orca bot list` 核实的唯一可达目标，不依赖旧 ID。缺少运维技能、Jenkins/云助手接入或发布授权时只关闭发布能力，安装验收不触发构建发布或清理。

如已批准修改现有 Bot，使用设置面板或 `orca bot set --environment local --bot "$bot_name" --agent "$agent" --model "$model_id" --effort "$effort" --json`。变量取已核准的具体值，不支持的参数省略。换 Agent 可能清空模型设置，修改可能影响后续轮次。用空闲新会话核实，勿重置运行中的 Chat。

## 6. 初始化和验收

```sh
cd "$team"
uv run --script scripts/harness.py init
uv run --script scripts/validate.py --help
uv run --script scripts/quality_gate.py --help
if test -n "$project"; then uv run --python 3.12 python -B scripts/project_registry.py "$project" --document MODULES.md; fi
uv run --script scripts/doctor.py
uv run --python 3.12 --with jsonschema==4.26.0 python -B -m unittest discover -s evaluations
```

`project` 取第 4 节已登记的项目 ID。零项目时跳过项目查询，保持派单关闭，验完 Home 即止。空包的 `doctor.py` 会显示「待接入项目」，正式派单入口仍拒绝空注册表。`init` 只初始化本机 `.harness/state.sqlite3` 及表结构，可重复执行，不清空已有记录。`project_registry.py` 生成引用，不保证文档存在。`doctor.py` 只读查询本机，退出 1 看 `errors`，退出 0 仍须逐条处理 `warnings`。脚本不判断会话归属、凭据有效性、真实派单权限或测试质量。检查单测的失败、错误及跳过项，Seatbelt 不可用时不能宣称构建隔离已验证。

1. **Home 咨询**。请总监「只列你的职责、团队根目录、登记项目 ID 和当前允许的操作，不创建 Run」。核对本机实际列表，不能出现旧团队项目。
2. **开派单前**。核实运行端能限制 Worker 的文件、工具、网络和凭据，禁止 Worker 改团队策略或另行派单。Harness 只做准入，Seatbelt 限构建测试子进程。完整隔离需在专用执行端或 VM 验证。确认项目、模型、预算和入口授权后，才将 `local_worker_dispatch_enabled` 改为 `true`。关闭时禁止 `launch`、门禁 `start`、`replay`，不能直调 `worker-start` 绕过。
3. **只读联调**。获准试跑后，由总监在独立事项中处理「请派 Analyst 只读核查 demo-api 的启动入口和运行时版本，附冻结 SHA、文件和行号。禁止改动、构建和测试。」换成已接入项目的已知事实。在该支线核 `orca orchestration run-current --environment local --json --full`，仅确认无绑定且为新事项才建 Run。按[调度](workflows/coordination.md)校验 Task，走 [Harness](workflows/harness-operations.md)。核对 Worker 的 `worker_done`、模型证据和原会话回复。再追问依据，须复用原事项。安装 AI 不冒充总监创建任务。
4. **写入和验证**。只有用户明确要求试写时，选获准的测试仓和文件，检查首写 Worktree、基线及 `ask/reply` 放行、候选 SHA、自测、独立 Verifier、[质量门禁](workflows/quality-gates.md) 同版本结果。验证结束不附带合并、推送、发布或删 Worktree。

## 7. 飞书桥接

使用随目录提供的 [Feishu Agent Bridge 0.8.8](vendor/feishu-agent-bridge-0.8.8.tar.gz)。来自本机已安装的 MIT 版本，含 `LICENSE`、`THIRD-PARTY-NOTICES.txt`、源码和 `dist`。本地版兼容小写 `structworker` 回执。插件可在本机执行代码，先审查来源、内容和权限。无需另行 npm 构建。

### 先查后装

```sh
orca plugin list --environment local --json
```

目标 `pluginKey=local.feishu-agent-bridge`。若 `status=running`、`needsReconsent=false`、`source.contentHash` 与下列值一致，直接去绑定。若已安装且停用，核实来源后执行 `orca plugin enable local.feishu-agent-bridge --environment local --json`，按实际指纹审批。已运行的不同版本先查变更，保留现有配置。社区版 `evanbiz08.feishu-agent-bridge` 是另一个实例，不能同时连接同一 App。不要删除旧机器人或复用旧监听器。

仅新装时执行下段，在新的私有目录解包。保留解包目录供 Orca 追踪来源。验证失败停止安装。

```sh
cd "$team"
archive=vendor/feishu-agent-bridge-0.8.8.tar.gz
digest=d5a9cffcfe2c817638781cb3984ba088f6427c86b8efc56699f45bdc80b1d1c0
mkdir -p "$HOME/.local/share/orca-dev-team"
bridge="$(mktemp -d "$HOME/.local/share/orca-dev-team/bridge.XXXXXXXX")"
printf '%s  %s\n' "$digest" "$archive" | shasum -a 256 -c - &&
  tar -xzf "$archive" -C "$bridge" &&
  orca plugin validate "$bridge" --json &&
  orca plugin inspect "$bridge" --json
```

核 `result.valid=true`、`plugin.pluginKey`、版本和 `result.contentHash` 为 `516399828f2589a535ee583dcd96d93f1429cd5ed8ecaddfd7fcb3e8553d895e`。核对通过后运行 `orca plugin install "$bridge" --environment local --json`。若返回 `approval_required`，展示本次 trusted-worker 的权限摘要，用户同意后用 Orca 给出的原命令和 `--approve` 指纹重试。压缩包 SHA、内容哈希都不能当审批指纹。`approval_stale` 需重新核对。

### 配置并验证长连接

1. 在总监工作区点「+」→「Feishu Agent Bridge」。先查已有连接的企业、应用、机器人和实际工作区。面板别名可能与飞书应用名不同。按同一应用和 `worktreeId` 复用，禁止按别名重复建应用。
2. 新企业应用选[扫码接入](BOTS.md#扫码接入)，由本人扫码。已有应用选[手动接入](BOTS.md#手动接入)，在[飞书开放平台](https://open.feishu.cn/app)开启机器人能力。App ID、App Secret 只填插件凭据面板。不要读取、复制或提交 `~/.feishu-agent-bridge/bots.json`、密钥、聊天和插件存储。
3. 「角色设定」要求按当前工作区 `SOUL.md`、团队 `AGENTS.md` 及 `workflows/intake.md` 处理消息和恢复。「上下文 / 规范目录」填团队根的绝对路径。已有工作区指令已正确引导读取团队文件时可保留。绑定本地 `狗头军师(研发总监)` 的实际工作区，核对 ID、路径、Agent、模型。私聊回复，群聊仅 @ 触发，关闭「同一群共享 Orca 会话」，开启主动推送。
4. 新接入先用测试名单及「需确认模式」。已获准正式接入的范围按[入站](workflows/intake.md)保留。放开一个群就允许其中所有成员发起日常研发。自动执行或确认卡均不替代合并、推送、生产发布等授权。
5. 手动接入开通应用身份 `im:message`、`im:message.p2p_msg:readonly`、`im:message.group_at_msg:readonly`、`im:message:send_as_bot`。流式卡片加 `cardkit:card:write`，资源、群查询、语音、文档按[权限表](BOTS.md#开通权限)选。开启并保存插件机器人，保持 Orca 在线，再分别启用[长连接事件](https://open.feishu.cn/document/ukTMukTMukTM/uYDNxYjL2QTM24iN0EjN/event-subscription-configure-) `im.message.receive_v1` 和[卡片回调](https://open.feishu.cn/document/event-subscription-guide/callback-subscription/receive-and-handle-callbacks) `card.action.trigger`。扫码接入也要核对。检查企业、可用范围、版本发布及审批，重新连接看「已连接」。
6. `uv run --script scripts/doctor.py --feishu` 只查插件。由获准测试者[试发](BOTS.md#试发两条消息)，验证私聊、群内 @、非 @ 静默、同话题续问、不同话题隔离。再验一次授权的只读派单，确认最终结果回原话题，无跨会话推送或 `NO_REPLY`。未获外发授权时只做本地检查。其他飞书机器人用独立 App 和绑定，不增加研发入口。

## 8. 知识库和本地检索模型

只在已接入项目且需要知识维护时启用。通用包的 `policies/qmd.json` 默认保留空项目列表，先按下述格式补入获准的知识来源。每个项目对应一个对象，`repo_id` 来自本机注册表。仅填确实存在并获准的文档。

```json
{"id":"demo-api","context":"示例 API 的模块及业务规则","sources":[{"repo_id":"替换为本机 UUID","ref":"refs/remotes/origin/main","baseline":"替换为可信完整 SHA","documents":["README.md"]}]}
```

未启用时按 [projects.md](projects.md) 直接引用已授权文件。团队目录不含知识正文、模型权重、索引或旧检查点。空目录即使索引检查通过，也不能据此宣称业务知识已恢复。

1. 按 [QMD 包定义](https://github.com/tobi/qmd/blob/main/package.json) 准备 Node ≥ 22。先 `command -v qmd` 和 `qmd --version`，缺失时按仓内固定版本安装 `npm install -g @tobilu/qmd@2.9.0`。`policies/qmd.json` 的 `qmd.executable` 填本机可执行文件绝对路径，`version` 填核准的版本号。其他版本先验证兼容性。脚本只继承精简环境，不能依赖 shell 别名。
2. 核对 v2 策略中每个项目的 `id/context/sources`。每个来源用同项目的 `repo_id`、本地 `refs/remotes/origin/<分支>`、可信完整 `baseline` 和 `documents` 相对 Markdown 路径。新建基线先核准稳定提交。已有基线和检查点必须是当前稳定提交或其祖先，禁止为消除差异直接改成最新 SHA。维护 Bot 不执行 fetch、pull 或 checkout。缺历史由仓库负责人按授权补齐。下面的 `repo`、`branch` 取该来源对应仓库和稳定分支，`baseline` 取已登记的完整基线。

```sh
ref="refs/remotes/origin/$branch"
git -C "$repo" rev-parse --verify "$ref^{commit}"
git -C "$repo" merge-base --is-ancestor "$baseline" "$ref"
```

退出 0 才通过。以上均为本地观察，不代表远端最新状态。

3. 既有 `~/.config/qmd/index.yml` 先审阅所有路径、模型及钩子，不覆盖、不盲目重算指纹。使用默认业务索引的更新会覆盖该索引下的集合，不能混入未获准的目录。全新且默认索引未被占用时，可以用下段生成目录和配置。使用普通目录，不能有符号链接。先核 `knowledge.root/config/database` 分别为 `~/knowledge`、`~/.config/qmd/index.yml` 和 `~/.cache/qmd/index.sqlite`，以下脚本按这三个默认路径执行。

```sh
uv run --python 3.12 --with PyYAML==6.0.3 python -B -c '
import json, pathlib, yaml
home = pathlib.Path.home()
root, config = home/"knowledge", home/".config/qmd/index.yml"
if config.exists() or (home/".cache/qmd/index.sqlite").exists():
    raise SystemExit("已有 QMD 配置或数据库，转人工比对")
registry = json.loads(pathlib.Path("projects.json").read_text())["projects"]
policy = json.loads(pathlib.Path("policies/qmd.json").read_text())
collections = {policy["knowledge"]["shared_collection"]: {"path":str(root), "pattern":"*.md"}}
for p in policy["projects"]:
    name = registry[p["id"]]["qmd_collection"]
    if name in collections:
        raise SystemExit("重复 Collection")
    collections[name] = {"path":str(root/"projects"/p["id"]), "pattern":"**/*.md"}
for folder in [config.parent, home/".cache/qmd", *(pathlib.Path(c["path"]) for c in collections.values())]:
    if folder.resolve() != folder:
        raise SystemExit("请使用无软链接的规范路径")
    folder.mkdir(parents=True, exist_ok=True)
models = {
    "embed":"hf:ggml-org/embeddinggemma-300M-GGUF/embeddinggemma-300M-Q8_0.gguf",
    "generate":"hf:tobil/qmd-query-expansion-1.7B-gguf/qmd-query-expansion-1.7B-q4_k_m.gguf",
    "rerank":"hf:ggml-org/Qwen3-Reranker-0.6B-Q8_0-GGUF/qwen3-reranker-0.6b-q8_0.gguf"
}
with config.open("x") as f:
    yaml.safe_dump({"collections":collections,"models":models}, f, allow_unicode=True)
'
```

4. 恢复获准的 `~/knowledge/projects/<项目ID>/` 正文，根目录只放共享 Markdown。没有正文时由知识库管理员从登记的稳定快照核实并编写，脚本只负责快照、检查点和索引。审查 `index.yml` 后运行 `shasum -a 256 "$HOME/.config/qmd/index.yml"`，经管理员确认才将结果登记到 `knowledge.config_sha256`。不使用旧机指纹放行新配置。
5. 获准下载后用 `qmd --index index pull` 准备向量、查询扩展和重排模型，基准机三份 GGUF 约 2.1 GiB，另留索引和推理空间。核 `qmd --index index collection list` 的路径与匹配范围，项目用 `**/*.md`，共享用 `*.md`。脚本更新时会调用 `update` 和 `embed`。

```sh
uv run --python 3.12 python -B scripts/knowledge_sync.py list
uv run --python 3.12 python -B scripts/knowledge_sync.py status
```

6. `pending` 为空才按[知识维护手册](workflows/knowledge-maintenance.md)由独立 Bot 逐项目 `begin`，根据冻结快照审阅、必要时写正文、用同一 `run_id` 执行 `complete`，最后一次 `refresh-index`。`busy` 不抢锁。再次查 `status` 和 `uv run --script scripts/doctor.py --qmd`，要求 `index_healthy=true`，用 `qmd --index index search '已知业务词' -c "$collection"` 验证命中已知文档，`collection` 取注册表值。
7. 只有获准定时维护时，先 `orca automations list --environment local --json` 去重。在「知识库管理」Bot 新建定时任务，按授权时区和频率每次开新会话，提示词用「按 workflows/knowledge-maintenance.md 串行增量巡检所有登记项目，最后刷新业务索引。无变化只报一句，busy 即停，不做深审」。不为 QMD 另建 LaunchAgent。

## 9. 集中巡检

`maintenance.py` 会核对派单、保存告警并释放**已证实退出**的写锁。它会写状态。已有环境先检查运行服务和日志，确认没有别的实例，不作为只读自检执行。新机初始化后在获准的本机终端先手动验证一轮。

```sh
label=local.orca.harness-maintenance
domain="gui/$(id -u)"
plist="$HOME/Library/LaunchAgents/$label.plist"
launchctl print "$domain/$label"
uv run --python 3.12 python -B scripts/maintenance.py
```

首次 `print` 找不到服务属正常情况。应核对 `monitoring`、`active_alerts` 和 `reconcile_errors`，不能只看退出码。`busy` 表示已有执行者，`ALERT/UNKNOWN` 查原事项。`--scheduled` 在无存量告警和未结派单时可无输出。

需要每 15 分钟巡检时，生成**本机副本**。通用模板只含调度参数，不能直接加载。下段以标准 Orca 安装为例，`cli` 必须指向第 2 节核实的同一绝对可执行路径。

```sh
py="$(uv python find 3.12)"
cli="$(command -v orca)"
draft="$(mktemp -d)/$label.plist"
(
  set -e
  test -x "$py"
  test -x "$cli"
  test -d "$team/.harness"
  "$py" -B -c '
import os, pathlib, plistlib, sys
team, cli, draft, py = map(pathlib.Path, sys.argv[1:])
label = "local.orca.harness-maintenance"
cfg = plistlib.loads((team/"schedules"/(label+".plist")).read_bytes())
assert cfg["Label"] == label and cfg["StartInterval"] == 900
assert all(p.is_absolute() for p in (team, cli, py))
cfg["ProgramArguments"] = [str(py), "-B", str(team/"scripts/maintenance.py"), "--scheduled"]
cfg["WorkingDirectory"] = str(team)
dirs = [str(cli.parent), str(pathlib.Path.home()/".local/bin"), "/opt/homebrew/bin",
        "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
cfg["EnvironmentVariables"] = {"PATH":os.pathsep.join(dict.fromkeys(dirs)), "ORCA_CLI_COMMAND":str(cli)}
cfg["StandardOutPath"] = str(team/".harness/maintenance.log")
cfg["StandardErrorPath"] = str(team/".harness/maintenance.error.log")
with draft.open("xb") as f:
    plistlib.dump(cfg, f)
' "$team" "$cli" "$draft" "$py"
  plutil -lint "$draft"
  plutil -p "$draft"
)
```

保留 `-B`、`--scheduled`、`StartInterval=900` 和 `RunAtLoad=true`，不要向服务注入登录密钥。已有服务功能正常且等效就复用。需修复时先备份，核准目标且当前空闲后才用 `launchctl bootout "$domain/$label"` 卸载该服务。加载会立即执行，确认手动检查已通过。

```sh
mkdir -p "$HOME/Library/LaunchAgents"
install -m 600 "$draft" "$plist" &&
  launchctl bootstrap "$domain" "$plist" &&
  launchctl print "$domain/$label"
tail -n 3 "$team/.harness/maintenance.log" "$team/.harness/maintenance.error.log"
```

按计划间歇运行，`state = not running` 可表示两次巡检间空闲。核对加载路径、最近退出码和时间，不重复 bootstrap。若新配置失败，停用本次加载的服务，恢复备份的 plist 和原加载状态。

## 10. 故障恢复和交付

| 差异 | 处置与复验 |
| --- | --- |
| 命令在终端可用，Bot 或巡检找不到 | 分别核 PATH、ORCA_CLI_COMMAND、Python 和技能链接。在实际运行端复跑技能预演及 `doctor.py`。检查 uv 缓存权限，不能用管理员账户代跑 |
| 安装后出现旧项目、UUID 冲突或缺本地分支 | 核绝对 Git 根、本机 repo list、注册表及策略。只修错配的引用。不能用当前 HEAD 代替已冻结 ref |
| 总监只回复咨询，不派单 | 分别检查 `SOUL.md`、授权、开关、技能、模型及项目白名单、预算、Run 绑定和写锁。不要靠新建另一个总监或另开 Run 消除失败 |
| 未结派单、启动超时、存活不明 | 交原 Coordinator 按[原生恢复](workflows/harness-operations.md#原生路由审批和恢复)核 Run、Task、Dispatch、原请求和退出证据，必要时 `reconcile`。缺请求 ID 不回放；不清库、不手动解锁、不重派 |
| 飞书已连接却无结果 | 查发布范围、名单、群 @、事件与卡片回调、绑定的工作区和话题、主动推送及桥接版本。会话归属不明时暂停关联入口，保留原 Chat，见[排错表](BOTS.md#常见问题) |
| QMD 指纹、祖先关系或索引异常 | 保留检查点，核稳定源、路径、配置变更及本地模型。禁止自动改基线、改指纹、`abort` 或删除索引 |
| 变更后更差 | 仅还原本轮修改的配置和服务，保留期间产生的任务、告警和审批。复跑原失败检查及相邻能力，不用 `git reset --hard` 或覆盖整目录 |

**交付给用户**　针对 Home、各项目只读派单、写入与验证、飞书、知识库、巡检、发布、清理，分别填「已实测 / 仅配置 / 未启用 / 阻塞」。记录变更、备份位置、命令结果、失败和跳过项、下一步所需授权及回滚方式。只报告必要证据，隐去密钥、人员、会话内容及内部标识。重跑应复用已有 Bot、仓库、插件、索引和服务，不新增重复项。

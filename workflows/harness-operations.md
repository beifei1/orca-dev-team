# Orca Harness 本机运行

## 派单和权限

**`local_worker_dispatch_enabled: false` 时禁用 `launch`、门禁 `start`、`replay`，禁止改走原生派单。** 可巡检、查状态、门禁 `check`。恢复前须验证 Worker 权限隔离、入口约束并获放行。

Coordinator [校验 Task](coordination.md#建单与收件)，核[策略](../policies/harness.json)白名单（项目、角色、类型、Repo、Agent、本地运行端）和[模型授权](#模型核验与变更授权)。本 Run 实现或修复候选的代码评审、独立测试、合并走[质量门禁](quality-gates.md)。其余已有 Task 按复用或首写二选一。

```sh
team="$HOME/orca-team/orca-dev-team"
harness="$team/scripts/harness.py"
uv run --script "$harness" init
uv run --script "$harness" launch --run "$run_id" --task "$task_id" --agent "$agent" --worktree-id "$worktree_id"
uv run --script "$harness" launch --run "$run_id" --task "$first_write_task" --agent "$agent" --new-repo "$repo_id"
```

- 首写锁 Repo 和基线，显式跳过未核实 setup。[核对绑定](coordination.md#规划和基线)后才放行。复用传 Task 的完整 Worktree ID。
- 验收构建和测试用 macOS Seatbelt 隔离。源码只读，仅临时目录和获批输出可写，默认断网，不继承凭据。工具及离线缓存按 Repo 的 `validation` 配置。
- 本机入口只验准入，直调 CLI 或改策略可绕过。Worker 工具、文件和凭据隔离须另行注册并验证独立 VM 或执行端。

## 模型核验与变更授权

1. [路由](../models.yaml)仅为偏好，用户指定优先。每次登记主机、Agent、Model、Effort 和授权依据。续跑、返工保留原组合并复核。
2. 在目标端用 `orca agent installed` 查 Agent，按需 `orca agent models` 查原生 ID 和 effort。启动能力另核历史回执或已验证能力。`existing_binding` 沿用总监 Bot 绑定。
3. 仅已授权且运行端支持才传 `--model`，`--effort` 还须同时传获批模型。已核实默认值省略参数，`default` 只作记录。独立验证优先用不同于实现的授权模型体系，人员和范围也须独立。
4. 默认值不明、不可用、额度不足、不支持、路由不符或启动失败，停相关 Task 上报。改任一项含降档、替代、退回默认均须用户明确授权留痕。回执分列请求值和实际值，无证据填「未核实」。

## 原生路由、审批和恢复

以下子命令用 `uv run --script "$harness"`。

**路由**　按[入站](intake.md)核实支线及来源。`launch`、门禁 `start`、`approval-record`、`replay` 使用 `run-current` 核实当前原生绑定与指定 Run 一致，缺失或冲突即停。历史入站表仅留档，无新增认领。

**日常派单**　按[日常研发](intake.md#日常研发)登记请求和范围。分析、设计、调查、评审和测试使用 `read_only`，实现和修复使用 `authorized_write`，明确填写 `authorization.scope`。均不调用 `approval-record`。按已获准的模型和运行端派单，无需飞书发信人另证身份。

**合并审批**　按[来源与审批](intake.md#来源与审批)及[交付](delivery.md)核原消息后登记，绑定 Run、Task、当前原生 Chat 和完整 spec。登记及派单均查项目、来源的 `merge_approvers`。推送远端授权可在飞书私聊或群组中作出，登记时 `--source feishu`，`proof` 写飞书原消息引用；与 Orca 原生审批等效，不重复确认。旧记录凭有效原审批重登，冲突拦截。

```sh
uv run --script "$harness" approval-record --run "$run_id" --task "$merge_task" --actor owner --source orca --proof "$native_message_ref" --decision approved
```

- 合并审批仅登记已核验的 owner 决定；`source` 取 `orca` 或 `feishu`（飞书私聊/群组授权），`proof` 写可追溯原生事项、审批、当前 Chat 原文或飞书原消息引用（无消息 ID 时记录原文及可核对时间，不编造 ID）。Harness 自动附当前原生 Chat ID；身份与授权内容仍由 Coordinator 按入站规则核实，飞书授权须核实发送者为项目 `merge_approvers.feishu` 所列授权人。
- 按已核验授权范围一次登记，无需重复点 Orca。Coordinator 只处理同 Run/Task 对应 pending Gate，按当前版 `gate-resolve --id <gate_id> --resolution <实际决定及原消息引用>` 提交并复核状态和范围。工具安全确认仍适用。

**写锁**　派单前同一 SQLite 事务登记参数、预算和逐仓跨 Run 互斥锁。同 Task 首次启动、以同一失败 Dispatch 为父的重试各限一次登记。Task、Dispatch、消息状态归 Orca。

**恢复**　异常用 `reconcile --run "$run_id" --task "$task_id"`，重试链附 `--retry-of "$previous_dispatch_id"`。

- 结果不明、缺请求 ID 或退出未证实，保留锁并人工核对。仅 Orca 已结算且 Worker 确已退出，或持久记录证实同 Dispatch 自有资源及终端均已回收，才释放锁。
- 原请求 ID 明确、查询可回放且无对应新 Dispatch，才可原参数 `replay`。最新 Dispatch 明确失败且退出，获授权才可 `--retry-of` 重试同 Task。

## 预算与巡检

上海自然日默认每项目 24 次、全团队 60 次。响应未知计次，原请求回放不重计。模型计费另记，仅报归属明确的原生 token 或账单，缺失填 `UNKNOWN`。`monitoring.py --config` 设用量或币种阈值。

### 集中巡检

[LaunchAgent](../schedules/local.orca.harness-maintenance.plist) 登录加载，每 15 分钟跑 `maintenance.py --scheduled`。只在有未结派单或存量告警时查 Orca，确证退出后更新本机记录及写锁。不触发[知识维护](knowledge-maintenance.md)。

合并验证后或排查 Run 时立即巡检。共用 `.harness/maintenance.lock`，`status=busy` 留证后由集中调度接续。Coordinator 核本 Run 的 `monitoring=ALERT`、`UNKNOWN` 和非空 `reconcile_errors`。报告用 UTC。

```sh
team="$HOME/orca-team/orca-dev-team"
PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH" /usr/bin/python3 -B "$team/scripts/maintenance.py"
/bin/launchctl print "gui/$(id -u)/local.orca.harness-maintenance"
tail -n 5 "$team/.harness/maintenance.log" "$team/.harness/maintenance.error.log"
```

### 只读监控

```sh
python3 "$team/scripts/monitoring.py" --state "$team/.harness/state.sqlite3" --alerts "$team/.harness/alerts.sqlite3"
```

查 Worker 存活、心跳及人工等待。告警按 Run、Task、尝试、类型去重。状态、锁、告警保留在 `.harness`，旧 `.harness/qmd` 仅存档。回退先停巡检，启动不明或 Worker 未退出的仓继续停派写任务。

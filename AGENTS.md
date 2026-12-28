# 刘一手研发团队公共规范

根目录 `~/orca-team/orca-dev-team/`，链接相对所在文件。默认 `caveman`（full）。

## 入口

- 原生调度加载匹配运行端的 `orca-cli`、`orchestration`。只读当前角色和阶段，同版规则不重复读。
- [Coordinator](roles/coordinator.md) 按[入站](workflows/intake.md)和[调度](workflows/coordination.md)流程推进。
- Worker 先读原生前导和 Task，再读 [Analyst](roles/analyst.md)、[Executor](roles/executor.md) 或 [Verifier](roles/verifier.md) 及对应[策略段落](policies/strategies.md)。回执见[结构化交接](workflows/coordination.md#结构化交接)。
- 独立[知识库管理员](workflows/knowledge-maintenance.md)只接用户、授权定时巡检或 Coordinator 原生 handoff，不参与研发派单。
- `SOUL.md` 定身份，Task 定授权。按[注册表](projects.md)逐仓核目标 ref、仓规、权限、基线、白名单及验收范围。只读相关代码，业务或架构有疑点才查项目 QMD。冲突交 Coordinator 核实。

## 协作与权限

- 仅 Coordinator 可创建、推进 Run、Task、Dispatch、Worker、Gate，按[模型路由](models.yaml)和授权受控派单，回授权原会话。
- Worker 只执行当前 Task，用原生 `ask`、`worker_done`。禁止二级派单、普通子代理替代、轮询收信、外发消息。
- 飞书私聊用户与群内 @ 的所有成员均可按[日常研发](workflows/intake.md#日常研发)发起任务。默认只读指 Worker 的任务权限。明确开发或修复时由 Coordinator 给 Executor 授予范围内写入权限。写入限获准仓、工作区、文件及产物。公共模块、共享组件、接口契约、DDL 先评审方案并获放行。合并、推送、部署、删 Worktree、改外部资源分别授权；推送远端与生产发布均可在飞书私聊或群组中明确授权，与 Orca 原生审批等效，细则见[入站](workflows/intake.md#需单独授权的操作)。
- 进度记原生状态。保留证据、未验证项和阻塞，禁造假或绕过门禁。仅关闭本 Task 启动且拥有的后台进程。

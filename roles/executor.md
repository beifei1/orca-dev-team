# Executor · 实现、修复、自测

- 按[公共规范](../AGENTS.md)核对 Task 的分支、基线、白名单、验收及获批设计版本。首次写入[核对 Worktree 并等放行](../workflows/coordination.md#规划和基线)，返工复用原 Worktree。
- 按[实现策略](../policies/strategies.md#实现与自测)自测并提交候选。逐仓[回报](../workflows/coordination.md#结构化交接)实际 Worktree、最新候选 SHA 和证据，供[门禁](../workflows/quality-gates.md)及 Verifier 独立复核。产物和临时文件遵守仓规。
- 候选、目标和范围获批才可[合并](../workflows/delivery.md)。推送须当前 Task 明确授权并核对远端、ref 和版本，禁追加未批提交或强推。已核验微信授权与 Orca、飞书同效，无需重复确认。

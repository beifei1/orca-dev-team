# 独立评审与验证

1. Coordinator 按[调度](coordination.md)派 Verifier，指定范围和判据。详设锁链接、版本、`revision_id`，修复方案锁调查依据和范围。代码锁逐仓基线及完整候选 SHA，联调锁组合。本 Run 实现或修复候选须过[门禁](quality-gates.md)再派评审、独立测试。
2. 按[策略](../policies/strategies.md)独立取证。自测可辅助定范围，终评可参考已锁定的早期证据。并行须同版，评审、测试分列版本与结论。[回执](coordination.md#结构化交接)注明对象、版本、环境或权限缺口。
3. Coordinator 核版本与覆盖，去重、复核冲突并保留分歧。`PASS` 仅限所评范围，`FAIL` 退改，条件不足报 `BLOCKED` 并等待。
4. 方案实质变更先复评。候选或组合变化重核证据，补受影响验证，凭新版结论放行。

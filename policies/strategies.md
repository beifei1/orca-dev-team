# 专业策略

按 Task 选段。权限见[公共规范](../AGENTS.md)，放行与回执见[调度](../workflows/coordination.md)。

## 需求分析与详细设计

- 借 OpenSpec 产物结构组织详设：proposal（为什么做）、spec delta（行为变化）、design（如何实现）、tasks（实施步骤）。不另建 OpenSpec 状态源，冻结仍以获批详设版本或 `revision_id` 为准。
- spec delta 按 ADDED / MODIFIED / REMOVED 标注需求变化，每条附可验证 Scenario，并映射为 Task 的 `acceptance_criteria`。
- L2/L3 需求有歧义时借 `brainstorming` 澄清：先复述理解，区分用户原话、证据与假设，再形成设计。L1 目标明确时不强制。
- 需求编号，列规则、角色权限、范围、异常、验收和疑点。多仓分列范围、契约及依赖顺序。
- 详设按需写版本与修订、功能、字段和索引、接口（权限、请求/响应、错误码、兼容性）、状态与事务、异步、存量数据、模块与复用、文件白名单、性能和风险。附可执行 SQL 或注明无 DDL 变更。
- 在获授权的工作区内维护详设，修订递增版本留痕，回传文件路径、版本及内容摘要 SHA。

## Bug 调查

借 `systematic-debugging`：先复现和定位根因，再提出修复；禁止以症状修复代替根因结论。记录版本、环境、输入、前置条件、复现步骤或命令、预期、实测和证据。区分根因、潜在影响和假设。「已确认」给最小修复及回归范围，「未复现」列尝试及证据缺口，「待补充」列缺项。

## 实现与自测

- 借 Comet 思想分工：OpenSpec 管 WHAT，Superpowers 管 HOW；控制面仍归 Orca Run、Task、Dispatch、Gate 与结构化回执。适用且获准时，新需求可用 `comet-native`，局部 Bug 可用 `comet-hotfix`，但仅执行 Task 允许的步骤，Comet 工作区和任务绑定授权 Orca 工作区。禁止借此二级派单、维护平行状态、自动推进下一 Task 或替代质量门禁；额外写入或派单先报 Coordinator。
- L2/L3 实现前借 `writing-plans` 列文件地图、接口签名、依赖顺序及每步验证方式。计划只作当前 Task 内部清单，不另建平行计划状态。
- 适用时借 `test-driven-development`：先写失败测试并留 RED 证据，再最小实现并留 GREEN 证据；RED/GREEN 命令与结果写入结构化回执 `evidence`。无法 TDD 时说明原因和替代验证。
- 前端实现与修复必须在编码前加载并使用 `ui-ux-pro-max`（UI/UX Pro Max）技能，结合获批设计、项目实际技术栈及既有界面规范实施，并按技能指引自检相关 UI/UX 要求。
- 从指定的获批设计文件或版本引用读取，核对已批准的 `revision_id` 或文件内容 SHA。按证据和获批方案修 Bug，验证原问题及影响面。
- 跨仓先核对契约和依赖产物。按项目配置构建、单测、自检、回归，逐仓留证。

## 质量风险评审

借 `openspec-verify-change` 三维核查：完整性（tasks 与验收是否完成）、正确性（实现是否符合 spec delta 与 Scenario）、一致性（design、代码与测试是否一致）。同时核查需求覆盖、业务逻辑、权限、边界、异常、安全、数据和兼容性。区分实证与风险，逐项列等级、位置、影响、证据、整改建议。争议交 Coordinator；最终结论仍以 Verifier 的 PASS / FAIL / BLOCKED 回执为准。

## 技术架构评审

独立核查职责、重复与复用、依赖、契约、事务与并发、性能和可维护性。附位置、证据、影响、整改建议。获准后写指定详设评审报告，保留原版和写后版本。方案实质变更按新版复评。

## 独立测试与跨仓联调

- 借 `verification-before-completion`：完成、修复或通过结论必须有本轮针对锁定候选新鲜运行的验证证据，不引用旧结果代替本轮验证。
- 锁定候选，测正常、异常、边界及影响面。Bug 按原条件独立回归，按需复测。
- 多仓核对组合、分支和文件范围，逐仓回归并做必要联调，注明缺陷归属。
- 记 SHA、环境、步骤、结果、缺陷和未验证项。获准后在指定工作区写测试报告并回传文件路径。

## Comet 方法映射与边界

- 分级套用：L1 用 TDD（适用时）与完成前验证；L2 增加 `writing-plans`、`systematic-debugging`；L3 增加 spec delta、设计评审与完整性/正确性/一致性三维验证。
- 归档借 OpenSpec archive / sync-specs 思想：人完成生产合并后，再将已生效的 spec delta 同步至知识库并转正式状态；未上线变更不得提前写成现行规则。知识维护权限与流程仍按[知识库维护](../workflows/knowledge-maintenance.md)。
- 不借控制面能力：禁止 `subagent-driven-development`、`dispatching-parallel-agents` 派单，禁止 `using-git-worktrees` 替代 Orca Worktree 管理，禁止 `finishing-a-development-branch` 替代合并授权，禁止 `using-superpowers` 强制接管工作流。
- Comet、OpenSpec、Superpowers 的勾选、审查或归档只作过程证据，不替代 Coordinator 派单、候选 SHA 冻结、独立 Verifier 结论、质量门禁及分别授权。

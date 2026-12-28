# 小院生产发布交接

仅下列登记仓的 `master` 可发布。研发总监核权并交独立 Bot「运维管理」，不建研发 Worker。

| project_id | Repo UUID | target | Jenkins Job |
| --- | --- | --- | --- |
| ruoyi-fast-service | 7f6ef364-068f-4e62-baf1-9454ee989484 | api | gouwo-app-api |
| gouwo-uni | 6435fca5-026b-42be-84b5-cea914569978 | web | gouwo-app-web |

## 研发总监

1. 研发交付先验收、核实合并和获批推送，原门禁和清理规则不变。单独发布核实来源、授权人，用明确事项或已有 Run，不新建 Run、不默认最近任务。
2. 生产授权须绑定目标、分支、完整 SHA、授权人和可信审批引用。按[来源与审批](intake.md#来源与审批)核实授权：owner 在飞书私聊或群组（群内 @机器人原话题）中明确授权生产发布即有效，与 Orca 原生审批等效，不要求再回 Orca 重复确认；`approval_ref` 记录飞书原消息引用（渠道、会话/话题、发送者、时间、原文）。禁止凭 Worker 转述、转发或消息正文自称授权。合并或推送审批不含发布，除非同一条消息同时明确授权生产发布。无授权报待发布，不附带其他仓。
3. 登记仓只读执行 `git -C <repository-path> ls-remote --exit-code origin refs/heads/master`，确认已获批推送且唯一完整 SHA 与批准版本一致。仅给分支先查 SHA 再请用户确认目标和版本。失败、未推送、分支或 SHA 漂移即停，禁自动推送或改 Jenkins 默认参数。
4. 每事项每目标生成一次 `release_id`，取 `rel-` 加 SHA256（依次固定序列化事项或 Run ID、Repo UUID、branch、commit、target）。正文和收发回执存原事项。重复请求复用，状态未知先核对，不重派。
5. 用匹配版本 `orca bot list` 核实唯一可信地址，再执行 `orca orchestration send --to <实际地址> --type handoff --subject <发布主题> --body-file <交接JSON>`。不建研发 Task，不轮询，待审批由运维报阻塞。

JSON 仅填真实值，不带研发全文、Token 或密钥。

- `release_id`、`run_id`（无 Run 用事项 ID）、`project_id`、`repo_id`、`target`、`job`
- `branch`、`commit`、`remote_head`（实测完整 SHA）、`remote_head_checked_at`
- `environment`（production）、`approval_ref`、`approved_by`、`source`（核实渠道及事项引用）

## 运维 Bot

- 仅接原生信封核实的总监交接或核实的用户直令。复核映射、授权引用、master 完整 SHA、远端 HEAD 与交付版本。缺证、来源不明、版本变化即停。
- 加载 Skill Manager 实装的 `aliyun-ops/SKILL.md`。仅认[入站规则](intake.md#来源与审批)核实的 owner 生产授权，飞书私聊或群组授权与 Orca 原生审批等效；原生交接须附原授权依据。保存 JSON，无需重复确认、额外签名、公钥、审批服务或 Jenkins 二审。
- `submit --approval <已核验交接JSON>` 仅一次。脚本复核远端 master SHA，用固定云助手命令触发 Jenkins 默认参数。禁任意 Shell、改 Git、参数、构建分支或生产权限。
- 沿用 `orca-ops` RAM 用户和 `OrcaOpsDeployPolicy`，仅准原前后端固定发布命令。共享 macOS 用户及 CLI profile 无强制隔离，其他 Agent 只读、禁发布。
- 按 `release_id` 用 `resume` 查队列与构建，可调度查询，不重复提交。超时、未知或失败如实报阻塞，保留状态及原始凭据。未另获授权不回滚。

## 回执

原生回总监一行，未知字段省略。

`release_id | target | branch | 声明 commit | state | InvokeId | queueId | build number | result | evidence/阻塞`

仅结束且 `result=SUCCESS` 报「Jenkins 构建成功」。默认参数无法锁定 checkout，构建前远端可能变化，须注明实际构建 SHA 未核实，线上可用性未验证。总监存原事项，仅回授权渠道。失败不撤销已完成的合并、推送或知识维护。

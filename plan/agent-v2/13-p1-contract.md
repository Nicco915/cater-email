# P1 配件单票接口

`workflow.run_ticket(root, ticket_id, source, *, runner=None, knowledge_repo=None, knowledge_revision=None)` 接收本地 XLSX 路径。运行器沿用 P0 `agent.run` 的异步签名和结果，默认使用该 SDK 入口。生成与审核各建独立 SDK 会话，审核先提交独立取证，宿主冻结后才允许读取申报包及给出结论。同一票的状态与产物保存在独立运行根下。

第二阶段审核返回 `{"verdict":"pass","level":"L1","reason":"…","differences":[]}`。拒绝使用 `reject` 并记录差异。宿主重放盲审证据、复核同票来源与坐标后才允许写表。调用结果为 `status="complete"`（含产物路径、审核、会话 ID 和摘要）或 `status="blocked"`（含原因、所处步骤及摘要）。完成票复查现存产物后返回，停票保留原有启动次数与记录。

生成包和盲审包使用相同的 JSON 契约。顶层键为 `invoice_no`、`destination`、`packages`、`gross_weight`、`quantity_total`、`net_total`、`amount_total`、`lines`。每条明细含 `part_code`、`qty`、`unit_price`、`net_weight`、`coo`、`hs_code`、`product_name`、`spec`。除明细数组外，每个字段以 `{"value":"0012","evidence":{"file_id":"f1","sheet":"Current","cell":"B4","raw":"0012"}}` 表示。P1 仅支持单个 XLSX、直接单元格取值、USD / kg，金额为数量乘单价。数字采用十进制字符串或 JSON 数字，编码必须来自文本单元格。业务确认、多文件、参考库匹配及复杂转换留待后续阶段。

原件的歧义目的国触发停票。文本标识保留前导零。P1 以同条明细同一原件行、唯一证据坐标、汇总复算及独立取证覆盖作为门槛。P2 可在现有校验入口扩充明细范围、排除原因、规则版本、业务确认和派生证据。

`validator.validate_parts(source, submission)` 返回 `VerifiedParts`，含 `source`、`source_sha256`、`submission`、`parsed`（核心 `PartsParseResult`）和 `destination`。程序复核坐标、原值、规范化、同条明细同一来源行、金额及重量/数量合计。`validator.compare_parts(verified, blind)` 独立重放盲审证据并逐字段比较含来源坐标，失败抛 `ValueError`；成功返回 `None`。`adapter.write_parts(verified, destination_dir)` 调用核心写表、回读并返回发布后的 `Path`，失败抛 `ValueError` 或 I/O 错误。工作流必须在独立审核通过后调用写表。

`knowledge.search_skills(repo, revision, role, query="")` 从配置指定的批准提交检索，角色取 `generator` 或 `reviewer`，结果项含 `name`、`summary`、`content`、`revision`。候选留在票内，运营方通过 Git 审批，并通过更换固定提交实现回退。

批准配置使用完整 Git 提交 SHA。检索只访问该提交树中的 `src/cater/agent_v2/skills/*/SKILL.md`，按角色和关键字查询。宿主以当前票身份调用 `submit_candidate(root, ticket_id, payload)`、`list_candidates(root, ticket_id)`、`read_candidate(root, ticket_id, candidate_id)`。候选包包含 `name`、`summary`、`content`、`purpose`、`boundary`、`dependencies`、`sample`、`tests`。批准前由运营方审查并脱敏，再将 Markdown 纳入 Git。新票通过固定新版 SHA 获得批准技能，回退到此前 SHA 即撤销可见性。旧票发现固定版本被切换时停票。

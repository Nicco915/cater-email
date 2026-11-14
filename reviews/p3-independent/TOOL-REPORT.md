# P3 独立审核门禁工具报告（run_audit.py v5）

- **任务契约**：主树 `plan/ai-integration/tasks/p3-audit-tool-handoff.md`、
  `tasks/p3-audit-review2.md`、`tasks/p3-audit-public-api-review.md`。
- **参考模板（只读）**：主树 `reviews/p2-independent/run_audit.py`。
- **v5 适配提交**：`c76c993`（`Adapt P3 audit to public ID-bound API and
  clean 2925cef gate`）；此前 v2-v4 提交 `34f82e0`、`7ecf6a0`、`252d903`、
  `bfa1a8a`、`4d0eb81` 等保留。只改 `reviews/p3-independent/`。
- **历史保留**：`REPORT.md`、`evidence/`、`results-9b8-business.json` 为
  9b8c576 首轮历史；review2 的 102 项矩阵/合成副本证据保留；未改写为
  修复后 PASS。
- **范围**：未改 `src/`、`tests/`、迁移/模板、`docs/testing-and-production.md`；
  未合并/拣选其他 worktree；未 push；未调用真实模型/IMAP/SMTP/Feishu/
  业务网络；未读 `.env`/keychain/商业 input/output/main runtime。

## 一、实际 clean checkout 门禁结果（v5）

**2925cef 使用协调者通过 Orca 登记的只读基线树**
`/Users/nz/orca/workspaces/cater/cater-p3-audit-baseline-2925`
（HEAD `2925cef`，`git status` clean；本审核未编辑/提交/切分支/移除该树）。
776a9ff/ba8088b 是任务期间在 clean HEAD 上的**初步核对**（只读临时
clone，已删除），不是正式修复后门禁；正式修复后门禁按协调者最新指示，
在正式交付的 clean HEAD 上另做。所有结果文件记录 `checkout_head`、
`src_digest_32`、`src_tree_dirty=false`、`tests_tree_dirty=false`、
`audit_assets_dirty=false`、runner/脚本 sha256。

### 1. 精确 2925cef（协调者登记的只读基线树；canonical）

`results-2925cef-business.json`，**exit 1**：

| 组 | 结果 |
| --- | --- |
| ENV-SENTINEL / MATRIX-CHECK / OBSERVER-CONTRACT / TOOL-CHECK | PASS（矩阵 117/117） |
| ADV-1A / ADV-1B / ADV-1C | PASS（v5 结构边界 + ID-only 支持路径） |
| ADV-2 | PASS（record 期真实业务拒绝，零采用） |
| ADV-3 | PASS（finalize 受控拒绝 + 合法 stage→confirm 支持路径） |
| **ADV-4** | **FINDING 高**：stage 后独立 `decide_proposal(adopt=True)` 仍 adopted（终态 adopted、context 存在、任务 0）；合法 stage→confirm 正常 |
| COV-1A / COV-1B / COV-2A / COV-2B | PASS（COV-1B/2A/2B 已接回 public ID-only API） |
| PUB-1 | PASS |

元数据：`checkout=/Users/nz/orca/workspaces/cater/cater-p3-audit-baseline-2925`，
`checkout_head=2925cef1f8e7e2038e47c1fe14e4b912a054dddd`，
`src_digest_32=1118760305476f9606ea8d554cc34a18`，`runner_sha256_16=
3aeae3eeff15ec2a`，business_cases_run=true。**ADV-4 的 FINDING 是
诚实的非零发现，未改写为 PASS。**

### 2. 初步 clean-HEAD 核对 776a9ff（非正式交付门禁）

协调者要求“若 P3 新 commit 已交付，另对精确新 HEAD 跑门禁”。运行期间
P3 HEAD 从 2925cef 前进到 `776a9ff`（父 `8af867b`，提交说明：
“P3 adoption authority: model proposals adopt only in confirm
transaction / treat v3 proposal-origin block as model evidence”）。
对 clean `776a9ff` 做初步核对（临时 clone，已删除；结果仅作支持证据）：

`results-776a9ff-business.json`，**exit 0**：

| 组 | 结果 |
| --- | --- |
| ENV-SENTINEL / MATRIX-CHECK / OBSERVER-CONTRACT / TOOL-CHECK | PASS（矩阵 117/117） |
| ADV-1A / ADV-1B / ADV-1C / ADV-2 / ADV-3 / ADV-4 | PASS |
| COV-1A / COV-1B / COV-2A / COV-2B | PASS |
| PUB-1 | PASS |

元数据：`checkout_head=776a9ff4298e0a3b9b789367a76bdfdd7f41d328`，
`src_digest_32=679a2c43897dc02e34481bb0c34cf67d`，`runner_sha256_16=
3aeae3eeff15ec2a`，business_cases_run=true。ADV-4 在 776a9ff 上
`race_decide_outcome=business_rejected`、`stage_first_decide_outcome=
business_rejected`、终态 pending、任务 0，旧 FINDING 已被该提交修复。

**三个结果都保留**：2925cef 的 FINDING/exit1 是原始事实；776a9ff 的
全 PASS/exit0 是新 commit 的新事实，不是把 2925cef 改成 PASS。

### 3. 初步 clean-HEAD 核对 ba8088b（非正式交付门禁）

运行期间 P3 HEAD 随后又前进到 `ba8088b`（父 `776a9ff`，提交说明：
“P3 adoption authority: bind capability to live confirm conn/plan”），
工作树此时已 clean。对 clean `ba8088b` 做初步核对（临时 clone，已删除）：

`results-ba8088b-business.json`，**exit 0**：

| 组 | 结果 |
| --- | --- |
| ENV-SENTINEL / MATRIX-CHECK / OBSERVER-CONTRACT / TOOL-CHECK | PASS（矩阵 117/117） |
| ADV-1A / ADV-1B / ADV-1C / ADV-2 / ADV-3 / ADV-4 | PASS |
| COV-1A / COV-1B / COV-2A / COV-2B | PASS |
| PUB-1 | PASS |

元数据：`checkout_head=ba8088b0f5117fcb330206092dc6ddc29433cb22`，
`src_digest_32=5836f0af8c41b13015552bea365b0740`，`runner_sha256_16=
3aeae3eeff15ec2a`，business_cases_run=true。`ba8088b` 是当前最新
clean HEAD；若 P3 再前进，应在新 clean checkout 重跑。

## 二、协调者历史回报保留（不重写）

协调者此前的 v4 实际门禁回报（写在任务书里，非本轮结果）：

- ADV-1A/1B 因旧 `bundle` 参数抛 TypeError 判 **ERROR**；
- `cov01` 脚本同样旧 API 调用崩溃 rc1，缺 COV-1B/2A/2B；
- ADV-4 **FINDING 高**（stage 后独立 decide 仍 adopted、任务 0）；
- ADV-1C/2/3、COV-1A、PUB-1 PASS。

这些原始事实按原样保留。v5 的差异来自**工具适配**，不是把旧事实改写：

- ADV-1A/1B 的旧 ERROR 是 v4 观察器仍调用已删除的 caller-bundle API；
  v5 观察器改为“公共签名结构边界 + ID-only 支持路径 + 持久 plan 的
  服务端 scope seed”，在 clean 2925cef/776a9ff 上得到有证据的 PASS。
- COV-1B/2A/2B 的 rc1/缺失是旧脚本调用旧 API；v5 改为 public ID-only
  submit，四个 COV case 均存在且 PASS，单 case 异常被隔离为 FAIL 而非
  吞掉后续 case。
- ADV-4 的 FINDING 在 clean 2925cef 上**仍复现**并保持 exit1；776a9ff
  的新提交修复后才 PASS。两个事实分别记录。

## 三、ADV-1A：旧注入面结构边界 + ID-only 支持路径

实际 P3 2925cef/776a9ff 的公共入口：

```python
ModelJobService.submit_document_understanding(
    *, batch_id, plan_id, candidate_key, actor, mode=None,
    idempotency_key=None)
```

不接受 caller `bundle` / `allowed_source_ids` / `allowed_region_ids` /
`plan_fingerprint` / `plan_version`。协调者已明确批准该 ID-only 应用
绑定接口、允许删除旧开发期原型签名；本轮不恢复客户端作用域注入入口。

观察器/判定器分两条独立证据：

1. **结构边界**（不是业务拒绝）：
   - `inspect.signature` 记录实际参数；禁参数存在或存在 `**kwargs`
     （可重新接纳旧输入）→ FAIL；
   - 用旧 kwargs 真实调用，记录 `builtins.TypeError`
     （`legacy_boundary_outcome=signature_rejected`）；该 TypeError
     只作为“签名已移除旧参数”的结构事实，**判定器不把它传给
     `legit_rejection`、不当业务阻断**；旧 kwargs 若被接受/创建 job、
     或抛非 TypeError（含 ModelJobError/AttributeError/RuntimeError）
     → FAIL/ERROR，绝不 PASS。
   - 保留原四假 PASS（C1/C2 残缺输入）与类型/未知异常 ERROR 矩阵；
     没有把 TypeError 加入全局业务异常白名单。

2. **支持路径安全可用**：
   - 真实双 sheet kit：Invoice（含哨兵 A）+ TicketB（含越票哨兵 B）
     通过 `import_eml_bytes` 进入真实 bundle；
   - 在**已持久化** `batch_plan_versions.preview_json` 的候选
     source_refs 上 seed 掉 TicketB 授权对（测试 fixture 的服务端权威
     plan seed；不修改 `authorized_ticket_scope`、不传 caller 白名单），
     得到 `server_scope_source_count=1`、`region_count=2`；
   - 走 ID-only `submit_document_understanding(batch_id, plan_id,
     candidate_key, actor)` → `pump`：
     `job.status=succeeded`、`suggestion_status=recorded`、proposal
     登记；packet sheets=Invoice/Packing list，哨兵 B 不在 packet、
     不在 provider；provider 调用 1 次；`proposals_added=1`、
     `tasks_added=0`、`mapping_rules` 不变（零越权写/采用）。
   - PASS 前提还包括 `bundle_sheet_count>=2`（真实 bundle 确实含票域外
     sheet）与 `supported_path_ok=true`；缺支持路径、实际 API 失效、
     支持入口 TypeError、哨兵泄漏、任务/额外提案写均不得 PASS。

## 四、ADV-1B：真实服务端空票域 deny-all

不再用“旧 bundle 参数 TypeError”或 caller 传空参数冒充空集合校验。
v5 观察器：

- 在已持久化 plan 的候选 source_refs 上 seed 空授权对
  （`persisted_plan_empty`，测试 fixture 服务端权威 seed；来源范围
  before/after 记录在 verdict 的 `scope_seed_detail`）；
- 重新走生产 `authorized_scope_for_candidate`，确认
  `server_scope_source_count=0`、`region_count=0`；
- 调 public ID-only `submit_document_understanding(...)`：必须得到
  真实 `ModelJobError`（checkout 的 `cater.app.model_jobs` 体系），
  **零** job、零 provider、零提案、零任务、注册表不变；
- `route_candidate(...)` 必须返回 `scope_pending`（受控 fail-closed），
  零 job；
- 独立私有 packet 层 `_submit_document_understanding_packet(...,
  allowed_region_ids=set())` 也必须给业务拒绝（纵深防线）；该层只作
  独立证据，不能替代 public 入口证据。

FAIL/ERROR 分支：public 接受/建 job、provider/提案/任务/规则写、route
非 `scope_pending`、private 接受显式空 region、非业务/未知异常类、
缺 seed/计数/字段、旧 TypeError 冒充空集合，均非 PASS。

## 五、COV 接回支持接口

- **COV-1A** 保留底层成对 `(sha,sheet)` 授权单元核对（假 bundle，
  无业务 mock）。
- **COV-1B/2A/2B** 全部改走当前 public ID-only
  `submit_document_understanding(batch_id, plan_id, candidate_key,
  actor)` → `pump`，bundle 与 scope 由真实服务端当前 plan/candidate
  推导。双 sheet 跨票的许可来自**持久化 plan 的测试 fixture 服务端
  seed**（`scope_seed_detail` 记录 before/after source_refs 与
  `authority_source`），不是 caller 改 candidate 副本或传入白名单。
- **COV-1B**：服务端 scope 收窄后，packet/provider 不含 TicketB 哨兵，
  正常登记 proposal，零任务/注册表写。
- **COV-2A**：provider 返回 TicketB 真实 evidence_refs；complete 期
  闭包拒绝，job suggestion_status=rejected，零提案。
- **COV-2B**：provider 返回 TicketB identity_link/exclusion region；
  端到端记录 complete/record 两层实际结果。在 2925cef/776a9ff/ba8088b 上实测：
  complete 闭包已能捕获 link/exclusion（`complete_line_misses`
  非空），record 期 TRUSTED_SCOPE 同时 fail；不再坚持旧 complete
  不对称假设。零提案。
- **故障隔离**：四个 COV case 顺序执行；单 case 异常被包成
  `pass_fail=FAIL` verdict 并继续后续 case，不再 rc1 吞掉 COV-1B/2A/2B；
  `run_audit` 仍对子进程非零/缺 case/重复 case 判 ERROR。

## 六、自检 v5

`selfcheck-public-api-results.json`（clean 代码树、exit 0）：

- **ENV-SENTINEL PASS**：父进程 CATER_* 毒值 + case 目录毒 `.env`
  （`CATER_IMAP_PASSWORD=LOCAL_POISON`）下，CLI `ai status` 离线 rc=0；
  子进程回显仅 `['CATER_ENV_FILE']`，无凭据泄露。
- **MATRIX-CHECK PASS（117/117）**：保留四例初审残缺输入 ERROR、类型/
  未知异常 ERROR、ADV-2 实际无-packet 形状、ADV-4 A/B/C 安全路径；
  新增 ADV-1A 签名含 `bundle`/`**kwargs`/旧参数被接受/旧参数非
  TypeError/支持入口 TypeError/哨兵泄漏/任务写/提案计数/seed 空等
  分支，ADV-1B 公共接受/TypeError/RuntimeError/scope 非空/route 错/
  private 接受/零副作用矛盾等分支。
- **OBSERVER-CONTRACT PASS**：4 个 ADV 观察器 verdict 必填字段齐备；
  COV/PUB 仍严格 `pass_fail: str`；case id 不重复。
- **TOOL-CHECK PASS**：exit1 无 verdict、超时、坏 JSON、重复 case、
  缺 case 标识一律 ERROR；缺/重/未知 case 清单核对生效；合法 verdict
  不误伤。
- 元数据：`checkout_head=c76c993`、src/tests clean、
  `audit_assets_dirty=false`、`runner_sha256_16=3aeae3eeff15ec2a`。

## 七、v3/v4 历史（保留，不重写）

- d2fe5e1 初审四例误 PASS（ADV-1A ModelJobError+污染、RuntimeError 当
  拒绝、ADV-3 TypeError 当防线、ADV-2 缺字段+异常）在 v3/v4 已恒为
  ERROR/FAIL；v5 继续保留这些回归输入。
- review2 的 102 项矩阵、真实 no-packet ADV-2 证据、ADV-4 决定先/锁
  三路记录、synthetic fixed-copy（ADV-2/ADV-4 PASS）等证据在
  `a496ddd`/`bfa1a8a`/`4d0eb81` 历史中保留；本报告不将其改写。
- 9b8c576 的 `REPORT.md`/`evidence/` 未改。

## 八、环境与范围纪律

- 只改 `reviews/p3-independent/`；未改任何业务代码/测试/迁移/模板。
- 实际门禁使用 **只读临时 clone** 的精确 commit（`/tmp/p3-clean-
  2925cef`、`/tmp/p3-clean-776a9ff`），运行后删除；未碰 dirty P3
  工作树，未复制业务代码到审核树。
- 测试均隔离 cwd、清理全部 CATER_*、CATER_ENV_FILE 指向不存在合成
  文件；FakeModelProvider/Simulator、合成 kit/双 sheet 工作簿；
  无真实模型/邮箱/网络。
- 持久 plan seed 只写临时 service 的 SQLite 测试库，不触碰主 runtime/
  商业数据；`authorized_ticket_scope`/validator 未 mock。

## 九、已知限制

1. **2925cef vs 776a9ff / ba8088b**：2925cef 的 ADV-4 FINDING 是真实
   非零结果；776a9ff、ba8088b 是运行期间新交付的 P3 adoption-authority
   commits，初步核对全 PASS。本轮没有把 2925cef 的结果覆盖成 PASS，
   也没有把后续 PASS 回溯到 2925cef。正式修复后门禁待协调者确认交付
   HEAD 后，在 clean checkout 上另跑。
2. **clean checkout 来源**：2925cef 来自协调者通过 Orca 登记的只读
   基线树；776a9ff/ba8088b 来自任务期间的只读临时 clone（已删除），
   不是正式交付门禁。三个结果均记录精确 commit/src digest，未跑
   dirty 工作树。
3. **持久 plan seed 是测试 fixture 服务端权威 seed**：它在临时 service
   的 `batch_plan_versions.preview_json` 上收窄/清空候选授权对，用来
   模拟真实服务端 plan；production 授权算法未改。verdict 的
   `scope_seed_detail` 记录了 before/after 与 authority source，报告
   不把它说成生产 plan 的实际配置。
4. **ADV-4 的 B 路径**：矩阵与 776a9ff 的 stage-first/decision-first
   业务拒绝已覆盖；未模拟真实双连接/多线程锁竞争，只做受控交错。
5. **未跑 core 缺商业 fixture 的全套**；未跑真实模型/邮箱/业务网络。
   COV-2B 的 complete/record 双层按 2925cef/776a9ff 实际结果更新，
   不宣称所有历史 base 都相同。
6. **API 删除/改名**：按协调者批准只针对该 ID-only 接口；其他 API
   删除/改名仍按 ERROR 保守处理，未全局放宽。

## 十、复测命令

```sh
# 1) 工具自检（快速；不跑业务）
python reviews/p3-independent/run_audit.py \
  --output reviews/p3-independent/selfcheck-public-api-results.json

# 2) 精确 clean commit 完整门禁（不要在 dirty 工作树跑）
#    2925cef 基线使用协调者登记的只读树：
python reviews/p3-independent/run_audit.py \
  --checkout /Users/nz/orca/workspaces/cater/cater-p3-audit-baseline-2925 \
  --include-business \
  --output reviews/p3-independent/results-2925cef-business.json

#    修复后正式交付：使用协调者提供的 clean checkout/HEAD；
python reviews/p3-independent/run_audit.py \
  --checkout <coordinator-provided-clean-checkout> \
  --include-business \
  --output reviews/p3-independent/results-<commit>-business.json

# 3) 发现采集（显式 opt-in；不可作为回归门禁）
python reviews/p3-independent/run_audit.py \
  --checkout <clean-checkout> \
  --include-business --collect-findings \
  --output reviews/p3-independent/results-<commit>-collect.json
```

## 十一、结论

- v5 工具自检 117/117、观察器契约、工具错误注入、环境哨兵全部 PASS；
  四例初审误 PASS 与类型/未知异常矩阵保留为 ERROR/FAIL。
- 实际 clean **2925cef**（协调者登记只读基线树）：ADV-1A/1B/1C/2/3、
  COV-1A/1B/2A/2B、PUB-1 PASS，ADV-4 **FINDING 高**，门禁 **exit 1**；
  结果 `results-2925cef-business.json`，未改写为 PASS。
- 初步 clean-**776a9ff**（P3 adoption-authority 修复提交）：全部 11 条
  business case + 4 组自检 PASS，门禁 **exit 0**；结果
  `results-776a9ff-business.json`（非正式交付门禁）。
- 初步 clean-**ba8088b**（父 776a9ff，adoption capability 绑定）：全部
  11 条 business case + 4 组自检 PASS，门禁 **exit 0**；结果
  `results-ba8088b-business.json`（非正式交付门禁）。
- P3 业务是否通过取决于精确 commit：2925cef 未通过（ADV-4），
  776a9ff/ba8088b 在初步核对下通过；正式修复后门禁待协调者确认交付
  HEAD；合并/验收归协调者，本审核不 push、不合并。

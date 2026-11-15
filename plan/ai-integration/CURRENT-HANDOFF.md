# 当前精简交接：P4阶段边界（2026-11-14）

完整计划README.md、质量契约contracts.md、阶段任务tasks/、历史dispatches.md/progress.md/review均版本化保留。本文件仅保留当前恢复所需状态；新协调先读next-session-p4.md。

## 用户授权与协调权

所有未完成及后续实施/返工/独审均DeepSeek Harness，Codex负责计划、派发、监控、审核和集成。独立worktree，完成改动commit，默认不push。重大业务/外部选择直接中断询问；日常已授权提交不重复问用户。用户要求下一阶段换新协调session。

主树 /Users/nz/Downloads/cater；Run run_44a2168ffbe2（legacy=0）。当前唯一协调者已验证为 term_30efa0f6-972d-4eba-8889-65582a77dabb，consumer_generation=2（原1），backend updated_at=2026-11-14T15:41:43Z。用户重派后，新session自己的普通run-use已成功，旧协调独立run-show --full核对且新session握手后idle。持久证明p4-coordinator-handoff.json。第一次错误legacy flag失败历史在dispatches.md保留。当前接管已完成，无需重复run-use；旧协调term_1ae216ab-fb52-4262-9db4-480522306950仅保存本次证据并发最后继续指令，之后停止工具/派发。新协调直接按next-session-p4.md执行P4。禁止reset/新Run/双协调。

## 已验收与当前代码

P2修复source6704871→main2e51699已验收。P3离线业务sourceba8088b（15checkpoint）→main7f9b22a；独审v5 sourcecb8db66（14checkpoint）→main1e8473a已验收集成。完整映射和结果在p3-integration.json与p3-review.md。真实provider未接通，无真实邮件/模型外发，无push。

集成主树42a09e6：完整tests **1301 passed/3 skipped（仅缺pwsh）/exit0，101.44s**；P3实际业务 **11/11+117矩阵/环境/契约/工具PASS、exit0**；P2集成后公开CLI兼容 **8/8 PASS、exit0**。随后1e8473a仅改历史报告/旧基线结果元数据，无业务/tests/runner代码改变；后续接管计划文档也不影响该验证。证据均ignored runtime/ai-orchestration/：p3-42a09e6-main-full-tests.log、p3-42a09e6-main-audit-v5-results.json、p2-post-p3-42a09e6-main-results.json。无代码变化不要重跑全套。

旧漏洞原报告/2925cef FINDING保留。最新模式代次/语义版本/最终时刻、原子发布、完整性与确认事务内部采用能力均已验收；不能回退到公开decide/finalize模型采用或客户端bundle/allowlists注入。P2冒号商品吞行、原始/最终价和真正旧v2档重放都保留。

## P4最新审核状态（2026-11-15）

P4业务仍未验收/集成。历史86738bb独审513b1db失败、8705e35独审924a61d/d2bac21失败、948f86f独审v4失败全部保留。最新msg_7e7b08d703c9正式交付audite72da39：严格9probes/74checks，6PASS/3FAIL/69true/exit1。三阻断：session+dataclass/factory仍可伪造运行+same-token早返、quarantine中途move/restore失败删除原件、WRONG_UNIT仍complete。协调者定向复跑3组，五个false完全复现且binding稳定，ignored runtime/ai-orchestration/p4-948f86f-coordinator-v4/。旧测试数/preflight断言已独立调和，不是本轮失败原因。

ONLY历史审计/tool资产已归档main至fcef374（sourcee72da39）；最小v3 coverage修正复核+26/26子进程自检PASS，精确映射p4-audit-integration.json。src/tests/docs业务仍acceptedP3，P4代码全部在cater-ai-p4原树，没有push。全部source提交/工作树保存。

当前第三轮DeepSeek返工 task_1169dd531cda / ctx_f6f90c4afdc2，SAME term_c91a9357-c842-4d3d-bead-ddb4f4cbff1d、/Users/nz/orca/workspaces/cater/cater-ai-p4、base948f86f27aeef9656db12ec128283d811ca0e7fa。任务书tasks/p4-review3.md；fresh协议/任务/committed v4报告在ignored p4-review3-current-task.md，短提示accepted。IMPORTANT：authority设计checkpoint已收到msg_8eb741729019并reply msg_cb8414ce4a74通过方向：真实run_task内可信core执行后的nonescaping局部registrar闭包，不采用另一registry session/capability map/普通richfactsfactory。保留默认非register的process_job注入兼容，但register_trace+callback须输出/catalog前拒绝且零调用；具体约束tasks/p4-review3.md末尾。可继续同任务实施，仍非代码验收。unit/quarantine独立checkpoint0e36d25尚待独审。Quarantine持续恢复失败可保留完整原字节+恢复manifest/明确路径并如实失败，不能丢清单删隔离区；未来独审应区分暂可恢复与被强制永远失败的保留路径。单位需可验证typed权威，错误/不可证不能complete。全部旧E2E/安全/输出/hold/outbox/mail约束不变。

独审term_26b90619-222f-44e7-b359-b1d6ec55c423/tree cater-ai-p4-audit（HEAD e72da39）已正式完成/保留idle，新候选再独立派gate。P5 task_f97cb6249b87仍blocked；GateA/B/C/P3accepted1301/3及11+117/P2 8保持。routineowned提交权限核对后allow once，不改全局许可。无新Run/协调者/terminal/reset；派发后等Orca唤醒，不poll/watch/sleep。

## 已完成worker与保留资源

P3 task_33f485cceb49 / ctx_d61ec1f998df与审计task_e8f4d2223d80 / ctx_48d04318ebd8均worker_done。精确DSH终端term_5a59618d-6bf0-4454-9522-164a742ceac0、term_453b96f2-3c88-4e45-a613-34c4179b1558均在idle证明后关闭、ptyKilled=true；回执在p3-integration.json。P2终端也已关闭，源worktrees/commits保留，P2 uv.lock未跟踪不自动提交/删除。没有待续接的旧开发进程。

Orca登记的只作读取审核基线 /Users/nz/orca/workspaces/cater/cater-p3-audit-baseline-2925（identity wt2:local:39f13815-f244-440c-8a8e-0378b93e8b70，HEAD2925cef）保留用于重现历史。不要编辑/切分支/自己raw git worktree rm；需要生命周期操作用Orca。主树与实施/audit树当前tracked干净。

## 新session下一步

1. 当前Run接管已核实并记录，见p4-coordinator-handoff.json。新协调收到最终继续指令后直接派P4，不再等交接确认；旧session不再并行派发。
2. P4已由当前唯一协调者派发：task_dd57d3f2ffa8 / ctx_89c637efef79，DeepSeek终端term_c91a9357-c842-4d3d-bead-ddb4f4cbff1d；新Orca child树/Users/nz/orca/workspaces/cater/cater-ai-p4，branch Nicco915/cater-ai-p4，reviewed base d215e54。旧Claude标题/inline spec由2026-11-14全部DSH授权及当前完整任务文件覆盖；canonical任务书tasks/p4-deepseek.md。manual dispatch未inject，protocol+最新任务书/约束保存在worker ignored runtime/ai-orchestration/p4-current-task.md，短读文件提示accepted。详细回执p4-dispatch.json；仅已派发，未声称交付/验收。P5 task_f97cb6249b87仍pending依赖P4/E；不得提前启动。
3. 完整做P4.1—4.5：人工审核/例外确认与真实字段追溯、隔离和权限、模型不可用与异步状态、保留/备份说明。浏览器合成实测需Orca browser技能。stage是准备不是采用，UI用合法stage→confirm事务；规则启用另审。输出模板不加审计列，不新增Feishu机器人/自动收件回邮权限。

## 永久边界与执行约定

模型仅建议；server source-region作用域/全闭包/全物理行/有限数值和业务核对后人审→可信不可变快照→重读源执行/重试→固定模板回读。O最终单价/P独立数量×单价、费用一次、ledger H单价/I空；只精确批准残留不全局忽略；重复料号不合并。旧schema2真bytes重放，新schema3单一origin；process_job不调用模型。

Gate A供应商/endpoint/可外发数据/预算仍待用户，禁止真实模型/IMAP/SMTP/Feishu外联；Gate B真实业务、Gate C真实目标上传及真实四票验收仍保留。凭据只主树ignored .env/0600，不用钥匙串，不进Git/日志/任务书。worker不读商业input/output/main runtime/.env；仅明确合成legacy-v2-synthetic-xvxfj7fb例外，优先已提交copy且bytes不能重生成。禁止改docs/testing-and-production.md。

DSH入口dsh --profile dsh-tui，已登录；Orca登记worktree+terminal，manual dispatch不inject，完整当前preamble写ignored runtime、短提示读文件。hooks缺失，显式dispatch邮箱和精确Task/Dispatch/--from完成回报。已完成邮箱dispatch_inactive时新建明确review follow-up保留依赖/历史，不能复用旧IDs。派发后结束turn等Orca唤醒，不poll/watch/sleep。提交菜单按owned范围单次放行，不改全局权限。

测试清所有CATER_*、隔离cwd，常规定向设不存在CATER_ENV_FILE；dotenv专测仅其临时cwd可unset。商业fixture仅主树本地使用不复制给worker。可用已装Python /Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python。当前只有持久精简交接；新session由旧协调完成此文件commit后实际launch，不声称调用不存在的聊天压缩API。

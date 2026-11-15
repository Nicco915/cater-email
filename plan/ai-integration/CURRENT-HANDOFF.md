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

代码已审核集成，最终P4验收待浏览器视觉证据补齐。独审finalv5 source529a902（msg_3fa3f8c74f90）对exactaca92a7严格9/9probes、84/84fixedchecks、exit0。协调者完整复跑同manifest也9/9+84/84、exit0，binding/raw校验干净；证据ignored runtime/ai-orchestration/p4-aca92a7-coordinator-v5/summary.json。三轮失败原报告/复现全保留，accepted v3工具26/26历史不变。

全部15业务source86738bb..aca92a7按序cherry-pick至main5fa6a3c..6ea6df3；独审529a902→main82710e7。主树src/tests/docs与冻结aca92a7逐字节一致，禁止改动文档未变。完整映射p4-integration.json、p4-audit-integration.json。原实施树/terminal保留idle候选冻结，所有commits/worktrees保留，无push。

主树本地样本回归：1331passed/3pwshskips（排除config）+14configpassed独立进程，共1345passed/3skipped，全exit0；P3实际main11business+117matrix/环境/契约/工具全部PASS；P2兼容8/8PASS。证据ignored runtime/ai-orchestration/p4-82710e7-main-regression/。测试开始82710e7，期间697451c仅加browserfollowup任务书，无代码/tests/docs/runner变化；P3/P2实际元数据697451c、src/tests/assetsclean。原P3accepted1301/3证据保留。商业fixture仅主树测试，没有复制给worker；不是Excel/实单/上传验收。

协调视觉检查发现部分v5“full-page”png实际重复顶部视口，不能证明below-fold追溯布局；旧图/报告不篡改，文本与完整strict gate仍有效。fresh DeepSeek独审证据follow-up task_c959b5854fef / ctx_4b55054c5291，SAME audit term_26b90619-222f-44e7-b359-b1d6ec55c423和树HEAD529a902，目标只读aca92a7。任务书tasks/p4-browser-evidence-followup.md；只新增reviews/p4-independent/v5-browser-followup/**，实际滚动viewport图证明完整链、两视图/单位/preview及安全失败状态，不重复全套/门禁。完整当前preamble/spec在worker ignored p4-browser-followup-current-task.md，短提示accepted，screen e5788b4f-0541-4fd5-867f-3ae990d8a8c6证明已开始读取/准备fixture。等Orca唤醒，不poll。

P5 task_f97cb6249b87仍blocked，不启动新阶段或协调者。GateA/B/C不变。routineowned权限核对后allow once，不改全局许可。下一步收到mail先check并处理精确提交权限，最终审阅新视觉证据后再做P4最终验收/归档。

## 已完成worker与保留资源

P3 task_33f485cceb49 / ctx_d61ec1f998df与审计task_e8f4d2223d80 / ctx_48d04318ebd8均worker_done。精确DSH终端term_5a59618d-6bf0-4454-9522-164a742ceac0、term_453b96f2-3c88-4e45-a613-34c4179b1558均在idle证明后关闭、ptyKilled=true；回执在p3-integration.json。P2终端也已关闭，源worktrees/commits保留，P2 uv.lock未跟踪不自动提交/删除。没有待续接的旧开发进程。

Orca登记的只作读取审核基线 /Users/nz/orca/workspaces/cater/cater-p3-audit-baseline-2925（identity wt2:local:39f13815-f244-440c-8a8e-0378b93e8b70，HEAD2925cef）保留用于重现历史。不要编辑/切分支/自己raw git worktree rm；需要生命周期操作用Orca。主树与实施/audit树当前tracked干净。

## 当前下一步

1. 不重复run-use，不新Run/协调者。只读本handoff和p4-integration.json恢复；当前原DeepSeek audit在补视觉证据，等待Orca mail，按精确菜单核对owneddiff后allow once。
2. 收到fresh task_c959b5854fef完成后审核新真实滚动截图和报告；不得把重复顶部的旧拼接图当完整视觉证明。仅集成其owned证据，生产候选无需变化则不重复全套测试。若发现实际产品问题交回原DeepSeek实施并另独审。
3. 全部P4要求满足后更新review/progress/integration/handoff并commit，保留GateA/B/C/P5阶段边界。用户要求下一阶段新session，但本协调者禁止自行launch另协调者；准备可接续资料即可。

## 永久边界与执行约定

模型仅建议；server source-region作用域/全闭包/全物理行/有限数值和业务核对后人审→可信不可变快照→重读源执行/重试→固定模板回读。O最终单价/P独立数量×单价、费用一次、ledger H单价/I空；只精确批准残留不全局忽略；重复料号不合并。旧schema2真bytes重放，新schema3单一origin；process_job不调用模型。

Gate A供应商/endpoint/可外发数据/预算仍待用户，禁止真实模型/IMAP/SMTP/Feishu外联；Gate B真实业务、Gate C真实目标上传及真实四票验收仍保留。凭据只主树ignored .env/0600，不用钥匙串，不进Git/日志/任务书。worker不读商业input/output/main runtime/.env；仅明确合成legacy-v2-synthetic-xvxfj7fb例外，优先已提交copy且bytes不能重生成。禁止改docs/testing-and-production.md。

DSH入口dsh --profile dsh-tui，已登录；Orca登记worktree+terminal，manual dispatch不inject，完整当前preamble写ignored runtime、短提示读文件。hooks缺失，显式dispatch邮箱和精确Task/Dispatch/--from完成回报。已完成邮箱dispatch_inactive时新建明确review follow-up保留依赖/历史，不能复用旧IDs。派发后结束turn等Orca唤醒，不poll/watch/sleep。提交菜单按owned范围单次放行，不改全局权限。

测试清所有CATER_*、隔离cwd，常规定向设不存在CATER_ENV_FILE；dotenv专测仅其临时cwd可unset。商业fixture仅主树本地使用不复制给worker。可用已装Python /Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python。当前只有持久精简交接；新session由旧协调完成此文件commit后实际launch，不声称调用不存在的聊天压缩API。

# P3 初审返工1：模式、作业权威、时间与原子发布

继续 `/Users/nz/orca/workspaces/cater/cater-ai-p3`、branch `Nicco915/cater-ai-p3`，保留a7371cb/82a17a4/623d85e/acb42b2/9b8c576。当前交付未通过，尚未合入main；P4不得启动。全部Claude、合成/fake离线、checkpoint commit、不push；不修改独立审核资产或P2 TOTAL判据。已批准架构/安全契约继续有效，不需要新增用户商业授权。

## 1. 模式不能由提交参数绕过（已复现）

`_submit`在mode非None时不调用_require_mode_on，服务默认off时公开`route_candidate(..., mode='assisted')`仍返回suggested、job pending。始终复核当前全局模式；请求mode不能提升权限或把shadow请求伪装assisted。明确允许的模式组合，提交/执行/登记/stage/confirm一致约束，旧已确认重放仍纯程序不依赖当前模式。补off显式mode、shadow→assisted参数提升、切off后旧队列、切换时并发等反例。

## 2. 作业结果权威与提案发布不能信任调用者validated（已复现完整输出链）

协调者用公开AppService链：assisted→导入kit→route产生**pending**作业，无provider调用；按job.input构造合法提案，直接`record_suggestion(job_id, validated={kind:'proposal',proposal:...})`即可登记pending提案。stage_proposal仅排除job.status=cancelled，confirm同样只排除cancelled；于是pending作业提案可stage/confirm，process_job ready，proposal adopted，provider_calls=0，job仍pending。

必须删除/封闭调用者提供“已验证结果”的权威入口。只能从服务端完整保存且不可变的受保护结果读取，验证原始响应schema/引用闭包/票域/当前源/模式/所有版本；record_suggestion必须绑定document_understanding、明确succeeded且结果验证状态可用、作业token/owner和响应摘要或等效server authority。stage和confirm核对job为正确成功状态、suggestion_status=recorded、job.proposal_id/提案ID、batch/plan/candidate/mode/origin摘要及完整lineage；pending/running/failed/cancelled/rejected/不相干job均拒绝，不仅cancelled。

完成状态与提案发布现在分两个事务，中间崩溃会succeeded+suggestion none且没有恢复路径；record_suggestion更新又不核status/rowcount，多进程可重复发布/错审计。设计原子提交或可恢复的明确中间状态+幂等发布：先完成有界纯验证，再事务内复核job/mode/lease/deadline/当前plan，发布结果/提案/关联/事件一致。重启可完成合法未发布结果，但不能重新调用模型或复活终态。公开链补伪validated、失败/未完成job、响应/提案关联分歧、并发发布、崩溃点/恢复、取消竞态的零采用/零越权提案反例；保留真正fake→人工stage→确认→输出正例与registry不变。

## 3. 使用完成时的真实时间与事务内时效检查（已复现）

`pump`入口固定now并把它传给provider返回后的complete/fail_attempt。协调者用可控时钟在fake handler中将utc_now推进601秒，已超过300秒deadline与60秒lease，pump仍把结果记为succeeded/recorded。

provider返回后重新读取时钟；租约/deadline判定及最终SQL条件在事务提交时再次核对，边界采用一致的过期规则（等于截止也不能接受），不能只验证调用开始时间。测试注入clock应统一且不冻结整个长调用的“当前时间”。传输失败/恢复/超时/排队同样使用实际时间，过期响应零可用提案并审计；off或取消发生在调用期间不得进入可采用发布。provider调用始终在DB事务/全局锁外，长请求如何续租/超时有明确有界协议，不能靠延长所有lease掩盖。

acquire的max_running计数与候选选择目前都在事务外，两个进程可在count=0后各取不同作业超过并发上限。计数/claim在同一并发安全事务里复核；recover/expire结果记录及事件以实际rowcount为准，避免另一进程已完成后仍写“已过期”伪审计。补真实双连接/同步屏障并发测试、有效他进程lease不被startup夺走与deadline边界例。

## 4. 来源/旧方案异常不能留下半完成状态（已复现）

协调者提交合法job后修改其隔离合成资产字节，再pump：provider仍被调用一次，record_suggestion在_resolve_ticket_context抛ModelJobError后except引用尚未执行局部import的MappingRejectedError，实际抛UnboundLocalError，job留在succeeded/none。

修复异常作用域，所有坏源/旧plan/损坏或未知版本都进入受控拒绝审计与一致终态，不出现悬空成功记录。调用provider前复核当前job/batch/plan/fingerprint/source/授权scope，撤销或漂移任务不再发送旧packet；完成/发布前再复核，不能只事后拦提案。批次绑定submit必须服务端推导源与票域，不能因调用者传bundle/allowed_ids/None而对别票数据先调用provider后再拒绝；独立探索API若保留须与应用绑定入口隔离，不能混用其权威。

## 5. 已知规则优先不可通过写“已知限制”取消

当前route_candidate传profile=None，导致所有applies_to.profile固定的已启用规则不匹配；P2正常规则实例基本都有该约束。这违反“已知规则不依赖模型”。从规则受控profile/pin与实际可信源确定可适用性/唯一实例化，不把候选没有profile当未知格式；不猜profile、不随意去掉规则约束。唯一已验证规则应在off/故障时也返回rule_matched、零模型作业/调用，多匹配保持显式歧义。用真实P2 profile-bound规则补正反例，不用不带profile的特制规则迁就实现；更新文档删除该规避说明。

## 6. 有界响应与完整幂等/留痕

代码复核：complete先redact_tree递归+json.dumps再check_output_bounds，无界/深层响应可在防线前耗尽资源或抛异常；超字节结果_reject_suggestion仍把整包写入DB。请在递归转换、脱敏、repr/dumps之前做有预算的结构/字节/深度检查，超限只留有界摘要/原因，拒绝后服务/队列可继续处理。ProviderResponse metadata（model_id/revision/tokens/latency）、错误文本及所有作业/事件/CLI/logger输出同样受类型、范围、长度与脱敏约束，不能只过滤payload。

幂等上下文应覆盖所有影响请求的schema/minimizer/adapter/profile语义目录/提供者配置revision等版本，至少落实已批准P3契约的完整版本绑定；代码/配置漂移不能静默返回语义不同的旧job。显式同key不同context Conflict零新作业。默认fake提示/constraints也要明确可选已实现profile/schema约束，不能把模型自造声明当系统配置。

先回报原子完成/发布、时钟与应用入口的必要契约修订，再分checkpoint实施；普通修复自主。所有新增失败需解决，不把商业fixture缺失基线当新增失败。最终报告逐项真实公共链与对抗证据、旧v2实档兼容结果；P2修复由协调者衔接，不私下merge。

## 独立审核 eb02f9f 补充（与本轮返工合并处理）

固定9b8c576的独立审核报告/纯合成脚本在 `/Users/nz/orca/workspaces/cater/cater-ai-p3-audit/reviews/p3-independent/REPORT.md`，可读该目录，不涉及商业/凭据。报告11条verdict含合法CLI正例与范围防线对照，以下4组发现须纳入修复/验收，不再另建重复业务实现：

- **ADV-1A/1B**：批次绑定submit接受另一个bundle/allowed_ids=None，别票哨兵实际进入fake provider后才被record拒绝；显式空region集也能创建并调用provider。与§4同源，要求提交即由服务端核batch/plan/candidate/真实hash与成对scope，拒绝不匹配/空授权，零provider调用。探索入口不得带入应用权威上下文。
- **ADV-2**：>200字符单元格被裁剪，packet complete=false、job.input_complete=0，却可record/stage/confirm/process_job ready，incomplete事实未进入采用链。首版采用侧按fail-closed处理：真实截断、超限、必要证据被脱敏破坏或闭包不全的document-understanding结果不可产生可采用stage/confirm；记录原因和重分析提示。模型旁路解释可展示“不完整”问题但不能作为业务采用。授权外区域因隐私被明确排除，与授权内证据丢失是不同事实；可由程序证明本票完整的授权裁剪须有明确scope completeness/内容完整性定义、版本和审计，不能仅把complete强置true或凭模型自证。空scope始终拒绝全部。
- **ADV-3**：`mapping_confirm.finalize_proposal(adopted=True)`是无调用者的遗留公开旁路；off模式、未stage的模型提案仍被改adopted，破坏唯一原子确认链。采用只能由confirm事务执行，封闭该公开adopt旁路（明确拒绝/要求batch-confirm）；拒绝动作可按权限/理由审计保留。不要让低层决定接口重新暴露成另一条应用采用入口。
- **ADV-4**：stage首写SQL缺status=pending，构建期间被决定后仍会向adopted行写stage/context/event。事务内条件加入pending、当前plan/job/mode等权威复核，rowcount=0须重读状态并明确拒绝，不把非pending误当幂等成功。测试真实双连接或受控交错（不mock业务validator）的stage/决定竞态。

独立审核还指出confirm未在建票前复核profile/validator/adapter pin，拖到core重放才拒绝，需按已批准契约在确认事务内拒绝过期stage、零建票。direct evidence/question范围已有complete期防线；link/exclusion虽然record期会阻断，也应统一完整闭包校验与有界处理。metadata/CLI raw结果脱敏已在§6，不因审核未重复头条而遗漏。

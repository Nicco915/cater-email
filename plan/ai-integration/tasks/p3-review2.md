# P3 二审返工：模式撤销、完整时间线和请求版本权威

继续原cater-ai-p3 worktree/branch，保留至1763ad0的全部checkpoint，不合并其他树、不push。原四项复现已被新代码拦截：off显式mode零作业、pending伪validated零提案、返回+601秒零提案、坏源preflight零provider调用且受控failed/rejected；这些修复保留。但下列新复现/未完整落实的既有边界仍使P3未通过，P4继续等待。全部数据合成、fake离线，无真实Gate A流量。

## 已独立复现的3项缺口

1. **调用期间关闭模型仍发布可采用结果**：Fake handler内部把ai.mode设置off后返回合法提案，pump结束为mode=off、job=succeeded/recorded、proposals=1；再次显式切assisted后，该旧提案stage成功。完成/发布未检查当前模式或执行时的授权代次。模式off/shadow事件期间的assisted在途结果不得变成可采用提案；可保留安全审计结果，但明确失效/降为不可采用，不能改旧job.mode来升级。provider调用开始与完成/发布应绑定相关模式/数据外发政策的版本，不能只在pump入口/最终stage检查。已确认任务仍离线重放，不受后续mode影响。
2. **循环仍沿用旧now，继续调用已过期下一作业**：同一candidate提交2个不同幂等key的作业，fake handler把注入时钟每次推进601秒；pump仍调用provider两次，两个job均running/none。第一返回时第二作业deadline已经过期，却因acquire/preflight用入口now仍被调用。每轮/认领事务获取锁后/provider调用前/回调后/提交事务获取锁后使用相应真实时刻，过期队列或租约不得发起新调用。complete/fail/reject当前虽SQL比较deadline，now仍在验证/等待事务锁之前固定，不能因此在晚取得锁时接受过期结果。补2作业长调用、锁等待后过期、等于边界及off切换期间零新调用测试。
3. **旧模型请求可被新语义重新stage**：正常job成功recorded后，将parts_invoice_v1.version在隔离进程内从2改3（模拟部署，finally恢复）；job.idempotency_context中的profile_catalog_digest与当前已不同，但stage_proposal接受并产生profile version=3的新块。只是“新提交幂等key不同”不够，既有结果也必须绑定当时schema/minimizer/validator/extractor/adapter/profile目录及相关provider/config身份。执行、发布、stage、confirm逐项比较当前允许语义和job原始受保护请求版本；不兼容就明确失效/重新分析，不能给旧结果套当前pin静默重签。旧v2已确认实档兼容与新v3模型请求版本检查分别处理。

## 代码复核仍需闭合的权威窗口

4. `publish_suggestion`仍在`ProposalStore.record_proposal`独立事务插入提案，随后另一个事务才以pending_record更新job指针；源/plan/mode/结果状态在昂贵重验后到发布之间也无最终原子复核。请把提案INSERT、job状态/结果摘要/来源上下文/当前plan+模式/语义版本终判、job指针和事件纳入同一DB原子提交（或有同等不可采用中间状态+真正回收机制）。只凭unique proposal ID避免重复不足以防半发布/孤儿提案；捕获IntegrityError时要核既有行确属同一作业/摘要/范围，不能任意DB完整性错误都当幂等成功。rowcount=0不得遗留新提案或错误事件。验证阶段不持长DB锁，事务内做最终权威复核。
5. `complete`对越界payload的摘要仍调用`_clamp_text(response.payload,4000)`，其中完整str/repr会在截取前展开无界对象；metadata先递归redact_tree再验证类型，同样可在有界防线前崩溃。只对明确允许的primitive metadata做类型/范围/长度预算，未知嵌套对象/NaN/Inf（_clamp_int的OverflowError）受控拒绝；不得对超限结构完整repr/dumps/递归脱敏。可留固定有界形状摘要/截断预览，摘要如仅预览要如实命名，不冒称完整响应哈希。回归未知metadata、过深/宽payload的服务存活与后续作业可处理，不用巨大内存压测。
6. 真正授权内必要证据被秘密脱敏替换时也要影响内容完整性，不能仅redactions计数而input_complete仍true。授权外隐私排除与授权内内容丢失的版本化区别保留；模型采用不因改flag而绕过。不要将所有无关metadata脱敏都强行阻断合法票，明确必要证据集合与规则，不能由模型自证。

先回报原子发布最终落点、模式/语义版本权威和时间线修订后实施，其他普通修复自主。新增测试用真实AppService/CLI、真实DB连接及可控时钟/同步，不能mock业务validator制造成功。保持既有正例、原/独立审核全部反例、真实旧v2归档重放；逐项报告commit与证据，非零新增失败表示未完成。P2 TOTAL与独立审核工具继续各自树，不私下合并。

# P3 首轮契约审核（msg_f83608f3ae18）

队列/provider/fake/迁移18及AppService生命周期接线方向通过。以下边界需修订后实施；已授权范围内的兼容扩展可继续，新的schema/API方案先回报，其他独立队列工作不必等待。当前P3仍是task_78d8dca79fb4 / ctx_f5a4149bddad，base30f669e，独立Claude树；真实provider仍待Gate A。

## 1. 服务端可信票域不可省略

“standalone严格模式、不给trusted_scope”不能用在应用生产路径。P1 的 trusted_scope=None 只是探索接口，提案自行声明的 source_ids 不构成票域授权。服务端从当前batch/plan/candidate与实际资产hash建立允许的source/region/边界，再传验证器；不得从模型输出反向生成可信范围。提交、完成落提案、人工stage、事务confirm、执行重放均校验同一票域和当前版本。

证据最小化不能先把整份含多票文件/正文交给模型再事后检查scope；先按系统授权范围生成packet，闭包/索引不足显式incomplete。未知区域若无法确定属于本票，应保留待确认，不得让模型自行扩大范围。若现有P1 scope结构不足以表达候选region约束，提出兼容的版本化扩展并测试跨票/同文件不同区域反例；不要把header-boundary授权误当region allowlist。

## 2. 本票采用必须有独立可用路径

不批准把“人工创建并启用通用规则”作为模型建议进入P2确认的唯一途径。这违反已批准的模型提案→本票采用→通用规则启用三步分离。P3完成离线服务/CLI衔接，P4再完成完整审核UI；不能把该核心接口仅记成未来TODO。

批准兼容方向：提供明确的 server-owned **per-ticket proposal staging**，只接收已保存提案ID及本票上下文、真实actor/reason；重新读取当前源、重跑验证和业务所需检查、冻结版本与来源，返回可供现有confirm使用的server stage ID。采用决定/快照/任务创建在事务内绑定；模型本身、shadow作业完成或普通proposal登记都不能触发采用。拒绝不合法/坏引用提案应保留审计，不制造可确认stage。

不能伪造rule key/version，也不能自动启用registry规则。现frozen block要求rule字段，允许设计新版mapping块的**互斥来源**：既有registry rule及其版本，或immutable模型/人工提案及其digest/job/trace引用；旧rule块仍能重放。模型响应、提案原文和审核决定不可覆盖，stage必要的服务端派生/新版本有明确lineage。来源、scope、版本、提案摘要、stage/审批及所有影响字段进入可信canonical摘要；执行重试只读冻结事实，不再次调用模型或依赖当前注册表状态。

请先回报具体API、block schema版本/来源union、旧快照兼容、迁移/原子采用和CLI流程，再实施这部分。不要求本阶段重做Web，但必须展示fake建议→服务端验证→显式人工本票stage/confirm→实际输出的公共链；同一建议不能因重复提交被二次采用，不能进入其他票/旧plan。

## 3. 幂等、租约和迟到结果

- 幂等上下文包含batch/plan版本及fingerprint、candidate、source/bundle+packet摘要、role/mode、provider/model配置身份、prompt/schema/extractor/validator/profile语义版本。缺省键用完整规范化上下文摘要；显式相同key但不同上下文必须Conflict/零新作业，不能悄悄返回另一请求结果。
- lease获取/renew/complete使用同一DB原子条件和token/owner，provider调用在事务/全局锁外。重启只回收已过期租约，不能重置另一个进程仍有效的running作业；旧token/取消/终态/过期deadline/旧plan+fingerprint/source变化响应均不得落可用提案或改新计划。允许单独追加拒绝审计，“零写”明确指零业务状态变更。
- queue服务的mode在提交与执行前都检查。切off后已排队/旧进程恢复的作业也不得调用provider；cancel和late completion如何保留审计须明确。off/shadow/assisted都不能自动采用、建票、启用规则、解hold或写outbox。
- transport/临时故障可有限退避重试；坏JSON/非法schema/越权输出/确定无效证据等非重试错误可立即终止或标记rejected，不应等到默认3次才failed。记录作业执行状态与提案验证状态的区别，终态不复活；显式重分析创建新版本/新作业。

## 4. 证据、结果与秘密

provider协议不携带路径、文件句柄、凭据/配置dump或可执行工具。严格限制packet/响应字节数、JSON深度/字段/列表数量和执行成本；禁止通过删除未知字段或补默认引用把坏提案变成通过。保留可见理由/引用与用量，不收集内部思考链。

秘密模式扫描只是补充，不能代替输入allowlist和能力隔离。例外信息、provider异常、坏响应、调试日志、DB/audit、配置序列化和CLI输出同样要脱敏；不让响应引用/错误堆栈带出host env/token/header。脱敏后破坏必要证据应标incomplete或拒绝，不谎称闭包完整。所有验证用合成哨兵秘密，无真实.env/keychain或商业材料。

规则多匹配是歧义；可以生成明确标记的解释/建议，但不可将模型意见当作已启用规则的胜出决定，不可重写匹配条件。已知唯一规则继续不调用模型。关闭模型和provider故障时旧规则路径保持可用。

## 验收补充

在公开CLI/AppService接线证明：off切换后排队作业零provider调用；幂等同key不同payload拒绝；多进程有效lease不被startup夺走；取消/超时/旧plan/source变动/late token零采用且留痕；跨票region不外发也不通过；模型结果不能自批；shadow无业务变化；显式本票采用成功而registry保持未启用/未新增通用规则；旧rule快照可重放。仍全部fake/离线，不扩大Gate A。

## 修订契约通过（msg_ee1188db9400）

批准 region_ids 兼容扩展、stage_proposal、本票 proposal origin 的 mapping block v3、migration18 与既有 batch-confirm --staged 接线方向，可实施。原 mapping block schema2（不是顶层 snapshot schema2）保留rule路径；新块不能同时具有rule/proposal两种来源。以下具体约束一起执行，无需等待另一次批准：

1. 票域按**每个资产sha与其对应sheet/region**的成对关系推导，不能把多资产的sheet名称汇总后做笛卡尔积。授权region_ids缺失保留旧探索/旧rule语义；明确传空集合必须拒绝全部访问，不能当成未限制。覆盖所有引用路径（region_refs、field op、identity link、exclusion、直接evidence_refs、问题引用/派生闭包），不只是touched_regions中的字段操作。未知归属/incomplete不自动扩大到整个文件。
2. proposal一经服务端登记不可改原payload/digest；stage ID一经发布，其frozen block/context也不可被restage覆盖。若继续用proposal_id作为stage ID，只允许首次原子写入后同一上下文幂等返回**完全相同块**；漂移要新ID/新revision并保留lineage，或明确拒绝要求重分析，不原地重签。并发首次stage/confirm/cancel/reject要有DB条件与rowcount防护。actor/reason取自显式人工动作，不借model recorded_by冒充确认人。
3. confirm事务逐项绑定proposal/job当前状态、pending决定、stage/context digest、当前batch/plan/fingerprint、真实source manifest/授权scope、profile/validator/adapter版本、可采纳验证与新origin。坏提案/未stage/其他票/旧plan/过期scope均零业务写；保留拒绝审计。旧已确认rule/proposal执行不得依赖当前registry或当前ai.mode。
4. 明确shadow升级边界：默认只有assisted来源和显式人工stage/confirm才可进入本票采用，shadow结果不能静默转成辅助审批。off/shadow切换后的新stage/confirm必须按模式策略拒绝模型采用，既有已确认任务仍可离线重放。若需要从shadow采用，必须另一个可审计的显式升级版本，不能改旧job.mode或旧提案。
5. v2兼容必须以P3之前生成的合成冻结块/源及摘要验证，不只在新代码中动态生成“旧块”再重放。新增region支持/检查或版本号不能无意改变旧rule块摘要/验证结果；如需新的validator语义，设计明确兼容分发，不偷偷跳过pin。保留现有P2安全反例。

独立E.4发现伪TOTAL末行可被staging吞掉但末端仍阻断；协调者将交原P2树修复。P3不自行另修此缺陷，继续自己的票域/提案/队列范围；待协调者给出已审核修复后统一衔接。它不要求修改商业规则或真实外联。

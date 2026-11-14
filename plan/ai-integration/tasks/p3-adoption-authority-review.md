# P3 2925cef 实际独审：模型提案只能在确认建票事务中采用

2026-11-14。DeepSeek继续原cater-ai-p3树2925cef，保留全部checkpoint，不合并P2/审计树、不push，改动commit；既有凭据/商业资料/真实外联/固定模板/docs/testing-and-production.md禁改约束不变。本任务是交付后独立复核续修，用新Task/Dispatch。

## 已验证及新发现

协调者独立重放tasks/p3-final-boundary-review.md两个原例，当前均已修好：构块后切off→MappingConfirmationError、零context/成功stage事件/任务；第二次调用授权检查推进601s→provider调用0/提案0。2925cef的这些修复保留。

协调者用已交付v4审计工具4d0eb81对**实际干净2925cef**跑全部11条业务门禁，exit1。原始结果在主树ignored runtime/ai-orchestration/p3-2925cef-audit-v4-results.json（worker无需读主树runtime）。ADV-2 record期闭包阻断、ADV-3 finalize受控拒绝且正常confirm、PUB-1全链均PASS。ADV-4真实观测如下：

* 决定先：在真实_build_proposal_block钩内直接调用proposal_store.decide_proposal(adopt=True)，决定adopted；stage最终事务拒绝，零stage/context/任务，但模型提案已被独立采用。
* stage先：正常stage成功且事件1/context存在，然后独立调用decide_proposal(adopt=True)，仍adopted、任务0。
* 对照：合法stage→confirm仍adopted、任务1。

runner判ADV-4 FINDING高：未走confirm的采用旁路。registry.py公开decide_proposal只检查已保存validation+pending，对模型提案没有确认事务授权边界。只是封finalize_proposal不够。没有发现本轮错误建票/交付，但“采用”事实/审计权限被绕过，违反现有单一确认权威契约，不能合入。

## 修复要求

模型来源提案的adopt必须只能由已经复核stage/job lineage/当前模式代次/原始版本/plan+fingerprint/源hash的确认建票事务完成，与建票/事件整体原子提交。公开独立decide(adopt=True)在stage前后、off/shadow/assisted、旧epoch或过期plan均真实业务拒绝、零状态/决定事件/任务变化；拒绝提案操作仍允许原权限流程。

不能仅以conn非None为授权，任意调用者给真实连接或自己开的事务也不能取得模型采用权；也不能接受caller bool、role字符串或伪造checks做审批。通过受控内部确认调用与受保护上下文/能力边界实现，先简报设计后自主实施，无需另等回复，若存在真实业务决策才提问。数据库/文件任意写权限不在应用威胁边界内，不必声称抵御宿主管理员。

尽量限定模型来源与其真实服务端lineage，不无意破坏P2已存在的非模型规则/注册库操作；来源缺失/声称model但绑定坏应fail-closed，不只凭一个可伪造字符串授予权限。必要迁移/版本影响明确记录，禁止静默升级shadow或既有旧job。合法confirm的采用与建票必须同事务，失败/并发/rowcount0整体回滚。保持固定输出与冻结重试路径。

补独立采用在stage前/后和带conn的反例、正常stage→confirm、confirm中失败回滚与必要旧规则正例。保持此前全部clock/mode/version/原子发布/脱敏和真正旧v2档正反例；跑必要定向测试，附真实退出码。不需要再次重跑缺51商业fixture的整套core。审计工具当前API适配错误由另一DSH树解决，不改业务接口迁就旧测试，也不得私合其补丁。

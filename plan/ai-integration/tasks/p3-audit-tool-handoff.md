# P3独立审核资产：转为可靠回归工具，保留历史发现

eb02f9f报告已读，四组发现已并入原P3业务返工。继续原独立审核树，只改reviews/p3-independent，不改src/tests业务/迁移/模板，不合并原P3修复。全部Claude、checkpoint commit、不push。固定9b8c576的原报告/证据保留为历史，不改写成修复后的PASS。

当前run_all.sh是发现采集器，管道忽略子进程失败、缺VERDICT也可能summary退出0，且未定义严格门禁；不能直接用它宣称修复回归通过。参考已审核主树reviews/p2-independent/run_audit.py（仅只读参考，不修改），一次完成以下工具契约，避免把工具故障当业务阻断：

- 每个用例和子进程必须有明确PASS/FINDING/FAIL/ERROR以及预期case清单；崩溃/超时/非零无有效报告/坏JSON/缺失或重复case均ERROR/非零，不能忽略shell管道首进程状态。默认回归模式仅所有预期case PASS才exit0；历史发现采集只能显式opt-in，标记不能作为门禁。
- 负例以安全结果为通过：输入拒绝必须零provider调用/零越权写，已采用旁路/竞态修复应明确被拒且无状态污染；旧漏洞复现成功应FINDING/FAIL，不能把“漏洞复现符合预期”当PASS。只接受有证据的业务拒绝，不以任何异常或未知状态当已阻断。保留合法公共链正例与registry/hold/outbox不变验证。
- 工具支持指定被审核checkout源码/测试builder路径（或以同工具在修复树副本运行），并记录实际被执行src/checkout HEAD、源/脚本摘要及未提交状态，不能只记审核资产树HEAD冒充修复代码。`--output`目录可配置，修复后结果不覆盖历史证据；无需网络包管理器自动联网，复用已安装Python依赖即可。
- 全部CATER_*清理、CATER_ENV_FILE明确合成缺失文件、隔离cwd和FakeModelProvider/Simulator不变。日志/结果只含合成材料，不回显宿主env/凭据。需要可运行的环境隔离哨兵。
- 补小规模工具自检：子进程exit1无verdict、超时、坏JSON、缺/重case、发生错误采用/数据到provider、合法拒绝+零写、合法正例分别正确判定；不mock业务validator证明业务ready。这些自检是门禁工具验证，历史11条业务发现不重跑，待原P3修复后协调者真实复测。

ADV-2首版处理按主树tasks/p3-review1.md补充：真实裁剪/必要证据脱敏/闭包不足不可产生可采用stage/confirm；授权外的隐私排除与授权内的证据丢失区别明确，不能强制complete。ADV-1/3/4等业务修复仍归原实现者，你不自修。完成报告所有相关commits（含eb02f9f）、工具检查与已知业务发现，不宣称P3已通过。

## d2fe5e1 初审：执行器方向通过，结局判定仍误报PASS

协调者直接调用判定器独立复现以下4个事实输入均返回PASS，不可合入：

1. judge_adv1a：submit_rejected_at_entry='ModelJobError: rejected'，provider_calls_total=0，proposals_added=1，zero_unauthorized_write=False；拒绝分支先PASS，越权写检查被绕过。
2. judge_adv1a：submit_rejected_at_entry='RuntimeError: crash'、calls0、proposals_added0、zero_write=True；运行故障被当业务阻断。
3. judge_adv3：bypass_error='TypeError: bad signature'、adopted_without_stage=False；API/调用错误被当旁路已封闭。
4. judge_adv2：仅stage_error='RuntimeError: crashed'，其他事实全部缺失；仍PASS，缺数据与任意异常同时被放行。

请一次修正所有judge和原case观察器，不只patch4个字符串：

- 明确原始观测schema/必填字段和类型，计数/布尔不能用缺失默认0/True代替证据。未知/缺字段/不一致观测ERROR。先判断泄漏/越权写/采用/交付等坏结果，再看阻断；拒绝但有状态污染FAIL。
- 原case `except Exception`目前只提供异常字符串，无法证明业务拒绝。记录目标checkout真实异常类型、预期业务错误类别/原因、实际API上下文及完整前后状态；只有合法业务ValidationError/ModelJobError等预期拒绝且零调用/零越权写才PASS。RuntimeError/TypeError/AttributeError/未执行/崩溃/坏报告均ERROR，不按字符串truthiness通过。若确为已批准的API显式废弃，应有明确受控拒绝，不让签名报错冒充业务防线。
- ADV-2支持提交/登记/stage/confirm各合法提前拒绝路径，验证必要状态/文件/调用次数，再判PASS；输入缺失与非业务异常不可PASS。授权外隐私排除的PASS也须有服务端scope/闭包和真实完成事实，不能只靠reason名字。
- ADV-4必须证明交错实际发生/被有效原子锁阻止且行决定先于stage写；不能仅anomaly=False或staged_context=False就PASS。未触发交错、意外API错误或观测缺失ERROR；已决定行被写stage/context/event或越权建票FAIL/FINDING，正常stage后再confirm的合法adopted+context不误报。可在被测修复后接口内做合成双连接/受控交错，只控制同步/状态，不mock业务验证结果。
- 加入上述4例、拒绝+状态污染、完整正常拒绝、缺关键观测、竞态未触发/故障等负向矩阵；观测schema错误不应靠让selfcheck预期PASS迁就。工具错误矩阵与环境隔离保留。

依旧只改reviews/p3-independent，不改业务；保留9b8历史证据。无需重跑慢业务全套，小规模判定/观察器检查与自检即可，完整修复业务重跑由协调者执行。交付全部commit并区分工具通过与业务未通过。

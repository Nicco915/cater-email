# P1协调者初审：待返工，未集成

05678a4交付evidence/mapping基础和72项新增合成测试。隔离树完整core基线缺商业fixtures，与既有失败相同，最终主机回归另验。

独立临时合成workbook复现：qty=None和NaN行通过并被适配；合法ValidationResult可复用于坏bundle_digest提案；所有映射只取9行可静默漏掉8行；工作簿/正文max_cell_text=4截断仍coverage.complete=True。代码审核还发现跨region按裸row拼接、schema/ID/coverage约束和执行资格不足。详见tasks/p1-review1.md。当前不cherry-pick、不派发P2。

二审41ef74a：报告109项新增/基础测试通过，首轮A-G多数已修。独立复测仍发现：模型将实际数据行作为header可裁掉首条明细；正常TOTAL被ROW_COVERAGE阻断；HTML<b>内目的国丢失但coverage仍complete；colspan逻辑列定位错误。继续返工，未集成、未启动P2；任务见tasks/p1-review2.md。

三审b8c6d45：独立复测正常TOTAL通过、HTML加粗文本完整、colspan列位正确，原简单假表头反例已阻断。但给被省略的SYN-A数据行增加D8=Filter/E8=CN/F8=Notes/G8=BOX后，模型仍可把该行冒充header，只输出下一行；文本比例启发式不足以证明语义表头。仅该关键覆盖边界继续返工，见tasks/p1-review3.md；未集成。

## 最终审核通过与主树回归

源cfdfca8已通过独立复测：文本丰富/简单假表头均阻断；坏digest提案即使复用旧ValidationResult仍拒绝；缺qty/NaN均阻断；正常TOTAL通过；正文截断不完整；HTML加粗目的国原值完整。表头边界由注册字段语义或可信调用方显式审核的区域边界约束，不再凭文本比例放行。trusted_scope仍是P1独立提案API可选项，P2生产接线必须从可信计划强制提供并绑定来源hash，不能从模型提案复制。

已集成05678a4/41ef74a/b8c6d45/cfdfca8到main，最终实现765f309。主树从/tmp清除全部CATER_*后运行完整tests：1010 passed,3 skipped(无pwsh)，88.59s。首次运行因协调者额外设置CATER_ENV_FILE干扰3个临时.env测试而失败；未改源码，修正测试启动环境后完整重跑通过。日志位于忽略runtime/ai-orchestration/p1-main-full-tests[-corrected].txt。以后测试从/tmp清除变量即可，不强制CATER_ENV_FILE覆盖临时测试文件。

P1仅证据与受控映射基础，registry/审批/快照/实际kit O/P仍属P2，模型尚未真实接入。P1 native worker已通过worker-release归档并关闭，工作树和提交保留。P2由新独立worktree继续，不复用旧树私自merge。

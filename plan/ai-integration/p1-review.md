# P1协调者初审：待返工，未集成

05678a4交付evidence/mapping基础和72项新增合成测试。隔离树完整core基线缺商业fixtures，与既有失败相同，最终主机回归另验。

独立临时合成workbook复现：qty=None和NaN行通过并被适配；合法ValidationResult可复用于坏bundle_digest提案；所有映射只取9行可静默漏掉8行；工作簿/正文max_cell_text=4截断仍coverage.complete=True。代码审核还发现跨region按裸row拼接、schema/ID/coverage约束和执行资格不足。详见tasks/p1-review1.md。当前不cherry-pick、不派发P2。

二审41ef74a：报告109项新增/基础测试通过，首轮A-G多数已修。独立复测仍发现：模型将实际数据行作为header可裁掉首条明细；正常TOTAL被ROW_COVERAGE阻断；HTML<b>内目的国丢失但coverage仍complete；colspan逻辑列定位错误。继续返工，未集成、未启动P2；任务见tasks/p1-review2.md。

三审b8c6d45：独立复测正常TOTAL通过、HTML加粗文本完整、colspan列位正确，原简单假表头反例已阻断。但给被省略的SYN-A数据行增加D8=Filter/E8=CN/F8=Notes/G8=BOX后，模型仍可把该行冒充header，只输出下一行；文本比例启发式不足以证明语义表头。仅该关键覆盖边界继续返工，见tasks/p1-review3.md；未集成。

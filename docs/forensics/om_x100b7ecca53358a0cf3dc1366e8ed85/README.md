# 飞书票 `om_x100b7ecca53358a0cf3dc1366e8ed85` 停滞取证（脱敏）

来源：`runtime/production-intake/archive/om_x100b7ecca53358a0cf3dc1366e8ed85/output/agent-state.stalled.json`（重置前特意改名留档的旧会话，共 37 条 messages）。已剔除收件人地址、联系方式及明细价格等无关业务字段。

## 文件清单
- `stalled-messages-excerpt.json`：旧会话 messages[4..36]（从首次读取含 `E10` 的发票页到最终停止），保留工具名称、参数、每次核验错误与最后两条模型消息。
- `invoice-no-submissions.json`：旧会话全部 6 次 `submit_standard` 的 `invoice_no` 引用与工具返回。
- `stop-reason-and-logs.md`：修复前首次定格的 `blocked.json` `issues` 原文、`events.jsonl` 时间线及 `daemon.log` 摘录。

## 取证结论

1. **模型是否一直提交同一个正确位置？**
   - 共提交 6 次（跨 4 轮扫描周期，单轮模型调用未超 24 步上限）：前 5 次（messages[11]/[13]/[15]/[23]/[27]）均指向 `CI-For Dealer (2)!E10`（可见正式发票页），第 6 次（messages[33]）在 `E10` 被反复拒绝后改试 `Packing List!G10`。
   - 两个单元格原文相同，均为 `"INVOICE NO.:  \nCQLUIL260812HCB-BEECS\n\nPRICE EFF DATE: AUG.12, 2026\n"`，发票号本身没有填错。
2. **错误是否确实回到了模型？**
   - 是。6 次工具结果均原样返回 `{"error": "发票号来源缺少 INVOICE NO. 标记"}`。模型随后通过 `ask_business` 三次向业务核对单元格位置（messages[17]/[21]/[25]），确认 `E10` 后仍被同一错误拦截。
3. **最后是达到调用上限，还是模型自行停止？**
   - 两次均为**模型主动输出纯文本总结（无工具调用）**触发 `AgentStalled`，而非单轮 24 步耗尽：
     - 第一次（messages[35]，06:45:15Z）：模型总结「问题不在内容来源本身」，请求人工决定修复校验器或换单元格，`run_agent` 按设计抛 `AgentStalled` 定格。
     - 第二次（messages[36]，06:48:20Z，仅 `ops.restore` 未清断点）：模型受历史推理影响，未再调用工具便再次输出相同结论并定格。
   - 将旧断点改名留档（`agent-state.stalled.json`）并保留业务答复重新开局后，新会话于 06:50:32Z 出表交付并自动归档（修复提交 `903c4ff`）。

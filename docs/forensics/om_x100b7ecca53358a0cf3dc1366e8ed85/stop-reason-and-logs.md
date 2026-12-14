# 停票原因与日志摘录（om_x100b7ecca53358a0cf3dc1366e8ed85）

## 1. 修复前首次定格的 `blocked.json`（2026-12-14T06:45:15Z，cycle 469）

恢复操作已清除原 `blocked.json`，以下为恢复前读取的原文（`issues` 部分未删改）：

```json
{
  "status": "blocked",
  "artifacts": [],
  "issues": [
    {
      "code": "AGENT_STALLED",
      "message": "标准件反复被同一个发票号校验提示拦截，问题不在内容来源本身。\n\n## 处理情况\n\n**已确认并读取的原始数据**\n\n- 这是一个**配件票**，不是整机。\n- 发票号：`CQLUIL260812HCB-BEECS`；该号码位于发票页 E10，全文为 “INVOICE NO.: …”，另有 PRICE EFF DATE。装箱单 G10 也含同一抬头。\n- 目的国：Togo（多哥），依据发票 A15 “SHIPPED FROM QINGDAO, CHINA TO LOME, TOGO BY SEA”，业务已确认（answer_id=1）。\n- 正式发票依据：`CI-For Dealer (2)`（visible，63 行）。同名 `CI-For Dealer` 为 hidden，明细单价较低，且另有分摊列 P/Q/R/S 及“APPLY TO CUSTOMS CHARGE”行；按规则未混用。\n- 明细 15 行（第 19–33 行），含料号、数量、单价、净重、COO、HS（取 M 列）、中文品名（N 列）、申报要素（O 列）。\n- 总额：J34 = 1432.64；件数 G23 = 2，毛重 J23 = 317（Packing List）。\n\n**当前阻塞点**\n\n我已按 E10、G10（Packing List）两种来源分别提交，均返回同一错误：\n`发票号来源缺少 INVOICE NO. 标记`\n\n这两个单元格的原文确实都以 `INVOICE NO.:` 开头，但校验程序在回读单元格时未能识别该标记。括号换行、合并单元格、或回读时只取了纯文本，都可能造成这种情况。业务已确认：\n- 发票号单元格就是 **E10**（answer_id=3）。\n- 发票号文本为 **CQLUIL260812HCB-BEECS**（answer_id=4）。\n\n我不打算改动这些单元格的原文，因此需要你决定其中一项：\n1. 请校验程序允许对含换行的多行单元格做 INVOICE NO. 标记匹配；或\n2. 指定一个“只含发票号、不含抬头文字”的单元格供引用；或\n3. 确认可以用 `CI-For Dealer (2)!E10` 作为引用，同时忽略该格式提示。\n\n你确认后，我会用同一份数据（明细行 19–33、J34、G23、J23、目的国 answer_id=1）立即重新提交。"
    }
  ],
  "task": "om_x100b7ecca53358a0cf3dc1366e8ed85"
}
```

## 2. `events.jsonl` 定格 / 恢复时间线

```jsonl
{"at": "2026-12-14T06:45:15+00:00", "type": "ticket_blocked", "codes": ["AGENT_STALLED"], "source": "feishu"}
{"at": "2026-12-14T06:48:12+00:00", "type": "ticket_restored", "subtask": null, "was_cancelled": false, "reason": "修复多行 INVOICE NO. 单元格解析后恢复生产第二单"}
{"at": "2026-12-14T06:48:17+00:00", "type": "task_processing_started", "source": "feishu"}
{"at": "2026-12-14T06:48:20+00:00", "type": "ticket_blocked", "codes": ["AGENT_STALLED"], "source": "feishu"}
{"at": "2026-12-14T06:48:37+00:00", "type": "ticket_restored", "subtask": null, "was_cancelled": false, "reason": "多行发票号校验已修复；归档被误报污染的会话断点，保留已确认业务答复重新开局"}
{"at": "2026-12-14T06:50:32+00:00", "type": "task_ready", "ticket": "CQLUIL260812HCB-BEECS", "source": "feishu"}
{"at": "2026-12-14T06:50:32+00:00", "type": "task_auto_archived", "location": "archive/om_x100b7ecca53358a0cf3dc1366e8ed85"}
```

## 3. `daemon.log` 摘录（首次定格 cycle 469 与二次定格 cycle 474）

```text
[2026-12-14T06:44:16+00:00] INFO scan start cycle=468 source=feishu
[2026-12-14T06:44:35+00:00] INFO scan done cycle=468 source=feishu rc=1 result=waiting duration=18.3s awaiting business reply: ?
[2026-12-14T06:45:09+00:00] INFO scan start cycle=469 source=feishu
[2026-12-14T06:45:15+00:00] ERROR scan done cycle=469 source=feishu rc=1 result=error duration=5.6s blocked: ?: status=blocked
[2026-12-14T06:45:19+00:00] INFO ticket ? task=om_x100b7ecca53358a0cf3dc1366e8ed85 state=failed question=- issues=AGENT_STALLED
[2026-12-14T06:48:15+00:00] INFO scan start cycle=474 source=feishu
[2026-12-14T06:48:20+00:00] ERROR scan done cycle=474 source=feishu rc=1 result=error duration=5.1s blocked: ?: status=blocked
```

注：定格后 cycle 470–473 飞书扫描均 `rc=0 processed=0`（约 1.3–2.2s），无重试燃烧。

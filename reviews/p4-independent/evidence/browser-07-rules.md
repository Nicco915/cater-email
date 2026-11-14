CATER 本地管理

任务
批次
规则
模型作业
日志
参考资料
设置
健康
诊断

# 映射规则审核

规则启用/停用是独立的人工审核动作（actor=web-admin，role=reviewer，时间/理由服务端记录）。
它与「模型提案」「本票 stage/采用」是三个不同权限动作：模型路径不会自动启用/停用任何规则，
已确认快照和旧任务也不会因规则状态变化而被改写。ai.mode = assisted。

规则状态适用测试来源版本信息审核操作审核历史

browser_rule_draft@1

浏览器合成草稿规则

draft

```
{
  "kind": "parts",
  "profile": "parts_invoice_v1"
}
```

profiles: [
"parts_invoice_v1"
]

{
"fixture": "reviews/p4-independent/browser_fixture.py"
}
created browser-audit 2026-11-14T16:37:15Z
updated browser-audit 2026-11-14T16:37:15Z

审核理由（必填）
本人已审核该规则的测试来源与 pin，并确认启用
启用规则

时间动作actor/role理由

2026-11-14T16:37:15Zcreate
browser-audit / operatorbrowser draft rule

browser_rule_enabled@1

浏览器合成启用规则

enabled

```
{
  "kind": "machine",
  "profile": "parts_invoice_v1"
}
```

profiles: [
"parts_invoice_v1"
]

{
"fixture": "reviews/p4-independent/browser_fixture.py"
}
created browser-audit 2026-11-14T16:37:15Z
updated reviewer-audit 2026-11-14T16:37:15Z

停用理由（必填）
确认停用该规则（不回写已确认快照/旧任务）
停用规则

时间动作actor/role理由

2026-11-14T16:37:15Zcreate
browser-audit / operatorbrowser enabled rule

2026-11-14T16:37:15Zenable
reviewer-audit / reviewerbrowser fixture independent review

仅绑定本机回环地址 · 出厂默认 dry-run · 2026-11-14T16:38:18Z
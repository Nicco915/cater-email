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

配置已更新并记录审计

# 运行设置

配置变更会写入 config_versions 审计表。此处从不显示或保存邮箱密码；凭证请使用环境变量或 Windows 凭据管理器。

## 允许名单与发送

允许名单模式

test（测试）
production（生产）

测试允许发件人（逗号、分号或换行分隔）
tester@example.com
tester2@example.com

生产允许发件人（逗号、分号或换行分隔）

dry-run

true（不实际发信）
false（允许实发）

发送开关

false（关闭）
true（启用）

轮询间隔（秒，最小 5）

我确认切换/使用 production 模式，并已核对生产允许名单（仅切换到 production 时需要）

模型辅助模式（ai.mode）

off（默认：零 provider 调用）
shadow（只记录建议，不可本票 stage/采用）
assisted（可对 pending 提案做本票 staging；采用仍在确认建票事务）

模式切换会写入 config_versions 并推进作业授权代次；off/shadow 不会静默升级。
已确认快照/旧任务重放不依赖当前模式。

变更原因（审计用）

保存设置

实际发信要求：发送开关为 true、dry-run 为 false，且收件人位于当前生效的允许名单中。出厂默认为 dry-run 且发送关闭。

## 凭证状态（仅布尔值）

imap_env未检测到

smtp_env未检测到

imap_windows_store未检测到

smtp_windows_store未检测到

## 配置审计

#键操作者原因值时间

3
ai.mode
web-admin
P4 浏览器合成：显式切换到 off（审计记录）
查看

```
new: "off"
previous: "assisted"
```

2026-11-14T16:38:31Z

2
ai.mode
audit
P4 browser fixture assisted mode
查看

```
new: "assisted"
previous: "off"
```

2026-11-14T16:37:15Z

1
reference_seed
system
initial country seed
查看

```
new: {
  "seed_version": 2,
  "first_seed": true,
  "inserted_countries": 100,
  "inserted_aliases": 417,
  "authoritative": true
}
previous: null
```

2026-11-14T16:37:15Z

仅绑定本机回环地址 · 出厂默认 dry-run · 2026-11-14T16:38:31Z
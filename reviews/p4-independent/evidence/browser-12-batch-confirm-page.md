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

# 多票批次 batch_0736f429d5f7996bcaf56352

状态open

发起人Tester <tester@example.com>

主题配件发票

Message-ID179467423528.10609.995288439815846714@example.com

邮件指纹fc76b6dbb4b92fe92a61a408c9406865c6591a1e07c500d04e7ea6449af05022

导入2026-11-14T16:37:15Z（browser-audit）

例外确认 / 模型建议 / 追溯

## 方案版本

v1 ✓ ·当前

方案 plan_7fe5d1ff960edaf3517a29d4 · 识别器 split-preview-v1 ·
指纹 02fc41312719c04616e3ec8cc7478ff0f7a1557db207cb4d8f424b76b81f466d ·
2026-11-14T16:37:15Z（browser-audit：初始导入识别）·
batch_ready = true

### 识别状态、规则匹配与模型建议（只读）

候选识别状态匹配规则版本最近模型作业pending 建议/验证

cand-2d8c3807771c23e0

invoice_no=SYN-KITINV-001 · mso=SYNKM1 · order_code=SYN-QM-001 · serial=SYNKSN0001

suggestion_pending 有 pending 模型建议

可在例外确认页审阅并本票 stage（不是采用）

无 enabled 规则命中（不任取）

job_12c4a83feae88b6a6ae1f2f2

succeeded recorded

fake/fake-model · prompt v1

pending prop_62b35c01af8bc…

验证 pass 18 / fail 0

审阅本票

异步模型作业在后台运行，本页/批次详情都不等待 provider；失败/取消/拒绝/失效的完整事件在模型作业页。
模型建议只是建议，stage 只是准备，采用只能通过下方确认建票事务完成。

该批次全部模型作业（1）

作业角色状态建议提示版本创建/更新

job_12c4a83feae88b6a6ae1f2f2
document_understanding
succeeded
recorded
v1
2026-11-14T16:37:15Z

2026-11-14T16:37:15Z

## 候选票（1）

候选
cand-2d8c3807771c23e0
parts

身份

invoice_no: SYN-KITINV-001

mso: SYNKM1

order_code: SYN-QM-001

serial: SYNKSN0001

金额/数量/重量

amount:
75.75

gross_weight:
110

net_weight:
15

packages:
2

sets:
3

tare_weight:
10

附件与区域

kit.xlsx
7aaed35552d4649f

Invoice:kit_invoice Packing list:kit_packing Packing list:kit_application

核对

PREVIEW_TARE_INCLUDED: pass
皮重 10 kg 已包含在箱单毛重合计内，不得再加

PREVIEW_KIT_NET_CROSSCHECK: pass
零件明细净重合计 15 vs 发票总净重 15

建票决定
选入建票

采用服务端 staged 映射提案 prop_62b35c01af8bcc1…
（确认事务内复核批次/方案/候选/规则/pins/资产清单后原子采用）

确认即按当前方案版本与指纹创建所选候选的逐票任务；每个候选必须显式选入或填写排除理由。
本阶段建出的任务保持挂起，不会自动处理或发信。

确认方案并创建逐票任务

## 批次材料（不可变，哈希校验）

角色文件大小SHA-256

attachment
kit.xlsx
6419
7aaed35552d4649f…
下载

raw_mail
kit-c.eml
9748
fc76b6dbb4b92fe9…
下载

## 批次事件

时间动作操作者明细

2026-11-14T16:37:15Z
plan_created
browser-audit
明细

```
{
  "version": 1,
  "candidate_count": 1,
  "batch_ready": true
}
```

2026-11-14T16:37:15Z
batch_imported
browser-audit
明细

```
{
  "filename": "kit-c.eml",
  "mail_hash": "fc76b6dbb4b92fe92a61a408c9406865c6591a1e07c500d04e7ea6449af05022",
  "attachment_count": 1,
  "aliases": {}
}
```

仅绑定本机回环地址 · 出厂默认 dry-run · 2026-11-14T16:38:59Z
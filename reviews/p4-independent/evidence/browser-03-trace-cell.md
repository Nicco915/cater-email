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

# 输出与字段追溯

任务 task_08d09595c346aebe85225592
· v1 · 状态 READY_TO_SEND · 业务类型 parts
· ai.mode=assisted

返回任务页
该任务模型作业

## 追溯概览

任务/版本task_08d09595c346aebe85225592 v1（字段来源 14 条）
批次/票
旧单票路径：无批次/冻结映射/确认快照

确认快照
不适用（旧单票路径）

冻结映射
无冻结映射（旧单票路径或尚未确认）

## 输出产物与固定模板

产物大小/SHA-256模板契约模板哈希

出口台账表体.xlsx

#1 · v1

13587 bytes

4ae96f7f46f42d0645215cc8…

parts_ledger parts_ledger.xlsx · sheet 导入模板

保护行 5 · 数据起始行 6

产物登记 5af46f70b7ce8fd72b6f…

当前模板 5af46f70b7ce8fd72b6f…

下载产物
追溯首行

## 查询

产物

选择产物

出口台账表体.xlsx #1

单元格
sheet（可选，留空按模板）
从输出单元格追溯

record_key

该版本记录键
SYN-BROWSER-001

field（可选，留空列出全部）
从记录/字段追溯

只允许本任务的 artifact / record_key；跨任务或不存在一律 404。
查询只读，不修改任何数据、不执行公式、不调用模型/网络。

## 追溯链 完整（旧单票路径；无冻结映射/快照）

不适用：冻结映射/确认快照（旧单票路径）

输出
标准值
来源证据
映射/规则/提案
checks
审批/适用
快照
模板

### 1. 输出 artifact / sheet / cell

artifact出口台账表体.xlsx（#1，v1）
下载
位置导入模板!B6 · 列 B → 字段 part_code
输出值SYN-BROWSER-001
record_keySYN-BROWSER-001 · row_index=0

### 2. 标准值与采用前后差异

字段part_code
标准值SYN-BROWSER-001
期望输出SYN-BROWSER-001
与输出比对
一致
输出值与标准值一致

处理期 provenance 原始记录

```
{
  "id": 1,
  "task_id": "task_08d09595c346aebe85225592",
  "version": 1,
  "record_key": "SYN-BROWSER-001",
  "field": "part_code",
  "source_kind": "workbook",
  "mail_id": null,
  "created_at": "2026-11-14T16:37:15Z",
  "row_index": 0,
  "value": "SYN-BROWSER-001",
  "source_ref": {
    "type": "workbook",
    "filename": "one.xlsx",
    "sheet": "CI-For Dealer (2)",
    "cell": "A4"
  }
}
```

### 3. 原始来源（原值 / 公式 / 缓存 / 哈希）

来源类型workbook
定位one.xlsx
· CI-For Dealer (2)
!A4

来源文件

one.xlsx · 任务输入

608662bf79cdc3d3d360b54782a8ba6387521b358cb763869c3def9787bc8fe3

字节哈希与登记一致

原值SYN-BROWSER-001（string）
公式（非公式单元格）

同记录处理期字段（14）

字段值

part_codeSYN-BROWSER-001

qty2

unit_price10.5

net_weight3

cooUS

hs_code8414809090

product_name合成品名

spec1|0|合成

currencyUSD

order_no

destinationTGO

gross_weight110

packages2

invoice_noSYN-BROWSER-INV-ONE

### 4. 映射 / 规则 / 提案版本

无冻结映射：旧单票处理路径不生成 MappingProposal/规则版本，字段来源由解析器 provenance 直接记录。

### 5. checks（处理期问题与执行核对）

布局指纹c4279b494d1d4a74bb98
映射执行复核无（旧路径）

该记录/版本没有 task_issues 记录。

解析布局 checks（3）

```
[
  {
    "detail": "数量2×单件重1.5=3.0 vs 总净重3",
    "record_key": "SYN-BROWSER-001",
    "result": "pass",
    "rule": "PARTS_WEIGHT_QTY_X_UNIT"
  },
  {
    "detail": "表头HS列='8414809090' 补充列='8414809090'",
    "record_key": "SYN-BROWSER-001",
    "result": "pass",
    "rule": "PARTS_HS_TITLED_VS_SUPP"
  },
  {
    "detail": "明细净重合计3 vs TOTAL行3",
    "record_key": null,
    "result": "pass",
    "rule": "PARTS_DETAIL_NET_TOTAL"
  }
]
```

### 6. 审批与适用（人/时间/理由/范围）

旧单票路径：没有批次确认/窄范围审查记录（人工修正见任务页 overrides）。

### 7. 确认快照（可信哈希）

不适用（旧单票路径；没有批次冻结快照）。

### 8. 固定模板契约与版本/哈希

模板parts_ledger · parts_ledger.xlsx · sheet 导入模板
保护行/数据起始5 / 6
产物登记哈希5af46f70b7ce8fd72b6ff5fc98a3425aee665599e547a0c67e72df110de81b16
当前模板哈希5af46f70b7ce8fd72b6ff5fc98a3425aee665599e547a0c67e72df110de81b16
一致
输出列契约B=part_code · D=qty（数值） · G=currency · H=unit_price（数值） · J=net_weight（数值） · K=gross_weight（数值） · L=packages（数值） · M=coo · N=destination · T=hs_code · U=product_name · V=spec · Z=order_no · AA=invoice_no
审计列无新增审计列：上表即固定模板白名单列，追溯信息只存在于数据库/界面。

限制说明：普通 append-only 审计 + 哈希可检出改动，但本机数据库管理员仍可直接改库/改文件，
因此这不是"防管理员篡改"的保证；文件清理/测试数据清空/备份恢复会影响对应环节的可追溯性。

仅绑定本机回环地址 · 出厂默认 dry-run · 2026-11-14T16:37:50Z
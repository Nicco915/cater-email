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

任务 task_ad2ac0222a8055c301b61899
· v1 · 状态 READY_TO_SEND · 业务类型 parts
· ai.mode=assisted

返回任务页
该任务模型作业

## 追溯概览

任务/版本task_ad2ac0222a8055c301b61899 v1（字段来源 25 条）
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

13653 bytes

19558e985c45e364f033c7ae…

parts_ledger parts_ledger.xlsx · sheet 导入模板

保护行 5 · 数据起始行 6

产物登记 5af46f70b7ce8fd72b6f…

当前模板 5af46f70b7ce8fd72b6f…

下载产物
追溯首行

## 批次离线执行（挂起，未发布）

当前版本没有显式登记的离线运行。已确认批次子任务保持挂起；默认的 run-batch-offline 不写本目录。

## 查询

产物

选择产物

出口台账表体.xlsx #1

单元格
sheet（可选，留空按模板）
从输出单元格追溯

record_key

该版本记录键
SYN-BROWSE-DUP

field（可选，留空列出全部）
从记录/字段追溯

只允许本任务的 artifact / record_key / 已登记离线运行；跨任务或不存在一律 404。
查询只读，不修改任何数据、不执行公式、不调用模型/网络。离线运行追溯会先复核 manifest
与所有保留字节哈希，失败则拒绝读取并显示校验失败原因。

## 追溯链 部分（存在未记录的环节）

未记录/不完整环节：同键来源行唯一性（qty，历史缺 row_index）、同键来源行唯一性（qty，历史缺 row_index）

不适用：冻结映射/确认快照（旧单票路径）

- 字段 qty 存在多个同键来源行：历史数据缺行号，无法在不猜测的前提下唯一定位

- 字段 qty 存在多个同键来源行：历史数据缺行号，无法在不猜测的前提下唯一定位

输出
标准值
来源证据
映射/规则/提案
checks
审批/适用
快照
模板

### 记录：SYN-BROWSE-DUP · 字段 qty

输出行：
出口台账表体.xlsx 行 6, 7

#### 字段 qty
← D6
无来源

输出值2
标准值2
比对同一记录键在历史来源中有多行且缺 row_index：无法在不猜测的前提下做值比对（partial）

来源：workbook

dup.xlsx · 0c3c8cb6f0ab9d1bf5a3fba7…
字节哈希一致

原值：2（number）

#### 字段 qty
← D7
无来源

输出值1
标准值2
比对同一记录键在历史来源中有多行且缺 row_index：无法在不猜测的前提下做值比对（partial）

来源：workbook

dup.xlsx · 0c3c8cb6f0ab9d1bf5a3fba7…
字节哈希一致

原值：2（number）

### 4. 映射 / 规则 / 提案版本

无冻结映射：旧单票处理路径不生成 MappingProposal/规则版本，字段来源由解析器 provenance 直接记录。

### 5. checks（处理期问题与执行核对）

布局指纹c4279b494d1d4a74bb98
映射执行复核无（旧路径）

该记录/版本没有 task_issues 记录。

解析布局 checks（5）

```
[
  {
    "detail": "数量2×单件重1.5=3.0 vs 总净重3",
    "record_key": "SYN-BROWSE-DUP",
    "result": "pass",
    "rule": "PARTS_WEIGHT_QTY_X_UNIT"
  },
  {
    "detail": "表头HS列='8414809090' 补充列='8414809090'",
    "record_key": "SYN-BROWSE-DUP",
    "result": "pass",
    "rule": "PARTS_HS_TITLED_VS_SUPP"
  },
  {
    "detail": "数量1×单件重2=2 vs 总净重2",
    "record_key": "SYN-BROWSE-DUP",
    "result": "pass",
    "rule": "PARTS_WEIGHT_QTY_X_UNIT"
  },
  {
    "detail": "表头HS列='8414809090' 补充列='8414809090'",
    "record_key": "SYN-BROWSE-DUP",
    "result": "pass",
    "rule": "PARTS_HS_TITLED_VS_SUPP"
  },
  {
    "detail": "明细净重合计5 vs TOTAL行5",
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

仅绑定本机回环地址 · 出厂默认 dry-run · 2026-11-15T12:42:28Z
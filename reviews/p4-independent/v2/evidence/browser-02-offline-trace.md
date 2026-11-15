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

任务 task_6ed56e2c0e7737f38ee21694
· v1 · 状态 RECEIVED · 业务类型 parts
· ai.mode=assisted

返回任务页
该任务模型作业

## 追溯概览

任务/版本task_6ed56e2c0e7737f38ee21694 v1（字段来源 0 条）
批次/票

batch batch_da3b77b03079276da27ae040
· candidate cand-386ff2471e324dfb · plan plan_8a3753e3677006730facb9c0
（v1，指纹 486ef38115af6247e7967cc9ac1ed555c0b54a9ffbc42348f0660f28edda17b4）

确认快照

trusted dd98cda923a5816c0c36d196afd69484ef41ce6a22cb068463b6e538ce1d8486

verified dd98cda923a5816c0c36d196afd69484ef41ce6a22cb068463b6e538ce1d8486
校验一致

资产 1 个 · 2026-11-15T12:39:50Z

冻结映射

proposal

提案 prop_b5d580c23282f4cf04c84834
· 作业 job_3c5854c32189837f831ac469

profile parts_invoice_v1@2
· mapping_digest 145458586d2fa6d08941fbffccd4a1b186defe504b2c2c19c1699756a7a59feb

validator=2 extractor=1 adapter=2
· staged_by=web-admin 2026-11-15T12:39:50Z

## 输出产物与固定模板

当前版本没有已登记输出产物（任务可能尚未执行/未登记；追溯仍可查 record/field 的既有来源）。

## 批次离线执行（挂起，未发布）

这些产物来自显式 run-batch-offline --register-trace：
只读追溯元数据，不是已发布/已采用输出，任务仍保持 execution_hold，
不进入发件箱、不改变状态/版本。模板 key/hash 只有经服务端校验才显示为契约。

运行状态/任务结果模板与产物完整性

offrun_4cd516b4a677a89a89685a0a 未发布

2026-11-15T12:39:50Z · cli-offline

ready · v1

cand-386ff2471e324dfb

目的国 -

reference v2 · 3a3309beda80592a…

2 条 · kind parts

report cd54d85fd0c8bb27…

出口台账表体.xlsx f65ef85f6988713c…

parts_ledger
模板已校验

在查询时复核 manifest/哈希；请从下方“离线运行”表单发起追溯。

追溯 artifact_1

## 查询

产物

选择产物

单元格
sheet（可选，留空按模板）
从输出单元格追溯

record_key

该版本记录键
SYN-P001SYN-P002

field（可选，留空列出全部）
从记录/字段追溯

离线运行

offrun_4cd516b4a677a89a89685a0a（ready，未发布）

artifact key

offrun_4cd516b4a677a89a89685a0a / artifact_1 / 出口台账表体.xlsx

单元格
sheet（可选）
从离线产物追溯

离线运行（record/field）

offrun_4cd516b4a677a89a89685a0a（ready，未发布）

record_key
field（可选）
从离线 record/field 追溯

只允许本任务的 artifact / record_key / 已登记离线运行；跨任务或不存在一律 404。
查询只读，不修改任何数据、不执行公式、不调用模型/网络。离线运行追溯会先复核 manifest
与所有保留字节哈希，失败则拒绝读取并显示校验失败原因。

来源：批次离线执行（挂起，未发布） ·
运行 offrun_4cd516b4a677a89a89685a0a · 状态 ready。
这是审计追溯元数据，不是已发布/已采用输出，不改变任务状态/hold/outbox。

## 追溯链 完整（含冻结映射/快照/来源哈希/模板哈希）

输出
标准值
来源证据
映射/规则/提案
checks
审批/适用
快照
模板

### 1. 输出 artifact / sheet / cell

artifact出口台账表体.xlsx

（离线运行 offrun_4cd516b4a677a89a89685a0a / artifact_1，v1，未发布）

位置导入模板!B6 · 列 B → 字段 part_code
输出值SYN-P001
record_keySYN-P001 · row_index=0

### 2. 标准值与采用前后差异

字段part_code
标准值SYN-P001
期望输出SYN-P001
与输出比对
一致
输出值与标准值一致

处理期 provenance 原始记录

```
{
  "id": 1,
  "run_id": "offrun_4cd516b4a677a89a89685a0a",
  "record_key": "SYN-P001",
  "field": "part_code",
  "source_kind": "workbook",
  "mail_id": null,
  "row_index": 0,
  "created_at": "2026-11-15T12:39:50Z",
  "value": "SYN-P001",
  "source_ref": {
    "type": "workbook",
    "filename": "kit.xlsx",
    "sheet": "Invoice",
    "cell": "D12",
    "row": 12
  }
}
```

### 3. 原始来源（原值 / 公式 / 缓存 / 哈希）

来源类型workbook
定位kit.xlsx
· Invoice
!D12

来源文件

kit.xlsx · 确认快照资产（不可变副本）

fd10fdd5ff70d97bd6bf2b887655b6c4929ac0aff36507f37664953806a74218

字节哈希与登记一致

原值SYN-P001（string）
公式（非公式单元格）

同记录处理期字段（14）

字段值

part_codeSYN-P001

qty6

unit_price10.5

net_weight9

cooUS

hs_code8414809090

product_name合成品名一

spec1|0|合成

currencyUSD

order_no

destinationFRA

gross_weight110

packages2

invoice_noSYN-KITINV-001

### 4. 映射 / 规则 / 提案版本

来源proposal
提案 prop_b5d580c23282f4cf04c84834
· digest 0cab720da8afe83a93f6ecf979b93ceb2db9c0469e918e615ec3df8935514e3b
· recorded_by model:fake
· 作业 job_3c5854c32189837f831ac469

profileparts_invoice_v1@2
· definition_digest b5b2a68adb8481c6613e43876785ea55558f5d1f5c81245ce8691582ab3f671b
冻结摘要mapping 145458586d2fa6d08941fbffccd4a1b186defe504b2c2c19c1699756a7a59feb
adapter 956cb942c76d0f85464d4151d655218d10cbd5416aaf073d6df4541848e0a495
版本schema=3 · validator=2 · extractor=1 · adapter=2
准备人/时间web-admin · 2026-11-15T12:39:50Z

模型作业身份（provider/model/prompt/输入摘要）

作业job_3c5854c32189837f831ac469 · succeeded/recorded
providerfake / fake-model (v1)
prompt/inputv1 · input_digest 748cd376de5b0d614aa31b835f6b4b680f999afca8c2fd50b2186d718c2d83d1 · complete=1 · redactions=0

提案原文/业务问题（建议不是批准）

```
[
  {
    "field": "part_code",
    "op": {
      "column": {
        "header_row": 10,
        "kind": "header",
        "text": "Part Code"
      },
      "op": "column",
      "region": "reg_94c50333579a83a83c812200",
      "rows": {
        "header_row": 10,
        "kind": "after_header",
        "stop_at": "total"
      }
    },
    "role": "detail"
  },
  {
    "field": "qty",
    "op": {
      "column": {
        "header_row": 10,
        "kind": "header",
        "text": "Qty"
      },
      "op": "column",
      "region": "reg_94c50333579a83a83c812200",
      "rows": {
        "header_row": 10,
        "kind": "after_header",
        "stop_at": "total"
      }
    },
    "role": "detail"
  },
  {
    "field": "unit_price",
    "op": {
      "column": {
        "header_row": 10,
        "kind": "header",
        "text": "Unit Price"
      },
      "op": "column",
      "region": "reg_94c50333579a83a83c812200",
      "rows": {
        "header_row": 10,
        "kind": "after_header",
        "stop_at": "total"
      }
    },
    "role": "detail"
  }
]
```

验证：pass 18 / fail 0 · blocking=False

### 5. checks（处理期问题与执行核对）

布局指纹467b305918a92ca1c302
映射执行复核

```
{
  "verified": true,
  "schema_version": 3,
  "origin": {
    "job_id": "job_3c5854c32189837f831ac469",
    "kind": "proposal",
    "proposal_digest": "0cab720da8afe83a93f6ecf979b93ceb2db9c0469e918e615ec3df8935514e3b",
    "proposal_id": "prop_b5d580c23282f4cf04c84834",
    "recorded_by": "model:fake"
  },
  "rule": null,
  "profile": {
    "name": "parts_invoice_v1",
    "version": 2
  },
  "trusted_scope_enforced": true,
  "validator_version": 2,
  "adapter_version": 2,
  "mapping_digest": "145458586d2fa6d08941fbffccd4a1b186defe504b2c2c19c1699756a7a59feb",
  "record_count": 2,
  "fee_rows": [],
  "source_id": "src_a80df3a6e564a6c017f60889",
  "source_sha256": "fd10fdd5ff70d97bd6bf2b887655b6c4929ac0aff36507f37664953806a74218",
  "fields": [
    "part_code",
    "qty",
    "unit_price"
  ],
  "filename": "kit.xlsx",
  "records_consumed": 2,
  "fields_consumed": [
    "part_code",
    "qty",
    "unit_price"
  ],
  "residue_reviews_cleared": [],
  "effective_checks": [
    {
      "rule": "MAPPED_FIELD_SANE",
      "record_key": "SYN-P001",
      "result": "pass",
      "detail": "生效记录数量/单价/金额/净重缺失或非正/负值"
    },
    {
      "rule": "MAPPED_AMOUNT_ROW",
      "record_key": "SYN-P001",
      "result": "pass",
      "detail": "单价10.5×数量6=63.0 vs 行金额63"
    },
    {
      "rule": "MAPPED_WEIGHT_ROW",
      "record_key": "SYN-P001",
      "result": "pass",
      "detail": "单件净重1.5×数量6 vs 行净重9"
    },
    {
      "rule": "MAPPED_QTY_ROW",
      "record_key": "SYN-P001",
      "result": "pass",
      "detail": "每套数量2×套数3=6 vs 总数量6"
    },
    {
      "rule": "MAPPED_HS_FORMAT",
      "record_key": "SYN-P001",
      "result": "pass",
      "detail": "HS 编码 '8414809090' 缺失或格式无效"
    },
    {
      "rule": "MAPPED_PRODUCT_NAME_PRESENT",
      "record_key": "SYN-P001",
      "result": "pass",
      "detail": "生效记录缺少品名（映射覆盖后不得为空）"
    },
    {
      "rule": "MAPPED_SPEC_PRESENT",
      "record_key": "SYN-P001",
      "result": "pass",
      "detail": "生效记录缺少申报要素（映射覆盖后不得为空）"
    },
    {
      "rule": "MAPPED_COO_PRESENT",
      "record_key": "SYN-P001",
      "result": "pass",
      "detail": "生效记录缺少COO（映射覆盖后不得为空）"
    },
    {
      "rule": "MAPPED_FIELD_SANE",
      "record_key": "SYN-P002",
      "result": "pass",
      "detail": "生效记录数量/单价/金额/净重缺失或非正/负值"
    },
    {
      "rule": "MAPPED_AMOUNT_ROW",
      "record_key": "SYN-P002",
      "result": "pass",
      "detail": "单价4.25×数量3=12.75 vs 行金额12.75"
    },
    {
      "rule": "MAPPED_WEIGHT_ROW",
      "record_key": "SYN-P002",
      "result": "pass",
      "detail": "单件净重2×数量3 vs 行净重6"
    },
    {
      "rule": "MAPPED_QTY_ROW",
      "record_key": "SYN-P002",
      "result": "pass",
      "detail": "每套数量1×套数3=3 vs 总数量3"
    },
    {
      "rule": "MAPPED_HS_FORMAT",
      "record_key": "SYN-P002",
      "result": "pass",
      "detail": "HS 编码 '8414809090' 缺失或格式无效"
    },
    {
      "rule": "MAPPED_PRODUCT_NAME_PRESENT",
      "record_key": "SYN-P002",
      "result": "pass",
      "detail": "生效记录缺少品名（映射覆盖后不得为空）"
    },
    {
      "rule": "MAPPED_SPEC_PRESENT",
      "record_key": "SYN-P002",
      "result": "pass",
      "detail": "生效记录缺少申报要素（映射覆盖后不得为空）"
    },
    {
      "rule": "MAPPED_COO_PRESENT",
      "record_key": "SYN-P002",
      "result": "pass",
      "detail": "生效记录缺少COO（映射覆盖后不得为空）"
    },
    {
      "rule": "MAPPED_INVOICE_AMOUNT_TOTAL",
      "record_key": null,
      "result": "pass",
      "detail": "生效行金额合计75.75+费用0=75.75 vs TOTAL 行75.75"
    },
    {
      "rule": "MAPPED_INVOICE_NET_TOTAL",
      "record_key": null,
      "result": "pass",
      "detail": "生效净重合计15+费用行净重0=15 vs TOTAL 行15"
    },
    {
      "rule": "MAPPED_INVOICE_QTY_CONSERVED",
      "record_key": null,
      "result": "pass",
      "detail": "生效数量合计9 vs 已确认数量合计9"
    },
    {
      "rule": "MAPPED_PACKING_NET_CROSSCHECK",
      "record_key": null,
      "result": "pass",
      "detail": "生效净重合计15 vs 箱单零件净重15"
    }
  ]
}
```

该记录/版本没有 task_issues 记录。

映射执行最终核对（20）

```
[
  {
    "rule": "MAPPED_FIELD_SANE",
    "record_key": "SYN-P001",
    "result": "pass",
    "detail": "生效记录数量/单价/金额/净重缺失或非正/负值"
  },
  {
    "rule": "MAPPED_AMOUNT_ROW",
    "record_key": "SYN-P001",
    "result": "pass",
    "detail": "单价10.5×数量6=63.0 vs 行金额63"
  },
  {
    "rule": "MAPPED_WEIGHT_ROW",
    "record_key": "SYN-P001",
    "result": "pass",
    "detail": "单件净重1.5×数量6 vs 行净重9"
  },
  {
    "rule": "MAPPED_QTY_ROW",
    "record_key": "SYN-P001",
    "result": "pass",
    "detail": "每套数量2×套数3=6 vs 总数量6"
  },
  {
    "rule": "MAPPED_HS_FORMAT",
    "record_key": "SYN-P001",
    "result": "pass",
    "detail": "HS 编码 '8414809090' 缺失或格式无效"
  },
  {
    "rule": "MAPPED_PRODUCT_NAME_PRESENT",
    "record_key": "SYN-P001",
    "result": "pass",
    "detail": "生效记录缺少品名（映射覆盖后不得为空）"
  },
  {
    "rule": "MAPPED_SPEC_PRESENT",
    "record_key": "SYN-P001",
    "result": "pass",
    "detail": "生效记录缺少申报要素（映射覆盖后不得为空）"
  },
  {
    "rule": "MAPPED_COO_PRESENT",
    "record_key": "SYN-P001",
    "result": "pass",
    "detail": "生效记录缺少COO（映射覆盖后不得为空）"
  },
  {
    "rule": "MAPPED_FIELD_SANE",
    "record_key": "SYN-P002",
    "result": "pass",
    "detail": "生效记录数量/单价/金额/净重缺失或非正/负值"
  },
  {
    "rule": "MAPPED_AMOUNT_ROW",
    "record_key": "SYN-P002",
    "result": "pass",
    "detail": "单价4.25×数量3=12.75 vs 行金额12.75"
  },
  {
    "rule": "MAPPED_WEIGHT_ROW",
    "record_key": "SYN-P002",
    "result": "pass",
    "detail": "单件净重2×数量3 vs 行净重6"
  },
  {
    "rule": "MAPPED_QTY_ROW",
    "record_key": "SYN-P002",
    "result": "pass",
    "detail": "每套数量1×套数3=3 vs 总数量3"
  },
  {
    "rule": "MAPPED_HS_FORMAT",
    "record_key": "SYN-P002",
    "result": "pass",
    "detail": "HS 编码 '8414809090' 缺失或格式无效"
  },
  {
    "rule": "MAPPED_PRODUCT_NAME_PRESENT",
    "record_key": "SYN-P002",
    "result": "pass",
    "detail": "生效记录缺少品名（映射覆盖后不得为空）"
  },
  {
    "rule": "MAPPED_SPEC_PRESENT",
    "record_key": "SYN-P002",
    "result": "pass",
    "detail": "生效记录缺少申报要素（映射覆盖后不得为空）"
  },
  {
    "rule": "MAPPED_COO_PRESENT",
    "record_key": "SYN-P002",
    "result": "pass",
    "detail": "生效记录缺少COO（映射覆盖后不得为空）"
  },
  {
    "rule": "MAPPED_INVOICE_AMOUNT_TOTAL",
    "record_key": null,
    "result": "pass",
    "detail": "生效行金额合计75.75+费用0=75.75 vs TOTAL 行75.75"
  },
  {
    "rule": "MAPPED_INVOICE_NET_TOTAL",
    "record_key": null,
    "result": "pass",
    "detail": "生效净重合计15+费用行净重0=15 vs TOTAL 行15"
  },
  {
    "rule": "MAPPED_INVOICE_QTY_CONSERVED",
    "record_key": null,
    "result": "pass",
    "detail": "生效数量合计9 vs 已确认数量合计9"
  },
  {
    "rule": "MAPPED_PACKING_NET_CROSSCHECK",
    "record_key": null,
    "result": "pass",
    "detail": "生效净重合计15 vs 箱单零件净重15"
  }
]
```

解析布局 checks（27）

```
[
  {
    "rule": "KIT_QTY_PER_SET_X_SETS",
    "record_key": "SYN-P001",
    "result": "pass",
    "detail": "每套数量2×套数3=6 vs 总数量6"
  },
  {
    "rule": "KIT_PRICE_ROW",
    "record_key": "SYN-P001",
    "result": "pass",
    "detail": "单价10.5×总数量6=63.0 vs 行总价63"
  },
  {
    "rule": "KIT_WEIGHT_ROW",
    "record_key": "SYN-P001",
    "result": "pass",
    "detail": "单件净重1.5×总数量6=9.0 vs 总净重9"
  },
  {
    "rule": "KIT_HS_TITLED_VS_SUPP",
    "record_key": "SYN-P001",
    "result": "pass",
    "detail": "CHN HS Code=8414809090 补充列HS=8414809090"
  },
  {
    "rule": "KIT_QTY_PER_SET_X_SETS",
    "record_key": "SYN-P002",
    "result": "pass",
    "detail": "每套数量1×套数3=3 vs 总数量3"
  },
  {
    "rule": "KIT_PRICE_ROW",
    "record_key": "SYN-P002",
    "result": "pass",
    "detail": "单价4.25×总数量3=12.75 vs 行总价12.75"
  },
  {
    "rule": "KIT_WEIGHT_ROW",
    "record_key": "SYN-P002",
    "result": "pass",
    "detail": "单件净重2×总数量3=6 vs 总净重6"
  },
  {
    "rule": "KIT_HS_TITLED_VS_SUPP",
    "record_key": "SYN-P002",
    "result": "pass",
    "detail": "CHN HS Code=8414809090 补充列HS=8414809090"
  },
  {
    "rule": "KIT_INVOICE_TOTAL_AMOUNT",
    "record_key": null,
    "result": "pass",
    "detail": "明细/费用金额合计75.75 vs TOTAL行75.75（含费用 0）"
  },
  {
    "rule": "KIT_INVOICE_TOTAL_NET",
    "record_key": null,
    "result": "pass",
    "detail": "明细净重合计15 vs TOTAL行15"
  },
  {
    "rule": "KIT_PACKING_TOTALS",
    "record_key": null,
    "result": "pass",
    "detail": "首段套数明细合计3 vs TOTAL行3"
  },
  {
    "rule": "KIT_PACKING_TOTALS",
    "record_key": null,
    "result": "pass",
    "detail": "首段件数明细合计2 vs TOTAL行2"
  },
  {
    "rule": "KIT_PACKING_TOTALS",
    "record_key": null,
    "result": "pass",
    "detail": "首段毛重明细合计110 vs TOTAL行110"
  },
  {
    "rule": "KIT_PACKING_TARE_INCLUDED",
    "record_key": null,
    "result": "pass",
    "detail": "皮重 10 kg 已包含在毛重合计内，不得再加"
  },
  {
    "rule": "KIT_PACKING_PARTS_TOTAL",
    "record_key": null,
    "result": "pass",
    "detail": "零件总数量明细合计9 vs 后段TOTAL行9"
  },
  {
    "rule": "KIT_PACKING_PARTS_TOTAL",
    "record_key": null,
    "result": "pass",
    "detail": "零件净重明细合计15 vs 后段TOTAL行15"
  },
  {
    "rule": "KIT_NET_CROSSCHECK",
    "record_key": null,
    "result": "pass",
    "detail": "箱单后段零件净重合计15 vs 发票总净重15"
  },
  {
    "rule": "KIT_QTY_CROSSCHECK",
    "record_key": null,
    "result": "pass",
    "detail": "箱单后段零件总数量9 vs 发票明细总数量9"
  },
  {
    "rule": "KIT_IDENTITY",
    "record_key": null,
    "result": "pass",
    "detail": "order_code 已确认['SYN-QM-001'] vs 应用表['SYN-QM-001']"
  },
  {
    "rule": "KIT_IDENTITY",
    "record_key": null,
    "result": "pass",
    "detail": "mso 已确认['SYNKM1'] vs 应用表['SYNKM1']"
  },
  {
    "rule": "KIT_IDENTITY",
    "record_key": null,
    "result": "pass",
    "detail": "serial 已确认['SYNKSN0001'] vs 应用表['SYNKSN0001']"
  },
  {
    "rule": "KIT_CONFIRMED_FACT",
    "record_key": null,
    "result": "pass",
    "detail": "候选确认 amount=75.75 vs 正式读取 75.75"
  },
  {
    "rule": "KIT_CONFIRMED_FACT",
    "record_key": null,
    "result": "pass",
    "detail": "候选确认 net_weight=15 vs 正式读取 15"
  },
  {
    "rule": "KIT_CONFIRMED_FACT",
    "record_key": null,
    "result": "pass",
    "detail": "候选确认 gross_weight=110 vs 正式读取 110"
  },
  {
    "rule": "KIT_CONFIRMED_FACT",
    "record_key": null,
    "result": "pass",
    "detail": "候选确认 packages=2 vs 正式读取 2"
  },
  {
    "rule": "KIT_CONFIRMED_FACT",
    "record_key": null,
    "result": "pass",
    "detail": "候选确认 sets=3 vs 正式读取 3"
  },
  {
    "rule": "KIT_CONFIRMED_FACT",
    "record_key": null,
    "result": "pass",
    "detail": "候选确认 tare_weight=10 vs 正式读取 10"
  }
]
```

### 6. 审批与适用（人/时间/理由/范围）

批次确认web-admin · 2026-11-15T12:39:50Z
· 指纹 486ef38115af6247e7967cc9ac1ed555c0b54a9ffbc42348f0660f28edda17b4
· plan plan_8a3753e3677006730facb9c0
候选cand-386ff2471e324dfb

提案决定（1）

提案状态决定人/时间理由

prop_b5d580c23282f4cf04c84834adopted
web-admin

2026-11-15T12:39:50Z

随确认建票采用（staging 服务端验证证据已绑定）

stage 事件（proposal 冻结映射准备，非采用）

动作actor/时间理由明细

stageweb-admin

2026-11-15T12:39:50Z

v2 browser staging

```
{"mapping_digest": "145458586d2fa6d08941fbffccd4a1b186defe504b2c2c19c1699756a7a59feb", "scope_region_count": 2}
```

目的国逐票确认事件（业务审批）

```
[
  {
    "id": 2,
    "task_id": "task_6ed56e2c0e7737f38ee21694",
    "version": 1,
    "attempt_id": null,
    "stage": "destination",
    "from_status": null,
    "to_status": null,
    "code": "batch_destination_confirmed",
    "actor": "web-admin",
    "created_at": "2026-11-15T12:39:50Z",
    "detail": {
      "batch_id": "batch_da3b77b03079276da27ae040",
      "plan_id": "plan_8a3753e3677006730facb9c0",
      "requested_country": "FRA",
      "previous_destination_name": null,
      "previous_destination_alpha3": null,
      "destination_name": "法国",
      "destination_alpha3": "FRA",
      "before": {
        "destination_name": null,
        "destination_alpha3": null
      },
      "after": {
        "destination_name": "法国",
        "destination_alpha3": "FRA"
      },
      "reference_version": 2,
      "reason": "v2 browser destination",
      "expected_revision": 0,
      "selection_scope": [
        "task_6ed56e2c0e7737f38ee21694"
      ]
    }
  }
]
```

### 7. 确认快照（可信哈希）

trusted_hashdd98cda923a5816c0c36d196afd69484ef41ce6a22cb068463b6e538ce1d8486
verified_hashdd98cda923a5816c0c36d196afd69484ef41ce6a22cb068463b6e538ce1d8486
校验ok
资产数/创建1 · 2026-11-15T12:39:50Z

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

仅绑定本机回环地址 · 出厂默认 dry-run · 2026-11-15T12:40:32Z
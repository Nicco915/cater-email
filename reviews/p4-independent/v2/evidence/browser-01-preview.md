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

# 例外确认与审核准备

批次 batch_a5ce3a13c3b8527656c84047
· 方案 v1 plan_b469ab94cc8c55385c399154
· ai.mode = assisted

返回批次页
该批次模型作业

ai.mode=assisted：可对服务端已登记 pending 提案做本票 staging。
stage 只是准备，不是采用；采用只在批次确认建票事务内发生。

## 按票识别状态

候选票类别识别状态匹配规则最近作业pending 建议

cand-bf1f96650cc067c4

invoice_no=SYN-KITINV-001 ·

mso=SYNKM1 ·

order_code=SYN-QM-001 ·

serial=SYNKSN0001

parts
suggestion_pending 有 pending 模型建议

可在例外确认页审阅并本票 stage（不是采用）

0 条 enabled 规则命中（不任取）

job_373f3fd5d3e0cecafa9dba67

succeeded
recorded

1

查看本票

## 本票：cand-bf1f96650cc067c4

### 识别与问题

类别parts
识别状态suggestion_pending 有 pending 模型建议 — 可在例外确认页审阅并本票 stage（不是采用）
需要确认否
匹配规则

0 条 enabled 规则命中
（检出 profile：parts_invoice_v1）

### 金额 / 数量 / 重量事实（仅展示，不构成批准）

amount
75.75

gross_weight
110

net_weight
15

packages
2

sets
3

tare_weight
10

### 原文 / 单元格 / 公式（问题来源，只读）

该候选没有可定位的问题来源单元格。

### 异步模型作业（页面不等待 provider）

作业角色/模式状态建议状态provider / model提示版本创建/更新错误/说明

job_373f3fd5d3e0cecafa9dba67
document_understanding

assisted

succeeded

尝试 0/3

recorded

提案 prop_21f8082a160…

fake / fake-model (v1)

3fe7efdb8b202dc9… complete=1 redactions=0

v1
2026-11-15T12:39:50Z

2026-11-15T12:39:50Z

-

成功、失败、取消、拒绝、失效（晚到/旧租约/模式代次变化）都保留在作业事件中；
查看作业列表。

### 模型建议与验证结果（建议不是事实/批准）

pending
提案 prop_21f8082a1600c7cca952ce41

created_by=model:fake · 2026-11-15T12:39:50Z

验证：无阻断
（pass 18 / fail 0）

模型 confidence=0.9（仅展示，不决定放行）

#### 采用前 / 采用后预览（真实受限映射执行器投影；只读，未写出/未采用）

前值：当前未采用映射：没有本票标准记录（仅候选原始证据）。后值：采用后预览（profile parts_invoice_v1@2；仅预览，未写入）。
“变化”只表示 raw→标准值差异（如规范化/数值量化），不代表已批准。

当前候选事实（未采用映射；仅展示）

amount{
"conflict": false,
"sources": [
{
"cell": "J14",
"filename": "kit.xlsx",
"row": 14,
"sheet": "Invoice",
"type": "workbook"
}
],
"value": "75.75"
}

gross_weight{
"conflict": false,
"sources": [
{
"cell": "K11",
"filename": "kit.xlsx",
"row": 11,
"sheet": "Packing list",
"type": "workbook"
}
],
"value": "110"
}

net_weight{
"conflict": false,
"sources": [
{
"cell": "L14",
"filename": "kit.xlsx",
"row": 14,
"sheet": "Invoice",
"type": "workbook"
}
],
"value": "15"
}

packages{
"conflict": false,
"sources": [
{
"cell": "H11",
"filename": "kit.xlsx",
"row": 11,
"sheet": "Packing list",
"type": "workbook"
}
],
"value": "2"
}

sets{
"conflict": false,
"sources": [
{
"cell": "G11",
"filename": "kit.xlsx",
"row": 11,
"sheet": "Packing list",
"type": "workbook"
}
],
"value": "3"
}

tare_weight{
"conflict": false,
"sources": [
{
"cell": "K10",
"filename": "kit.xlsx",
"row": 10,
"sheet": "Packing list",
"type": "workbook"
}
],
"value": "10"
}

投影 2 条记录，0 个字段有 raw→标准值变化；
未知/空值字段：无。

记录字段当前/原始值采用后标准值变化来源定位

SYN-P001
part_code
SYN-P001
SYN-P001
无差异
查看

```
[
  {
    "sheet": "Invoice",
    "cell": "D12",
    "evidence_id": "ev_4ee9e8eaaa9c3c377eb12d2d",
    "region_id": "reg_e48466b4f7a3c7d6b434e4da"
  }
]
```

SYN-P001
qty
6
6
无差异
查看

```
[
  {
    "sheet": "Invoice",
    "cell": "H12",
    "evidence_id": "ev_fcf53baed72700cde0668bfc",
    "region_id": "reg_e48466b4f7a3c7d6b434e4da"
  }
]
```

SYN-P001
unit_price
10.5
10.5
无差异
查看

```
[
  {
    "sheet": "Invoice",
    "cell": "I12",
    "evidence_id": "ev_9f77eb15f3275457a411be67",
    "region_id": "reg_e48466b4f7a3c7d6b434e4da"
  }
]
```

SYN-P002
part_code
SYN-P002
SYN-P002
无差异
查看

```
[
  {
    "sheet": "Invoice",
    "cell": "D13",
    "evidence_id": "ev_548cd6810a42eca69b785cdf",
    "region_id": "reg_e48466b4f7a3c7d6b434e4da"
  }
]
```

SYN-P002
qty
3
3
无差异
查看

```
[
  {
    "sheet": "Invoice",
    "cell": "H13",
    "evidence_id": "ev_548652cfdd3fd4f180339fa7",
    "region_id": "reg_e48466b4f7a3c7d6b434e4da"
  }
]
```

SYN-P002
unit_price
4.25
4.25
无差异
查看

```
[
  {
    "sheet": "Invoice",
    "cell": "I13",
    "evidence_id": "ev_5192855b69bbc242d99adb17",
    "region_id": "reg_e48466b4f7a3c7d6b434e4da"
  }
]
```

#### 采用后将使用的字段映射（声明式）

字段角色操作（受限声明）

part_codedetail

```
{
  "column": {
    "header_row": 10,
    "kind": "header",
    "text": "Part Code"
  },
  "op": "column",
  "region": "reg_e48466b4f7a3c7d6b434e4da",
  "rows": {
    "header_row": 10,
    "kind": "after_header",
    "stop_at": "total"
  }
}
```

qtydetail

```
{
  "column": {
    "header_row": 10,
    "kind": "header",
    "text": "Qty"
  },
  "op": "column",
  "region": "reg_e48466b4f7a3c7d6b434e4da",
  "rows": {
    "header_row": 10,
    "kind": "after_header",
    "stop_at": "total"
  }
}
```

unit_pricedetail

```
{
  "column": {
    "header_row": 10,
    "kind": "header",
    "text": "Unit Price"
  },
  "op": "column",
  "region": "reg_e48466b4f7a3c7d6b434e4da",
  "rows": {
    "header_row": 10,
    "kind": "after_header",
    "stop_at": "total"
  }
}
```

#### 提案引用的原始证据（当前可信来源；公式不执行）

sheet
kit.xlsx
cab828ebd2b66ccc…
{
"sheet": "Invoice"
}

定位原值公式缓存类型

{
"sheet": "Invoice",
"cell": "G6"
}
INVOICE NO.: SYN-KITINV-001

PRICE EFF DATE: NOV 03, 2026
-
-
string

{
"sheet": "Invoice",
"cell": "A10"
}
Health Care Kit No
-
-
string

{
"sheet": "Invoice",
"cell": "B10"
}
CHN HS Code
-
-
string

{
"sheet": "Invoice",
"cell": "C10"
}
COO
-
-
string

{
"sheet": "Invoice",
"cell": "D10"
}
Part Code
-
-
string

{
"sheet": "Invoice",
"cell": "F10"
}
Qty/SET
-
-
string

{
"sheet": "Invoice",
"cell": "G10"
}
SET QTY
-
-
string

{
"sheet": "Invoice",
"cell": "H10"
}
Qty
-
-
string

{
"sheet": "Invoice",
"cell": "I10"
}
Unit Price
-
-
string

{
"sheet": "Invoice",
"cell": "J10"
}
T'Price
-
-
string

{
"sheet": "Invoice",
"cell": "I11"
}
IN USD
-
-
string

{
"sheet": "Invoice",
"cell": "K11"
}
单件净重
-
-
string

逐条验证 checks（18）

规则/版本结果scope期望/观察理由/动作

SCHEMA_VALID@2
pass
blocking
schema_version=1

```
{
  "expected": null,
  "observed": null
}
```

BUNDLE_DIGEST@2
pass
blocking

```
{
  "expected": {
    "bundle_id": "eb_7e1cc651b0d4b8e51be13c77",
    "digest": "b90f1115ac62a66ed4a873cb962250c20bb765c3f16ef241448590145e819053"
  },
  "observed": null
}
```

REFS_EXIST@2
pass
blocking

```
{
  "expected": null,
  "observed": null
}
```

SCOPE_SOURCES@2
pass
blocking
src_2e0e3e4fd4aa3902c1e672d1

```
{
  "expected": null,
  "observed": null
}
```

GLOBAL_COVERAGE@2
pass
blocking

```
{
  "expected": null,
  "observed": null
}
```

TRUSTED_SCOPE@2
pass
blocking

```
{
  "expected": null,
  "observed": null
}
```

COVERAGE_COMPLETE@2
pass
blocking

```
{
  "expected": null,
  "observed": null
}
```

PROFILE_KNOWN@2
pass
blocking

```
{
  "expected": null,
  "observed": null
}
```

REFS_RESOLVE@2
pass
blocking

```
{
  "expected": null,
  "observed": null
}
```

FORMULA_CACHE@2
pass
blocking

```
{
  "expected": null,
  "observed": null
}
```

HEADER_BOUNDARY@2
pass
blocking

```
{
  "expected": null,
  "observed": null
}
```

ROW_COVERAGE@2
pass
blocking

```
{
  "expected": "明细区有内容的行全部归属或声明排除",
  "observed": null
}
```

FEE_ROW_ROLE@2
pass
blocking

```
{
  "expected": null,
  "observed": null
}
```

TOTAL_CONSISTENCY@2
pass
blocking

```
{
  "expected": null,
  "observed": null
}
```

EXCLUSIONS_REVIEW@2
pass
blocking

```
{
  "expected": null,
  "observed": null
}
```

DUPLICATE_IDENTITY@2
pass
blocking

```
{
  "expected": null,
  "observed": null
}
```

IDENTITY_LINK@2
pass
blocking

```
{
  "expected": null,
  "observed": null
}
```

FIELD_TYPES@2
pass
blocking
parts_invoice_v1

```
{
  "expected": null,
  "observed": null
}
```

### 操作（职责分离，互不替代）

#### 1. 分析 / 重新分析（只提交异步作业；不等于 stage/采用）

分析/重新分析理由（必填，审计）

重新分析（生成新作业；需已有终态作业且无 pending 提案）

规则优先：若当前恰好一条 enabled 规则命中，提交会返回规则命中且零模型调用。
在途作业（0）不会重复提交；有 pending 提案时必须先拒绝或直接 stage，不能并存新 pending。

提交分析

#### 2. 本票 stage（准备冻结映射；仍不是采用）

准备本票映射（proposal prop_21f8082a160…）

#### 3. 采用（只能通过确认建票；本页不提供采用按钮）

确认建票会在同一事务内复核批次/方案/候选/规则/pins/资产清单并原子采用 staged 提案。
前往批次确认页

#### 4. 拒绝模型建议（独立审计动作）

拒绝提案 prop_21f8082a160…

#### 5. 通用规则启用/停用（第三类权限，独立页面）

模型路径绝不自动启用/停用规则；本票采用也不会把模型提案泛化为通用规则。
前往规则审核页

仅绑定本机回环地址 · 出厂默认 dry-run · 2026-11-15T12:40:17Z
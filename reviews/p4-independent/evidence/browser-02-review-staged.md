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

批次 batch_0736f429d5f7996bcaf56352
· 方案 v1 plan_7fe5d1ff960edaf3517a29d4
· ai.mode = assisted

返回批次页
该批次模型作业

ai.mode=assisted：可对服务端已登记 pending 提案做本票 staging。
stage 只是准备，不是采用；采用只在批次确认建票事务内发生。

## 按票识别状态

候选票类别识别状态匹配规则最近作业pending 建议

cand-2d8c3807771c23e0

invoice_no=SYN-KITINV-001 ·

mso=SYNKM1 ·

order_code=SYN-QM-001 ·

serial=SYNKSN0001

parts
suggestion_pending 有 pending 模型建议

可在例外确认页审阅并本票 stage（不是采用）

0 条 enabled 规则命中（不任取）

job_12c4a83feae88b6a6ae1f2f2

succeeded
recorded

1

查看本票

## 本票：cand-2d8c3807771c23e0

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

job_12c4a83feae88b6a6ae1f2f2
document_understanding

assisted

succeeded

尝试 0/3

recorded

提案 prop_62b35c01af8…

fake / fake-model (v1)

1d711f8df01d3d2f… complete=1 redactions=0

v1
2026-11-14T16:37:15Z

2026-11-14T16:37:15Z

-

成功、失败、取消、拒绝、失效（晚到/旧租约/模式代次变化）都保留在作业事件中；
查看作业列表。

### 模型建议与验证结果（建议不是事实/批准）

pending
提案 prop_62b35c01af8bcc1f68c93c5e
已 stage（未采用）

created_by=model:fake · 2026-11-14T16:37:15Z

验证：无阻断
（pass 18 / fail 0）

模型 confidence=0.9（仅展示，不决定放行）

已准备冻结映射摘要 9af79019e72847343363f43759924675d3ff9e64a0f8faf9b0ff66cdcc21cbec
origin=proposal
profile parts_invoice_v1@2
validator=2 extractor=1 adapter=2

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
  "region": "reg_d0701faa5f36c2f713ed7d51",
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
  "region": "reg_d0701faa5f36c2f713ed7d51",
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
  "region": "reg_d0701faa5f36c2f713ed7d51",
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
7aaed35552d4649f…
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
"cell": "E10"
}
Description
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
    "bundle_id": "eb_7ed280045ab3a4dcd522a0f0",
    "digest": "d17f4a53d677b027b769326a73ad275f124c9af5924f59713834147b4ade5303"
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
src_f7b2235461b67f8f981982ad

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

准备本票映射（proposal prop_62b35c01af8…）

#### 3. 采用（只能通过确认建票；本页不提供采用按钮）

确认建票会在同一事务内复核批次/方案/候选/规则/pins/资产清单并原子采用 staged 提案。
前往批次确认页

#### 4. 拒绝模型建议（独立审计动作）

拒绝提案 prop_62b35c01af8…

#### 5. 通用规则启用/停用（第三类权限，独立页面）

模型路径绝不自动启用/停用规则；本票采用也不会把模型提案泛化为通用规则。
前往规则审核页

仅绑定本机回环地址 · 出厂默认 dry-run · 2026-11-14T16:37:43Z
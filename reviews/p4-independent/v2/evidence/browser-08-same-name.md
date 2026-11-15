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

批次 batch_57f75499533d2127b13e808b
· 方案 v1 plan_cf3db29a29a218b2cf5237b8
· ai.mode = assisted

返回批次页
该批次模型作业

ai.mode=assisted：可对服务端已登记 pending 提案做本票 staging。
stage 只是准备，不是采用；采用只在批次确认建票事务内发生。

## 按票识别状态

候选票类别识别状态匹配规则最近作业pending 建议

cand-2110ccdff26c734a

invoice_no=INV-A ·

mso=MSOA1 ·

serial=S000001

machine 需确认
blocked 存在阻断问题

需人工核对/调整后才能建票

0 条 enabled 规则命中（不任取）

-

0

查看本票

cand-4edd811f66a218ab

invoice_no=INV-B ·

mso=MSOB1 ·

serial=S000002

machine 需确认
blocked 存在阻断问题

需人工核对/调整后才能建票

0 条 enabled 规则命中（不任取）

-

0

查看本票

## 本票：cand-2110ccdff26c734a

### 识别与问题

类别machine
识别状态blocked 存在阻断问题 — 需人工核对/调整后才能建票
需要确认是
匹配规则

0 条 enabled 规则命中
（检出 profile：-）

### 金额 / 数量 / 重量事实（仅展示，不构成批准）

amount
1000

gross_weight
110

net_weight
100

qty
1

### 业务问题与 required action

代码问题需要动作来源

WEIGHT_ROW_INCOMPLETE
重量行缺少数量或净重：'AUDIT-A-ROW'
请补齐箱单行的数量与净重
- / -

### 原文 / 单元格 / 公式（问题来源，只读）

问题来源文件 / SHA-256定位原值 / 公式 / 缓存

WEIGHT_ROW_INCOMPLETE

重量行缺少数量或净重：'AUDIT-A-ROW'

需：请补齐箱单行的数量与净重

invoice.xlsx

d2b4da41927a0326…

下载原件

workbook Packing list!A3

原值：AUDIT-A-ROW（string）

### 异步模型作业（页面不等待 provider）

该候选还没有模型作业。

成功、失败、取消、拒绝、失效（晚到/旧租约/模式代次变化）都保留在作业事件中；
查看作业列表。

### 模型建议与验证结果（建议不是事实/批准）

该候选没有已登记的模型提案。

### 操作（职责分离，互不替代）

#### 1. 分析 / 重新分析（只提交异步作业；不等于 stage/采用）

分析/重新分析理由（必填，审计）

重新分析（生成新作业；需已有终态作业且无 pending 提案）

规则优先：若当前恰好一条 enabled 规则命中，提交会返回规则命中且零模型调用。
在途作业（0）不会重复提交；有 pending 提案时必须先拒绝或直接 stage，不能并存新 pending。

提交分析

#### 2. 本票 stage（准备冻结映射；仍不是采用）

没有可 stage 的 pending 提案。

#### 3. 采用（只能通过确认建票；本页不提供采用按钮）

确认建票会在同一事务内复核批次/方案/候选/规则/pins/资产清单并原子采用 staged 提案。
前往批次确认页

#### 4. 拒绝模型建议（独立审计动作）

#### 5. 通用规则启用/停用（第三类权限，独立页面）

模型路径绝不自动启用/停用规则；本票采用也不会把模型提案泛化为通用规则。
前往规则审核页

仅绑定本机回环地址 · 出厂默认 dry-run · 2026-11-15T12:42:48Z
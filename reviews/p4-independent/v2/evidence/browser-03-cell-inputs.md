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

任务 task_0b02444c22737d3e91c007fb
· v1 · 状态 READY_TO_SEND · 业务类型 machine
· ai.mode=assisted

返回任务页
该任务模型作业

## 追溯概览

任务/版本task_0b02444c22737d3e91c007fb v1（字段来源 56 条）
批次/票
旧单票路径：无批次/冻结映射/确认快照

确认快照
不适用（旧单票路径）

冻结映射
无冻结映射（旧单票路径或尚未确认）

## 输出产物与固定模板

产物大小/SHA-256模板契约模板哈希

企业物料 上传.xlsx

#4 · v1

29156 bytes

2ac2020c0a311c24269c208a…

machine_materials machine_materials.xlsx · sheet 企业物料

保护行 5 · 数据起始行 6

产物登记 4cdf2f540bd584956410…

当前模板 4cdf2f540bd584956410…

下载产物
追溯首行

SEM发运沟通表 上传.xlsx

#5 · v1

31899 bytes

b44d6ec860eb03e609f39f78…

machine_comm machine_comm.xlsx · sheet Sheet1

保护行 2 · 数据起始行 3

产物登记 89f610be599f1f8581d1…

当前模板 89f610be599f1f8581d1…

下载产物
追溯首行

## 批次离线执行（挂起，未发布）

当前版本没有显式登记的离线运行。已确认批次子任务保持挂起；默认的 run-batch-offline 不写本目录。

## 查询

产物

选择产物

企业物料 上传.xlsx #4

SEM发运沟通表 上传.xlsx #5

单元格
sheet（可选，留空按模板）
从输出单元格追溯

record_key

该版本记录键
FAKE001FAKE002

field（可选，留空列出全部）
从记录/字段追溯

只允许本任务的 artifact / record_key / 已登记离线运行；跨任务或不存在一律 404。
查询只读，不修改任何数据、不执行公式、不调用模型/网络。离线运行追溯会先复核 manifest
与所有保留字节哈希，失败则拒绝读取并显示校验失败原因。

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

artifact企业物料 上传.xlsx

（#4，v1）
下载

位置企业物料!N6 · 列 N → 字段 unit_net_weight
输出值12000
record_keyFAKE001 · row_index=0

### 2. 标准值与采用前后差异

字段unit_net_weight
标准值12000
期望输出12000
与输出比对
一致
输出值与标准值一致

处理期 provenance 原始记录

```
{
  "id": 105,
  "task_id": "task_0b02444c22737d3e91c007fb",
  "version": 1,
  "record_key": "FAKE001",
  "field": "unit_net_weight",
  "source_kind": "computed",
  "mail_id": null,
  "created_at": "2026-11-15T12:39:50Z",
  "row_index": 0,
  "value": "12000",
  "source_ref": {
    "type": "computed",
    "filename": "machine.xlsx",
    "sheet": "PL",
    "cell": "B30",
    "detail": "箱单组净重24000÷数量2",
    "inputs": [
      {
        "name": "net_weight_total",
        "value": "24000",
        "unit": "KG",
        "source": {
          "type": "workbook",
          "filename": "machine.xlsx",
          "sheet": "PL",
          "cell": "S30",
          "row": 30
        }
      },
      {
        "name": "qty",
        "value": "2",
        "unit": "UNITS",
        "source": {
          "type": "workbook",
          "filename": "machine.xlsx",
          "sheet": "PL",
          "cell": "M30",
          "row": 30
        }
      }
    ],
    "operation": {
      "rule": "per_unit_net_weight",
      "version": 1,
      "expression": "net_weight_total / qty",
      "rounding": "template MAX_DP_WEIGHT quantization",
      "qty_semantics": "weight_group_qty"
    }
  }
}
```

### 3. 原始来源（原值 / 公式 / 缓存 / 哈希）

来源类型computed · 箱单组净重24000÷数量2
定位machine.xlsx
· PL
!B30

来源文件

machine.xlsx · 任务输入

ff58e45c34756d0af95be6604b8be2b697a8c5b481d851f158cd31b34bb79444

字节哈希与登记一致

原值None（blank）
公式（非公式单元格）

#### 计算/规范化操作（版本化规则）

```
{
  "rule": "per_unit_net_weight",
  "version": 1,
  "expression": "net_weight_total / qty",
  "rounding": "template MAX_DP_WEIGHT quantization",
  "qty_semantics": "weight_group_qty"
}
```

#### 结构化计算输入（逐项真实来源）

输入值/单位来源文件/哈希单元格原值/公式/缓存状态

net_weight_total
24000 KG
machine.xlsx

ff58e45c34756d0af95b…

哈希一致

原值 24000（number）

ok

qty
2 UNITS
machine.xlsx

ff58e45c34756d0af95b…

哈希一致

原值 2（number）

ok

同记录处理期字段（28）

字段值

dealer_codeUM16

dealer_order9400015379

order0620192963

materialSEMTEST

serial_numberSYN000001A

total_sales_price50000.00

net_weight12000

pinSYNPIN0000001

engineSYNENG001

hs_code8429510000

declaration1|0|合成申报要素|无|无|无|无|无|无

english_nameSEMTEST WHEEL LOADER

product_name装载机

modelSEMTEST

part_codeFAKE001

msoFAKE001

decl_unit台

goods_type成品

enterprise_unit台

legal_ratio1

currencyUSD

cooCHN

material_colFAKE001

so0620192963

machine_price50000

second_ratio12000

unit_net_weight12000

country法国

### 4. 映射 / 规则 / 提案版本

无冻结映射：旧单票处理路径不生成 MappingProposal/规则版本，字段来源由解析器 provenance 直接记录。

### 5. checks（处理期问题与执行核对）

布局指纹dacfba4a89b37f82412f
映射执行复核无（旧路径）

该记录/版本没有 task_issues 记录。

解析布局 checks（3）

```
[
  {
    "detail": "组MSO数2 vs 数量2",
    "record_key": "FAKE001/FAKE002",
    "result": "pass",
    "rule": "MACHINE_WEIGHT_GROUP_QTY"
  },
  {
    "detail": "组合计 净重24000/数量2 vs TOTAL行 净重24000/数量2",
    "record_key": null,
    "result": "pass",
    "rule": "MACHINE_PACKING_TOTAL_ROW"
  },
  {
    "detail": "CI文字NET WEIGHT 24000 vs 箱单净重合计 24000",
    "record_key": null,
    "result": "pass",
    "rule": "MACHINE_CI_TEXT_VS_PL_NET"
  }
]
```

### 6. 审批与适用（人/时间/理由/范围）

旧单票路径：没有批次确认/窄范围审查记录（人工修正见任务页 overrides）。

### 7. 确认快照（可信哈希）

不适用（旧单票路径；没有批次冻结快照）。

### 8. 固定模板契约与版本/哈希

模板machine_materials · machine_materials.xlsx · sheet 企业物料
保护行/数据起始5 / 6
产物登记哈希4cdf2f540bd584956410d135c30b2e9b2a6e7cf21ad0a9f3979873e3c2cee61f
当前模板哈希4cdf2f540bd584956410d135c30b2e9b2a6e7cf21ad0a9f3979873e3c2cee61f
一致
输出列契约A=part_code · B=hs_code · C=product_name · D=declaration · E=decl_unit · G=english_name · H=goods_type · I=enterprise_unit · L=legal_ratio（数值） · M=second_ratio（数值） · N=unit_net_weight（数值） · P=currency · Q=coo · U=model
审计列无新增审计列：上表即固定模板白名单列，追溯信息只存在于数据库/界面。

限制说明：普通 append-only 审计 + 哈希可检出改动，但本机数据库管理员仍可直接改库/改文件，
因此这不是"防管理员篡改"的保证；文件清理/测试数据清空/备份恢复会影响对应环节的可追溯性。

仅绑定本机回环地址 · 出厂默认 dry-run · 2026-11-15T12:42:21Z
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

# 模型作业 job_ff80d25fd87d03858b80abe8

document_understanding · assisted · pending
· suggestion=none · ai.mode=assisted

返回模型作业列表

作业失败/错误：{'type': 'ModelProviderError', 'message': '<script>alert("audit-escape")</script> provider error'}

## 身份与版本（服务端记录）

角色 / 模式document_understanding / assisted（执行模式 assisted，代次 2）
状态pending / none
providerfake / fake-model
prompt / inputprompt_version v1 · input_digest 3c221a2cfacf9a3661d287814f09a4e29fa231a0121950cf3039c71fa2af0e40 · complete=1 · redactions=0
绑定
batch batch_9084473313a8c6228212ab76 · candidate cand-b31579251d6fbbbe · plan plan_d223ffde3c8b6e99a3a249a8 v1

bundle eb_807ffe7304e8bd6fc161f3f9
digest 35b97f576b3091312d53abdc9c867bee719dd6043d9cd5d24588e5a22f36e355

尝试/时限1/3 · run_after 2026-11-14T16:37:20Z · deadline 2026-11-14T16:42:15Z
用量tokens=- · latency=-ms
时间created 2026-11-14T16:37:15Z · started 2026-11-14T16:37:15Z · finished - · updated 2026-11-14T16:37:15Z

租约 token 等能力凭据不在界面展示；内部思考链不采集、不展示。输入/输出在入库前已做秘密脱敏。

## 请求/受保护版本

```
{
  "adapter_version": 2,
  "binding_version": 1,
  "extractor_version": "extractor:1",
  "minimizer_version": 2,
  "model_id": "fake-model",
  "profile_catalog_digest": "8e0cf0a7bfb0a1cf1cb3211cbbd7e42c78526cc0e6f069e4b72412c791bc683e",
  "prompt_version": 1,
  "proposal_schema_version": 1,
  "provider_adapter": "FakeModelProvider",
  "provider_id": "fake",
  "provider_revision": "v1",
  "result_schema_version": 1,
  "validator_version": "validator:2"
}
```

### 证据索引（仅计数）

```
{
  "evidence_ids": 109,
  "region_ids": 2,
  "source_ids": 1,
  "source_shas": 1
}
```

## 输入摘要（已脱敏、可追溯的最小证据）

展开输入 packet

```
{
  "bundle_digest": "35b97f576b3091312d53abdc9c867bee719dd6043d9cd5d24588e5a22f36e355",
  "bundle_id": "eb_807ffe7304e8bd6fc161f3f9",
  "complete": true,
  "content_integrity": {
    "complete": true,
    "definition": "authorized_evidence_cells",
    "redacted_evidence_ids": [],
    "version": 1
  },
  "digest": "abcab174aabc8e524e4dcf223f0d67996340b4d70f135bab610e955cba965816",
  "extractor": {
    "name": "cater.core.evidence",
    "version": 1
  },
  "incomplete_reasons": [],
  "minimizer_version": 2,
  "regions": [
    {
      "cells": [
        {
          "evidence_id": "ev_c405272741a467de1caa1ff9",
          "locator": {
            "cell": "G6",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "INVOICE NO.: SYN-KITINV-001\n\nPRICE EFF DATE: NOV 03, 2026"
        },
        {
          "evidence_id": "ev_061db560a5cdcd897e57e560",
          "locator": {
            "cell": "A10",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "Health Care Kit No"
        },
        {
          "evidence_id": "ev_ba87664f862a8fe7c7ff6b68",
          "locator": {
            "cell": "B10",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "CHN HS Code"
        },
        {
          "evidence_id": "ev_f35ced364cec000fbc5ef4c8",
          "locator": {
            "cell": "C10",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "COO"
        },
        {
          "evidence_id": "ev_63a6675d61c948c6f5ad6f78",
          "locator": {
            "cell": "D10",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "Part Code"
        },
        {
          "evidence_id": "ev_3ca289947099b8e9c473aeca",
          "locator": {
            "cell": "E10",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "Description"
        },
        {
          "evidence_id": "ev_6bc25fbf650146af0e04b54c",
          "locator": {
            "cell": "F10",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "Qty/SET"
        },
        {
          "evidence_id": "ev_b919a0167e2d7ba2999979eb",
          "locator": {
            "cell": "G10",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "SET QTY"
        },
        {
          "evidence_id": "ev_55e5e0186fce9f94a5c915dd",
          "locator": {
            "cell": "H10",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "Qty"
        },
        {
          "evidence_id": "ev_e42475244fb3c9c95bbc88c1",
          "locator": {
            "cell": "I10",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "Unit Price"
        },
        {
          "evidence_id": "ev_f8a452e6c2a1b4b769233d40",
          "locator": {
            "cell": "J10",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "T'Price"
        },
        {
          "evidence_id": "ev_6c408f329895752e1641ac92",
          "locator": {
            "cell": "I11",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "IN USD"
        },
        {
          "evidence_id": "ev_a545825b30202828a41e6961",
          "locator": {
            "cell": "K11",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "单件净重"
        },
        {
          "evidence_id": "ev_24197df05fdaacfb29ec9f62",
          "locator": {
            "cell": "L11",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "总净重"
        },
        {
          "evidence_id": "ev_32702732976b453f937e65a2",
          "locator": {
            "cell": "Q11",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "HS"
        },
        {
          "evidence_id": "ev_96003555dc70b242f9bab6eb",
          "locator": {
            "cell": "R11",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "中文品名"
        },
        {
          "evidence_id": "ev_9f9f8253915ee23030b164d1",
          "locator": {
            "cell": "S11",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "申报要素"
        },
        {
          "evidence_id": "ev_fbd04cb9ba6c324f76de7286",
          "locator": {
            "cell": "A12",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "SYN-KIT-001"
        },
        {
          "evidence_id": "ev_c86ba7cac2e653ea4293e110",
          "locator": {
            "cell": "B12",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "8414809090"
        },
        {
          "evidence_id": "ev_22a6982bd6ec734cbcfa89c7",
          "locator": {
            "cell": "C12",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "US"
        },
        {
          "evidence_id": "ev_d42d9cac93a493e385fb3135",
          "locator": {
            "cell": "D12",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "SYN-P001"
        },
        {
          "evidence_id": "ev_aaa460ba15db9684224e1b1d",
          "locator": {
            "cell": "E12",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "SYN-ALT-DESC SYN-P001"
        },
        {
          "evidence_id": "ev_4283b6af7f5cc91a2df54dfa",
          "locator": {
            "cell": "F12",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 2
        },
        {
          "evidence_id": "ev_89eac89107b1d3266ab438c8",
          "locator": {
            "cell": "G12",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 3
        },
        {
          "evidence_id": "ev_3d368025350c4a425f2e1ee6",
          "locator": {
            "cell": "H12",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 6
        },
        {
          "evidence_id": "ev_26a6612eb46720cbf2e8147b",
          "locator": {
            "cell": "I12",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 10.5
        },
        {
          "evidence_id": "ev_4bf572eac65af32705bffeb6",
          "locator": {
            "cell": "J12",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 63
        },
        {
          "evidence_id": "ev_7f4096f7976580d9f2f9d1aa",
          "locator": {
            "cell": "K12",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 1.5
        },
        {
          "evidence_id": "ev_8da8d5e3b9269f109bf5e488",
          "locator": {
            "cell": "L12",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 9
        },
        {
          "evidence_id": "ev_0ac61bf5043b082a8f18889b",
          "locator": {
            "cell": "Q12",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "8414809090"
        },
        {
          "evidence_id": "ev_225bca6bfb6dfd7fbed6368d",
          "locator": {
            "cell": "R12",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "合成品名一"
        },
        {
          "evidence_id": "ev_bc0e86d6f2203f7564536dc8",
          "locator": {
            "cell": "S12",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "1|0|合成"
        },
        {
          "evidence_id": "ev_e8c23b0fda5975278b9c1cae",
          "locator": {
            "cell": "A13",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "SYN-KIT-001"
        },
        {
          "evidence_id": "ev_9dc71611117330f15af193a0",
          "locator": {
            "cell": "B13",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "8414809090"
        },
        {
          "evidence_id": "ev_d44b814792e7aa382cfb4729",
          "locator": {
            "cell": "C13",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "US"
        },
        {
          "evidence_id": "ev_0033f126e1b817abe2719714",
          "locator": {
            "cell": "D13",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "SYN-P002"
        },
        {
          "evidence_id": "ev_fc8579ad5f8021b6722238c3",
          "locator": {
            "cell": "E13",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "SYN-ALT-DESC SYN-P002"
        },
        {
          "evidence_id": "ev_26afcb610e9f437a7d31be2d",
          "locator": {
            "cell": "F13",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 1
        },
        {
          "evidence_id": "ev_e9ceba6a9830bc264b19ea3a",
          "locator": {
            "cell": "G13",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 3
        },
        {
          "evidence_id": "ev_e39c8c8710d26094d624c5c2",
          "locator": {
            "cell": "H13",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 3
        },
        {
          "evidence_id": "ev_3773fd1ef221967d42cd3523",
          "locator": {
            "cell": "I13",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 4.25
        },
        {
          "evidence_id": "ev_15a1fe5be4720c96a03c0ced",
          "locator": {
            "cell": "J13",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 12.75
        },
        {
          "evidence_id": "ev_4221447febb820b0499590b8",
          "locator": {
            "cell": "K13",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 2
        },
        {
          "evidence_id": "ev_682b7757a1aefbd1073b7809",
          "locator": {
            "cell": "L13",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 6
        },
        {
          "evidence_id": "ev_b6d3fd57c97e62ddf58f6c3d",
          "locator": {
            "cell": "Q13",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "8414809090"
        },
        {
          "evidence_id": "ev_09858c26aff271f48d0ea415",
          "locator": {
            "cell": "R13",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "合成品名二"
        },
        {
          "evidence_id": "ev_6451f45775bdb9e1c53e8df3",
          "locator": {
            "cell": "S13",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "1|0|合成"
        },
        {
          "evidence_id": "ev_972fa87cdd3cc6d0b0bf2648",
          "locator": {
            "cell": "A14",
            "sheet": "Invoice"
          },
          "raw_type": "string",
          "raw_value": "TOTAL AMOUNT (IN WORDS): SAY SYNTHETIC US DOLLARS"
        },
        {
          "evidence_id": "ev_e02a4808cb8305936d357cf3",
          "locator": {
            "cell": "J14",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 75.75
        },
        {
          "evidence_id": "ev_9c0872e17665bd0fcba4e03b",
          "locator": {
            "cell": "L14",
            "sheet": "Invoice"
          },
          "raw_type": "number",
          "raw_value": 15
        }
      ],
      "formula_info": true,
      "kind": "sheet",
      "locator": {
        "sheet": "Invoice"
      },
      "region_id": "reg_c3cc02693f43afee3432a4e2",
      "source_id": "src_47882f4a60c23b98c1d3733f"
    },
    {
      "cells": [
        {
          "evidence_id": "ev_6f663516b70dd7c2e55bf847",
          "locator": {
            "cell": "A8",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "KIT"
        },
        {
          "evidence_id": "ev_f4e6302f58125e3c6c348f6e",
          "locator": {
            "cell": "B8",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "PO"
        },
        {
          "evidence_id": "ev_25db229caef969d6ae0de121",
          "locator": {
            "cell": "C8",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "Order Code"
        },
        {
          "evidence_id": "ev_0ee01b7784b5853782d3410a",
          "locator": {
            "cell": "D8",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "MSO"
        },
        {
          "evidence_id": "ev_3c88435b4584c319cea909d5",
          "locator": {
            "cell": "E8",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "Machine Model"
        },
        {
          "evidence_id": "ev_c8a2dcc1078f75dad8170e3e",
          "locator": {
            "cell": "F8",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "Machine Serial No"
        },
        {
          "evidence_id": "ev_2f0de67a6cd9e038e2d1316e",
          "locator": {
            "cell": "G8",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "QTY"
        },
        {
          "evidence_id": "ev_ef0f9045bb75e5a5bc878523",
          "locator": {
            "cell": "H8",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "Packages"
        },
        {
          "evidence_id": "ev_dfa9c6ff7e1ce672534f4bc1",
          "locator": {
            "cell": "J8",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "Dimension"
        },
        {
          "evidence_id": "ev_b210ca3e67102e740cdbd86d",
          "locator": {
            "cell": "K8",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "Weight"
        },
        {
          "evidence_id": "ev_c6006d9cda56bd6f89618bfa",
          "locator": {
            "cell": "A9",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "SYN-KIT-001"
        },
        {
          "evidence_id": "ev_96352281a6a390d4a0aedc5d",
          "locator": {
            "cell": "B9",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "SYN-PO-0001"
        },
        {
          "evidence_id": "ev_26660d0695bc9c90bf47d755",
          "locator": {
            "cell": "C9",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "SYN-QM-001"
        },
        {
          "evidence_id": "ev_72ef3baeecc87109a3853bb7",
          "locator": {
            "cell": "D9",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "SYNKM1"
        },
        {
          "evidence_id": "ev_4228a00aa9a07dff68246887",
          "locator": {
            "cell": "E9",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "922F"
        },
        {
          "evidence_id": "ev_0f2ebff3f08bd2e6b1e3348a",
          "locator": {
            "cell": "F9",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "SYNKSN0001"
        },
        {
          "evidence_id": "ev_f88c5af7fe18945464b215d8",
          "locator": {
            "cell": "G9",
            "sheet": "Packing list"
          },
          "raw_type": "number",
          "raw_value": 3
        },
        {
          "evidence_id": "ev_5d154bb446c93423ac22063b",
          "locator": {
            "cell": "H9",
            "sheet": "Packing list"
          },
          "raw_type": "number",
          "raw_value": 2
        },
        {
          "evidence_id": "ev_cd1e22ac39f05e1a2c0fa430",
          "locator": {
            "cell": "K9",
            "sheet": "Packing list"
          },
          "raw_type": "number",
          "raw_value": 100
        },
        {
          "evidence_id": "ev_761e539cd9c0ade2d4dc3292",
          "locator": {
            "cell": "A10",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "TARE WEIGHT"
        },
        {
          "evidence_id": "ev_ad27239839c30564a13796f5",
          "locator": {
            "cell": "K10",
            "sheet": "Packing list"
          },
          "raw_type": "number",
          "raw_value": 10
        },
        {
          "evidence_id": "ev_6bd636ade8b34952017fda83",
          "locator": {
            "cell": "A11",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "TOTAL"
        },
        {
          "evidence_id": "ev_5f16419ed130a2b43fefe3ef",
          "locator": {
            "cell": "G11",
            "sheet": "Packing list"
          },
          "raw_type": "number",
          "raw_value": 3
        },
        {
          "evidence_id": "ev_53688130cbb340fb04c8f780",
          "locator": {
            "cell": "H11",
            "sheet": "Packing list"
          },
          "raw_type": "number",
          "raw_value": 2
        },
        {
          "evidence_id": "ev_c1059caf6f35e6c6fa11984a",
          "locator": {
            "cell": "K11",
            "sheet": "Packing list"
          },
          "raw_type": "number",
          "raw_value": 110
        },
        {
          "evidence_id": "ev_aecaa72e0119aa858b43a04e",
          "locator": {
            "cell": "A13",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "Every kit list is as below:"
        },
        {
          "evidence_id": "ev_2429b92e8bf12b33f7705526",
          "locator": {
            "cell": "A14",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "Kit No"
        },
        {
          "evidence_id": "ev_6aa2900d0c5b903dc7c1071d",
          "locator": {
            "cell": "B14",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "Machine Model"
        },
        {
          "evidence_id": "ev_868de5c454753e90c830d4b8",
          "locator": {
            "cell": "C14",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "Event/ part description"
        },
        {
          "evidence_id": "ev_c3166a02c88aab37430c2f47",
          "locator": {
            "cell": "D14",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "CHN HS Code"
        },
        {
          "evidence_id": "ev_1a34b1fcd9c25859c5afdefe",
          "locator": {
            "cell": "E14",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "COO"
        },
        {
          "evidence_id": "ev_4aac0aa00afd7ad5ce800209",
          "locator": {
            "cell": "F14",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "Part Code"
        },
        {
          "evidence_id": "ev_b6182fce59fa6cb6a0340d6c",
          "locator": {
            "cell": "H14",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "QTY/SET"
        },
        {
          "evidence_id": "ev_e5d4c0e1e84357704371aeab",
          "locator": {
            "cell": "I14",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "SET QTY"
        },
        {
          "evidence_id": "ev_f72ac80bd6c826618727017b",
          "locator": {
            "cell": "J14",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "TOTAL QTY"
        },
        {
          "evidence_id": "ev_484ff82c8e06490e4adbfb8b",
          "locator": {
            "cell": "K14",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "NET WEIGHT"
        },
        {
          "evidence_id": "ev_0cedb958e2d908f7b3c3d369",
          "locator": {
            "cell": "A15",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "SYN-KIT-001"
        },
        {
          "evidence_id": "ev_a5222f38f4ef62c28eb6fa41",
          "locator": {
            "cell": "B15",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "922F"
        },
        {
          "evidence_id": "ev_ea4b193bc55513f773e95a14",
          "locator": {
            "cell": "C15",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "Maintenance 500H"
        },
        {
          "evidence_id": "ev_a6574eefd9fb5c8ca191e0c6",
          "locator": {
            "cell": "D15",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "8414809090"
        },
        {
          "evidence_id": "ev_723c567b4b3b15216b72c71f",
          "locator": {
            "cell": "E15",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "US"
        },
        {
          "evidence_id": "ev_a202c5eb28b7e9efac2efb54",
          "locator": {
            "cell": "F15",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "SYN-P001"
        },
        {
          "evidence_id": "ev_0241823a896a1a1af1bfd1fd",
          "locator": {
            "cell": "H15",
            "sheet": "Packing list"
          },
          "raw_type": "number",
          "raw_value": 2
        },
        {
          "evidence_id": "ev_a36ca8d52ee972df3d809561",
          "locator": {
            "cell": "I15",
            "sheet": "Packing list"
          },
          "raw_type": "number",
          "raw_value": 3
        },
        {
          "evidence_id": "ev_192cffa45cadc1033cc60dab",
          "locator": {
            "cell": "J15",
            "sheet": "Packing list"
          },
          "raw_type": "number",
          "raw_value": 6
        },
        {
          "evidence_id": "ev_febabcdcd45e19a834a1213b",
          "locator": {
            "cell": "K15",
            "sheet": "Packing list"
          },
          "raw_type": "number",
          "raw_value": 9
        },
        {
          "evidence_id": "ev_01d8129d4bb9ba33b1b2f408",
          "locator": {
            "cell": "A16",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "SYN-KIT-001"
        },
        {
          "evidence_id": "ev_58446dd855244e093379a75d",
          "locator": {
            "cell": "B16",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "922F"
        },
        {
          "evidence_id": "ev_813541214673ee83ef2bcecf",
          "locator": {
            "cell": "C16",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "Maintenance 500H"
        },
        {
          "evidence_id": "ev_cef4f767dbdaa0f13952ebb2",
          "locator": {
            "cell": "D16",
            "sheet": "Packing list"
          },
          "raw_type": "string",
          "raw_value": "8414809090"
        },
        "…[+9 more]"
      ],
      "formula_info": true,
      "kind": "sheet",
      "locator": {
        "sheet": "Packing list"
      },
      "region_id": "reg_9dbf54f68002b8c4bc0943e8",
      "source_id": "src_47882f4a60c23b98c1d3733f"
    }
  ],
  "scope_exclusion": {
    "definition": "authorized_scope_completeness",
    "excluded_region_ids": [],
    "excluded_source_ids": [],
    "version": 1
  },
  "sources": [
    {
      "filename": "kit.xlsx",
      "media_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      "role": "workbook",
      "sha256": "8d66598a38db8e63ac3eeaa70f1fa3d5d1362a11b49e05ede34375f89bd99fea",
      "source_id": "src_47882f4a60c23b98c1d3733f"
    }
  ],
  "stats": {
    "cells": 109,
    "chars": 792,
    "redactions": 0
  }
}
```

## 输出与建议

无结果记录。

## 作业事件（append-only 审计）

时间动作actor明细

2026-11-14T16:37:15Z
created
browser-audit
明细

```
{
  "role": "document_understanding",
  "mode": "assisted",
  "idempotency_key": "ai:549944fa1d72449e0800727c0e83e53a69b02f93c19c27ff084c89de45041c3b",
  "input_complete": true,
  "redactions": 0,
  "request_versions_digest": "48570fe82ecbb68ea34deae8881060b6415525e532b2f37c80a6c136ba424082"
}
```

2026-11-14T16:37:15Z
created
browser-audit
明细

```
{
  "role": "document_understanding",
  "mode": "assisted",
  "idempotency_key": "ai:93a831b32456511695236d6e7990f604f78dfa1d82883a68d7a37b381b492333",
  "input_complete": true,
  "redactions": 0,
  "request_versions_digest": "48570fe82ecbb68ea34deae8881060b6415525e532b2f37c80a6c136ba424082"
}
```

2026-11-14T16:37:15Z
leased
browser-audit
明细

```
{
  "lease_expires_at": "2026-11-14T16:38:15Z",
  "mode": "assisted",
  "mode_epoch": 2,
  "request_versions_digest": "48570fe82ecbb68ea34deae8881060b6415525e532b2f37c80a6c136ba424082"
}
```

2026-11-14T16:37:15Z
attempt_failed
browser-audit
明细

```
{
  "attempts": 1,
  "run_after": "2026-11-14T16:37:20Z",
  "message": "<script>alert(\"audit-escape\")</script> provider error"
}
```

仅绑定本机回环地址 · 出厂默认 dry-run · 2026-11-14T16:38:13Z
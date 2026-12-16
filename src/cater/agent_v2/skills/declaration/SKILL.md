---
name: 申报处理
summary: 按配件最小字段整理单票申报包。金额只按数量乘单价，每项都附原件坐标。整机另含 MSO、序列号和重量组。
roles:
  - generator
tags:
  - 发票
  - 配件
  - HS
  - 申报包
  - parts declaration workbook evidence
  - machine
  - 整机
---

# 申报处理

## 触发条件

原件取证已经能定位当前资料之后，生成角色提交这一张配件或整机票的申报包。

## 步骤

1. 配件顶层使用 invoice_no、destination、packages、gross_weight、quantity_total、net_total、amount_total、lines，或者 P2 的 items、coverage、summary。除 lines 或 items 外，每个字段都带 value 和 evidence。P1 的 evidence 只含 file_id、sheet、cell、raw，且 file_id 为 f1。P2 的 evidence 是原子列表。
2. 每条配件明细只含 part_code、qty、unit_price、net_weight、coo、hs_code、product_name、spec。同一条明细的单元格必须来自同一来源行，且彼此地址不同。不同明细不能共用来源行。
3. part_code 与 hs_code 必须是 JSON 字符串。HS 只接受单元格里原有的 8 到 13 位数字，不要补位或改写。料号保留前导零。
4. 行金额等于该行数量乘单价。amount_total 或 declared_total 等于各行金额之和。quantity_total 与 net_total 分别等于明细数量与净重之和。件数和数量必须为正。毛重不得小于净重合计。单位只使用 USD 和 kg。
5. 整机另记录 mso、model、serial_number、pin、engine、order 或 SO、total_sales_price，以及 weight_groups。序列号必须同时能回到工作簿和邮件，两处不一致就停。order 和 SO 保留前导零。
6. 目的国和原产国照抄文本或有效业务确认。宿主只识别参考库中的国家原文。格子里是刚果或 Congo 时停止并等待业务确认，不要改写成格子里没有的代码。
7. 整机机型按目的国 scope 选参考。915F 在 BRA 使用巴西变体，其它目的国使用 default，不要把巴西功率写到其它国家。
8. 品名和规格只填写原件里能读到的非空文本。缺失时停止并提问，不要用相近票或配方补齐。
9. 件数和毛重各有自己的来源。没有毛重时，不要用净重代替。
10. coverage 要写明选择的明细区、排除行及原因。漏行、重复行和跨行错引都不能通过。合法拆分或合并必须逐项守恒。
11. 需要计算时只做上述乘法和合计，或已批准的 derived 运算。不要执行单元格里的表达式，也不要调用镜像里没有的库。

## 例外

- 已批准的 Care Kit 差额只适用于本票明确批准的 Care Kit。0.05 USD 可以接受，0.06 USD 必须停下等待确认。这个边界不能套到非 Care Kit 票，即使本票批准集合里出现了 Care Kit 规则也不行。
- 费用分摊、包装换算和 1433 配方不在本申报包内自动套用。
- 单票临时算法只在本票沙箱运行。想让别的票复用时，另交候选。候选里不要写本票原件、真实业务值、联系人、密钥、绝对路径或会话记录。候选在本票交付后仍然只是待审，不能自己批准。

## 自检

- 字段集合与票型一致，坐标不重复，覆盖范围没有漏行或无说明的排除。
- 合计可以按声明的运算重算，并与合计字段的原文一致。Care Kit 只在批准的票上核对 0.05 与 0.06。
- 目的国、原产国、料号、HS、SO 前导零和整机序列号仍是来源原文。915F 使用了当前目的国的 scope。
- 申报包里没有其他票的标识。

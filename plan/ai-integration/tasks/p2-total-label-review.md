# P2 0a66d5b 独立复核：冒号不是任意商品文本的合计授权

2026-11-14。继续 DeepSeek Harness 原 cater-ai-p2 worktree，保留0a66d5b及其父提交，不merge其他树、不push。最新分工覆盖旧任务书的Claude标签。只修本次P2共同边界与必要回归/说明，原凭据/商业数据/固定模板限制不变。

## 已通过的独立证据

协调者用主树已验收 reviews/p2-independent/run_audit.py，显式将被测 REPO 指向原P2树0a66d5b，WORK与结果另存主树ignored runtime；隔离cwd、清理全部CATER_*、不存在CATER_ENV_FILE，**8/8 PASS、exit0**。包括ENV-SENTINEL、POS-1实际台账单价4.39/4.25、NEG-2公开staging拒绝零写入、其余金额/费用/跨票/hold/并发反例。证据 runtime/ai-orchestration/p2-0a66d5b-independent-results.json 与同名前缀.log，仅含合成数据；worker无需读取主树runtime，该事实供记录。

## 新的精确反例（协调者独立复现）

使用 tests/core/test_mapping_total_anchor_authority.py 的 _write_table/_bundle/_proposal/_header，普通parts_invoice_v1、row1四字段按表头映射、after_header stop_at=total，无真实合计：

```text
Part Code       | Qty | Unit Price | Amount
SYN-A           | 2   | 4          | 8
SYN-B           | 3   | 5          | 15
Total: Seal Kit  | 5   | [空]       | 23
```

输入3条商品，输出只有SYN-A/SYN-B两条；validate_mapping blocking=False、failed=[]。料号 Total: Seal Kit 含任意商品文本，本应保留并由缺单价检查阻断，却被 _TOTAL_LABEL_RE 的 `total\s*[:：]\s*.*` 认作“纯合计标签”，随后qty恰等累计而吞行。同形料号 `TOTAL AMOUNT: SEAL KIT` 也复现2条+all pass。

## 续修要求

冒号/全角冒号本身不能把其后任意文本授权成纯合计标签。收紧受控完整标签/已证明的 words 合计前缀，与原总计正常版式保持兼容；不能通过新增另一个含任意尾文本的前缀正则绕过。行首与身份列使用同一判据。任意商品尾文本的TOTAL前缀身份缺qty/price时仍是明细/歧义，保留或显式阻断，不能丢掉让必填错误消失。对于无法区分的形式按既定hold处理，不猜、不扩大全局忽略；不要求识别所有英文金额词。

补上述精确反例、冒号/全角冒号/大小写/空白的关键组合与缺qty/price，保留真正bare TOTAL、TOTAL:空尾、受控量词以及已支持TOTAL AMOUNT (IN WORDS): SAY ...正例和真正旧v2档重放。不要把数学巧合再次作为角色授权。聚焦测试保留真实退出码，pytest经tail管道时不能用tail退出码代替pytest。

交付请附最终commit、定向回归与旧v2 byte相同证据路径，明确环境是否清理全部CATER_*且CATER_ENV_FILE不存在。上轮full core的51项错误请给缺失fixture与失败节点明细，不笼统自证pre-existing；禁止读取/复制主树真实商业fixture。不要在worker为此反复全量重跑；最终主树完整回归由协调者在审核通过后完成。新引入失败表示未完成，提交不等于验收。

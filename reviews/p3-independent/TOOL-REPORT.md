# P3 独立审核门禁工具报告（run_audit.py）

- **任务契约**：`/Users/nz/Downloads/cater/plan/ai-integration/tasks/p3-audit-tool-handoff.md`
- **参考模板（只读）**：主树 `reviews/p2-independent/run_audit.py`
- **交付物**：`reviews/p3-independent/run_audit.py`（严格门禁执行器）+
  本报告 + 两份结果 JSON（`selfcheck-results.json`、
  `results-9b8-business.json`）。仅改 `reviews/p3-independent`，未动
  src/tests/迁移/模板/协调者计划；未 push。
- **历史保留**：`REPORT.md` 与 `evidence/`（verdicts.jsonl、各 case 日志、
  head.txt）为 9b8c576 首轮审核历史，**未改写**；新结果另存新文件。

## 一、工具契约与门禁语义

原 `run_all.sh` 是发现采集器：`grep` 管道忽略子进程失败、缺 VERDICT 也可
summary 退出 0，不能作安全门禁。`run_audit.py` 补齐为严格门禁：

| 维度 | 语义 |
| --- | --- |
| 预期 case 清单 | `BUSINESS_CASES` 定义 11 条（ADV-1A/1B/1C、ADV-2/3/4、COV-1A/1B/2A/2B、PUB-1），每条有判定函数与「预期」文字 |
| 判定级 | 每 case PASS/FINDING/FAIL/ERROR；判定函数只吃观测事实元组，**不调用/不 mock 业务 validator** |
| 子进程纪律 | 崩溃（rc≠0）/超时/坏 JSON/重复 case/跨脚本重复 → 一律 ERROR；缺/未知 case 经清单核对检出；**绝不忽略返回码**（无 shell 管道） |
| 默认回归模式 | 仅全部预期 case PASS 才 exit 0；FINDING 也退出非零（正确信号，不误当通过） |
| `--collect-findings` | 显式 opt-in：PASS/FINDING exit 0，FAIL/ERROR 非零；输出与日志均标注「不可作为回归门禁」 |
| 负例通过标准 | 拒绝必须零 provider 调用+零越权写；已修旁路/竞态必须显式拒绝且无状态污染；**旧漏洞复现 = FINDING/FAIL，绝不因「符合预期」当 PASS**；未知状态=ERROR，不以任何异常当已阻断 |
| 正例保留 | PUB-1 公共链 + COV 防线；注册表/hold/outbox 不变验证在各 case verdict 字段内 |

## 二、自检（默认模式，不重跑 11 条业务）

命令（隔离 cwd、本树 `.venv`，无任何网络包管理器）：

```sh
.venv/bin/python reviews/p3-independent/run_audit.py \
  --output reviews/p3-independent/selfcheck-results.json
```

结果（`selfcheck-results.json`，exit 0）：

- **ENV-SENTINEL PASS**：父进程注入 `CATER_*` 毒值 + case 目录毒 `.env`
  （`CATER_IMAP_PASSWORD=LOCAL_POISON`）下，公共 CLI `ai status` 离线
  rc=0、ai_mode 正常；子进程回显 `['CATER_ENV_FILE']`（仅隔离指针），
  无凭据泄露。
- **MATRIX-CHECK PASS**：18 种观测事实结局全部按预期判定——含
  「泄漏复现=FINDING 高」「旁路复现=FINDING 高」「旁路+建票=FAIL」
  「阻断但已登记=FAIL」「仅隐私排除完成链=PASS」「阻断零登记=PASS」
  「未知=ERROR」等。
- **TOOL-CHECK PASS**：合成注入脚本验证 runner——exit1 无 verdict、
  超时（2s 上限对 60s 睡眠）、坏 JSON、重复 case 全部判 ERROR 不静默；
  缺/重/未知 case 清单核对生效；合法 verdict 脚本不误伤。

## 三、业务 runner 端到端验证（一次性，供修复后复测范式）

```sh
.venv/bin/python reviews/p3-independent/run_audit.py --collect-findings \
  --include-business \
  --output reviews/p3-independent/results-9b8-business.json
```

在**未修复**基线上结果恰为：ADV-1A/1B/2/3/4 → FINDING（历史发现复现，
非 PASS）；ADV-1C 对照、COV-1A/1B/2A/2B、PUB-1 → PASS；collect 模式
exit 0。同一结果在默认回归模式下 exit 非零（FINDING 存在即非全 PASS）。
证明：runner 判定矩阵与历史 REPORT.md 结论一一对应，且不会把发现当通过。

## 四、ADV-2 首版判定语义（按主树 tasks/p3-review1.md 补充）

- `classify_incomplete()` 区分两类 incomplete reason：
  - **授权内证据丢失**（必须阻断采用）：`value_trimmed:*`、
    `cell_truncated:*`、`region_truncated:*`、
    `bundle_coverage_incomplete`、`total_char_budget_exceeded`、
    `cell_budget_exceeded`、`no_authorized_regions` → 链若完成 = FINDING 高。
  - **授权外隐私排除**（不构成不完整、不得据此阻断）：`source_omitted:*`、
    `region_omitted:*`（票域外区域被最小化排除）→ 链完成且 incomplete
    仅含此类 = PASS（区别正确，**不强设 complete**）。
- 阻断形态通过标准：显式业务拒绝（record/stage/confirm 任一处错误）
  且零登记零 staged 产物；「声称拒绝但提案已登记」= FAIL（状态污染）；
  既未完成又无拒绝证据 = ERROR（阻断未证实）。

## 五、被测 checkout 选择与实际执行代码记录

- `--checkout <path>` 选择被测源码/tests builder 所在树（默认本审核资产
  树）；经 `P3_AUDIT_CHECKOUT` 传入各 case 子进程的 harness（其 sys.path
  从该 checkout 的 `src/` 与 `tests/app` 导入，`head()` 记该 checkout
  HEAD）。可用同一工具在修复树副本复测。
- 结果 JSON 的 `describe_code_state()` 记录：**实际执行** checkout、
  checkout HEAD、业务代码最后提交（`git log -1 -- src`）、src 脏状态、
  与首轮基线 `9b8c576` 的逐字节对比、审核资产脏状态、runner 脚本
  sha256_16、动态说明——不只记审核资产树 HEAD。
- 本次记录（`results-9b8-business.json`）：checkout=本审核树，
  HEAD=`eb02f9f`，业务代码提交 `acb42b2` 与基线 9b8c576 逐字节一致，
  runner sha256 前缀 `5707a8ef41114db9`。
- `--output` 可配：修复后结果写新路径，不覆盖 `evidence/` 历史。

## 六、环境纪律（不变）

全部 `CATER_*` 清理、`CATER_ENV_FILE` 指向 case 独有不存在文件、
隔离 tmp cwd、FakeModelProvider/Simulator/合成 config-runtime、日志结果
只含合成材料（哨兵串、假发票号）；无 uv/网络包管理器（直接
`.venv/bin/python`，Python 3.13.5）；无真实模型/邮箱/网络。

## 七、修复后复测指引（交协调者）

```sh
# 用任一已装依赖的 Python 3.13 解释器（如审核树 .venv/bin/python）；
# --checkout 指向修复树副本（如 /path/to/cater-ai-p3-fixed）：
python reviews/p3-independent/run_audit.py \
  --checkout /path/to/cater-ai-p3-fixed \
  --include-business \
  --output reviews/p3-independent/results-fixed-<date>.json
# 回归门禁判定（exit 0 = 全预期 PASS）：
python reviews/p3-independent/run_audit.py --checkout ... --include-business
# 采集已知未修项（若有遗留）：
python reviews/p3-independent/run_audit.py --checkout ... --include-business \
  --collect-findings --output .../results-collect.json
```

## 八、结论声明

- 工具自检全部通过；runner 判定与 9b8 历史结论一致。
- **P3 业务结论仍未通过**：基线上 ADV-1A/1B/2/3/4 五条发现未修复
  （FINDING 复现）；修复归原实现者，本审核不修业务代码。
- 9b8c576 的 REPORT.md/evidence 保留为历史；本报告不将其改写为修复后
  PASS。

# P2 审核记录（已验收集成）

## 最新结论：2026-11-14 E.4后续修复验收通过

最终source6704871，五个未集成checkpoint依序cherry-pick到main：2c3f27e→a82ac1b，4179a04→186a4e2，5b3b3ed→d063059，0a66d5b→da34d56，6704871→2e51699。独立复核三种冒号商品身份均保留并阻断；bare TOTAL:及已支持words合计仍通过；两套旧v2源/块共四文件与修复前主树归档逐字节一致。保留原校验器版本2及合法旧档重放，未知/歧义格式继续阻断。

主树2e51699完整tests：**1190 passed、3 skipped、exit0，97.53s**；3跳过均缺pwsh。运行从独立/tmp cwd、移除所有继承CATER_*、显式PYTHONPATH=main/src，不加载主树.env；dotenv发现测试仅在自己的临时cwd建合成env。先前worker缺商业fixture的51项在主树未出现，没有删测试/跳过新失败。证据ignored runtime/ai-orchestration/p2-2e51699-main-full-tests.log。

主树公开CLI合成8例独立门禁也**8/8 PASS、exit0**：含环境哨兵、POS-1实际单价4.39/4.25、原NEG-2 staging拒绝零写入、金额差/费用/跨候选/hold/并发反例；证据ignored runtime/ai-orchestration/p2-2e51699-main-results.json及main-audit.log。原0a66d5b的8PASS与后续冒号反例历史均保留，不改写原报告。

P2 Task task_41529181a99d / ctx_46fee4c0f357已交付且验收；精确owned DSH终端term_90a696ff-3be2-4014-b93c-f74ad3a3bcb1已关闭，CLI回执ptyKilled=true（37b0256b-b94c-4752-a50b-0968f65e7adb）。worktree及commits保留，uv.lock仍未跟踪，未自动提交/删除。无push、无真实provider/邮件外发。本结论只验收P2修复；P3及真实四票/上传验收仍未完成。

## 2026-11-14 E.4后续复核：0a66d5b仍未验收

协调者在0a66d5b工作树独立运行已验收公开CLI审计，8/8 PASS、exit0，源/环境/结果证据保存于主树ignored runtime/ai-orchestration/p2-0a66d5b-independent-results.json。不是主树集成验收。代码复核另发现 _TOTAL_LABEL_RE 对冒号后任意文本授予合计身份；独立合成普通四列表：SYN-A/2/4/8，SYN-B/3/5/15，Total: Seal Kit/5/空/23，无真实合计，仍3→2且validation全pass。TOTAL AMOUNT: SEAL KIT也复现。缺单价商品不能因冒号而改成合计；不集成，原DeepSeek树继续 tasks/p2-total-label-review.md。此前P2已验收基线与末端防线历史保持，下文原结论不代表后续补丁已验收。

## 当前结论：2026-11-13 通过

source 1cdea1c（代码479eb2c），主树集成终点55dc5f0；15个源checkpoint依序cherry-pick，保留全部返工历史。协调者独立定向77 passed/2.73s；另公开合成链复现override=999现为waiting_input、0 artifacts且无Excel，allocated公开链ready、H6=11.50/H7=5.58、I6/I7留空、fee=10、舍入差−0.01、effective_checks全pass，原AST实际零分母现被阻断。

主树完整tests从/tmp运行、全部CATER_*移除、不加载真实.env：**1138 passed, 3 skipped/96.75s**。3项跳过均缺pwsh，无新失败；证据在忽略的runtime/ai-orchestration/p2-main-full-tests.txt。工作树缺商业夹具造成的51项基线在主树完整回归中不存在，未通过删测试或跳过新失败验收。只做离线测试，无真实模型/邮件外发，无push。

验收覆盖规则版本/条件、服务端stage及原子确认、精确残留审批、可信摘要重放、实际映射字段进入输出、最终生效值业务核对、物理行保留、受限公式三层证明与受控费用角色、CLI/Web最小操作闭环。局限明确：kit费用原值列使用profile声明的连续结构并逐行证明，不支持的布局继续阻断；不是任意格式自动兼容，泛用exclusions仍未获自动放行权限。未发布P2旧stage因语义/adapter pin变化须重stage，旧单票v1路径保留。真实四票验收、模型Gate A和用户目标系统上传仍未完成，不能声称生产验收。

P3可以从此已审核主树继续离线/fake工作；另派独立Claude E.4复审，发现实质缺陷仍重开审核，不用本结论替代后续证据。

### E.4 后续发现（不撤销已有末端质量防线）

独立审核db9447f在base30f669e完成1个公开CLI正例和6个负例；发现NEG-2：伪TOTAL末行（有效新料号、描述TOTAL开头、数量非数字）被staging吞掉，3行变2条、checks全pass；预览/确认仍阻断，未发现错误交付。协调者用独立纯合成调用再次复现2条记录+all pass。决定修复前置验证保真度，任务tasks/p2-total-audit-fix.md交原P2树Claude；P3离线接口/队列可并行，不能继续沿用“零缺陷”描述。

独立审核资产本身待运行脚本环境隔离及修复后验收分支补强后再集成，历史报告/结果必须保留base与发现事实，不把修复后的PASS冒充原版结果。

E.4工具8146ec9/be04c79的环境隔离已由协调者独立ENV-SENTINEL验证通过。二次代码复核发现NEG-2吞行分支可能将真实错误交付降为FINDING，以及硬编码“代码未变”的运行说明、FINDING默认exit0与probe未在污染期间执行等工具问题，已要求tasks/e4-audit-hardening2.md补齐。业务修复继续由原P2树负责；审核工具尚未集成，未用此退出码替代安全回归门禁。

bd4054d已修上述工具问题，但矩阵将not exec_ready直接视为业务阻断，未知状态2条→FINDING/3条→PASS；协调者独立调用复现，已要求显式区分有效业务拒绝与未执行/CLI异常/坏报告，再验收工具，要求追加在同任务书。未因此重新运行主树完整回归或宣称缺陷已修。

E.4工具最终c0eda2f通过代码复核与独立selfcheck；5个源提交已集成至主树bda6e4c，主树从/tmp运行环境哨兵PASS、矩阵16/16、exit0，证据runtime/ai-orchestration/e4-tool-main-selfcheck.json。此前未知2/3条状态现在FAIL；错误交付优先FAIL，默认门禁仅全PASS退出0，结果版本动态记录。该结论只验收审核工具；原NEG-2业务发现仍未修复/复测，不以selfcheck代替完整8例或业务回归。审计历史report/results均保留。

P2返工2c3f27e修复原NEG-2，但协调者独立复现数值料号9+TOTAL描述+非法qty，以及Total Seal Kit料号+qty9+缺price，两者仍3行变2且全pass；不验收、不集成。具体反例与禁止任意跨列数字凑和的判据要求已追加同任务书。已在旧main生成两套纯合成v2冻结块/原始源/adapter结果（runtime/ai-orchestration/legacy-v2-synthetic-xvxfj7fb）供P2/P3做真正旧块兼容验证，明确不含商业/凭据。

4179a04交付报告称旧档兼容一致，但代码用所有数值列a*b≈c自动推断金额锚；协调者独立构造Factor=1与Price Copy，使Unit Price列获聚合权，末行TOTAL/非法qty/单价累计值仍被吞、checks全pass。继续不验收、不集成，精确六列表格与删除数值拟合、改受控语义锚的具体要求已追加p2-total-audit-fix.md。尚未执行主树完整8例/回归，因为补丁仍有独立阻断反例。

## 初审：未通过

源8999e88+1643f97，42个新增测试。未改主树、未集成。协调者在临时合成服务独立复现：缺少规则必需条件仍match1；parts mapping可stage进machine候选；伪造单条pass checks能adopt proposal；篡改资产后残留审批仍写新plan；常数最终价和任意显式fee可启用要求公式证明的allocated profile。代码审核还发现验证mapping记录未驱动实际输出、无标题公式布局无法识别、confirm原始块输入未绑定stage及CLI/Web确认闭环缺失。完整要求见tasks/p2-review1.md。

## 2026-11-13 二审：仍未通过

已审核返工 checkpoint 080d1b3/4777d58/843b852/4817cda/5cc63af；未集成 main。确认记录开始实际驱动输出、CLI/Web 有公开接线，但发现输出质量阻断：映射覆盖发生在旧业务核对后，错误正例把行金额当单价仍 ready 并写入实际台账。协调者独立运行该测试 1 passed，说明测试目前接受错误业务值，不能证明质量。

公式 locator 另独立复现固定两组抽样可被非等价公式通过、行 15 引用行 16 整链仍完整匹配；科学计数法字面量在界限检查前构造 Fraction，需限制解析资源。实际消费还按 part_code 建字典，违背 P1 row_keyed 对重复料号物理行的保留约定。详细反例、修复范围和验收见 tasks/p2-review2.md。继续 Claude 原树返工，P3 不启动，无需用户介入商业决策。

## 三审：fb92fa6 尚未通过

worker 交付 e52584b/e3e4c13/fb92fa6，报告 app579 passed/7 skipped、core 缺商业夹具 51 项与基线一致；已修复前轮抽样/跨行、字面量资源、覆盖后核对与物理行消费。协调者发现最终 override 仍在生效核对之后：完整合成公开链修改单价为999，ready、effective_checks 全 pass，实际台账 H6=999；原始 AST 的实际零分母也可被有理恒等判等放过。上述均已独立复现。

worker 主动报告 allocated 费用行被 ROW_COVERAGE 阻断，协调者独立复现。决定按版本化受控 kit 业务角色核算费用，保留覆盖/金额/fee-once/来源审计；不授权通用忽略/任意 exclusions。完整返工与 public e2e 验收要求见 tasks/p2-review3.md。主树仍只含已验收 P1/E 与计划；P2 不集成，P3 不启动，无需用户介入。

### 三审交付 0297c0e 复核

8203b95/f42597f/0297c0e 已交付。协调者从 /tmp 清除全部 CATER_* 后独立运行四组定向测试（final_formula、mapped_execution_checks、mapping_fee_role、mapping_freeze）：70 passed/2.49s；A/B 修复与 allocated 公开正例已覆盖。仍未验收：8cc25a2 约定的价格策略 pin、费用恰好1、完整 profile 定义摘要与资产ID/hash费用绑定尚未落实；费用业务列仍沿用映射最终 O 单价解释，测试为绕过限制删掉原费用行 I 单价，必须恢复原 I 非空结构并按原/最终两套语义验证，不能删源值迁就实现。

当前原生 follow-up ctx_5b17a85ad82c 正在继续 8cc25a2 契约；上述具体差距已通过 mailbox 反馈，不另开实现树，不合入 P2、不启动 P3。

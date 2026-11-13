# E.4 审核工具二次补强（仅 reviews/p2-independent）

8146ec9环境隔离改动方向通过，be04c79报告保留历史发现的方式正确；协调者独立运行ENV-SENTINEL已通过。原P2业务修复和P3开发仍独立进行，你不修改src/tests业务代码。合入前还须修正工具本身的判定与版本记录，checkpoint commit、不push。

1. `case_neg2` 当前 `swallowed and coverage_clean` 分支不检查confirm/exec/no_delivery就固定写FINDING“末端仍拦截”。如果未来下游也放行且已生成文件，仍会被这个分支隐藏成中等发现。必须先判定错误交付/未阻断为高严重FAIL，再允许“确实被下游拦住且无交付”记FINDING；3条记录但非法qty被交付同样FAIL。新增小规模可控结局判定测试/检查，明确2条+文件存在、2条+执行ready、2条+确认阻断无文件、stage拒绝零写、3条+阻断无文件分别结果，不能通过mock业务validator来制造业务正例。
2. `main.run_note` 不能永久硬编码“src自30f669e未变/NEG-2为历史发现”。修复合入后的新代码结果必须记录实际checkout HEAD、src代码提交/内容状态、审核资产版本（和必要未提交状态/脚本摘要），比较实际代码后动态说明，不能冒称git diff为空。先前30f669e的报告与结果继续按历史保存，不静默改成修复后PASS；新结果有明确版本，可支持输出到指定文件以便保留原档。
3. 审核的退出码区分“所有安全回归通过”和“成功采集了已知发现”：默认安全回归只在全部case为PASS时exit0；FINDING/FAIL/ERROR应非零。如保留发现采集模式，显式opt-in且在输出/报告标明不能作为回归门禁。旧基线NEG-2存在时非零是正确发现，不表示工具实现失败，按任务交付说明如实报告；不要改原结果为PASS凑退出码。
4. ENV哨兵第二个裸Python probe也应在父环境仍被合成毒值污染期间运行，确保两项证明都测的是继承污染（当前probe在finally恢复环境后运行）。继续只记录合成值或安全键名，不回显任何真实环境值。

不要求重跑8个慢CLI案例来证明纯元数据修改；必要的哨兵和判定矩阵通过即可，保留上次完整审核证据。协调者待业务修复合入后再在主树跑完整8例，验证NEG-2真正PASS与默认exit0。交付所有相关提交（含8146ec9，不能只报be04c79漏代码提交）、测试证据及已知发现状态。

## bd4054d复核的最后缺口

错误交付优先级、动态元数据、退出码、哨兵窗口均已按要求修正。但`blocked = confirm_blocked or not exec_ready`把**未知/未执行/异常退出**当成已证明的业务阻断，使“未知状态→FAIL”的代码分支永远不可达。协调者直接调用独立复现：rejected=False、confirm_blocked=False、exec_ready=False、delivery_exists=False时，record_count=2返回FINDING、=3返回PASS。

请引入显式执行观测状态（或exec_blocked实证参数，默认False），只有明确业务拒绝/有效非ready响应及其问题证据才证明blocked；超时、CLI非零但报告缺失/JSON损坏、未执行、未知状态为ERROR或FAIL，不能以`not ready`代替已验证阻断。case_neg2把实际执行事实传入矩阵，补2/3条记录未知状态均FAIL、有效执行waiting_input且无文件才允许FINDING/PASS；确认明确拒绝/实际交付/ready的原断言保留。不重跑慢全套，只补判定/解析小检查与selfcheck、commit回报。业务代码仍不改。

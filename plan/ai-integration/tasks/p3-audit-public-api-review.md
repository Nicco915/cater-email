# P3审计实际修复树适配：公开ID绑定API与合法票域证据

2026-11-14。DeepSeek继续原cater-ai-p3-audit树4d0eb81，**只改reviews/p3-independent/**，commit/no push，不改业务代码/测试/迁移/模板/主树计划。新Task/Dispatch续修，不用已完成ctx_595d7b56f9c7。

## 实际门禁回报（非临时修复副本）

协调者使用v4工具对干净实际P3 2925cef运行--include-business，exit1：自检4组PASS、ADV-1C/2/3/COV-1A/PUB-1 PASS；ADV-4 FINDING高（stage后独立decide仍adopted且任务0），已交P3实现者修；ADV-1A/1B因bundle旧参数抛TypeError判ERROR；cov01脚本同样旧API调用崩溃rc1，缺COV-1B/2A/2B。原始事实必须保留，不将其改写为PASS。

## 明确的接口裁决（协调者架构审核）

接受目前应用绑定公共接口仅收batch_id/plan_id/candidate_key/actor等ID，**不接受客户端bundle/allowed_source_ids/allowed_region_ids/plan指纹**。这是原任务已要求的服务端票域权威；允许删除旧开发期原型签名，本轮无已发布生产模型接口兼容承诺，不恢复有漏洞的客户端作用域注入入口。此裁决只针对这个明确接口，不是把所有TypeError/API删除视为修复。

ADV-1A需要单独、严格证明“旧注入面已移除且新接口安全可用”：核对被测checkout公共方法实际签名/允许参数（不能存在任意kwargs重新接纳bundle）；记录真正不接受的旧参数/实际TypeError事实，**不把该异常归为业务拒绝**；运行正常支持接口得到服务端源/region范围的packet/provider事实，越票哨兵未进入，零越权状态/采用，并证明支持路径正常可用。定义独立结构边界结果/schema分支；仅TypeError、签名查错方法、缺正例/源范围/写计数、实际API失效、偷偷接纳旧输入，都不得PASS。保留原四假PASS与类型/未知异常ERROR矩阵，不全局白名单TypeError。

ADV-1B要覆盖真正deny-all语义：公共接口的服务端派生票域为空时受控ModelJobError+零job/provider/提案/任务；不再将“旧bundle参数TypeError”冒充空集合校验。底层minimize显式empty region集的deny-all检查可保留独立层级，但不能用底层结果替代应用公共入口证据。构造明确的合成服务端空域/未知归属状态，权限来源与前后计数须可复核；不要靠模型/调用者空参数暗示已确认范围。

## COV脚本接回支持接口

COV-1B/2A/2B调用当前public ID绑定submit/route，bundle与scope由真实服务端当前plan/candidate推导。同文件双sheet跨票的许可必须来自真实导入/已实现的受控服务端计划机制；不能把caller随手改的candidate副本或传入白名单当已授权服务端事实。若测试必须seed合成持久plan，明确这是测试fixture中的服务端权威seed并展示来源范围，不mock验证器或生产授权算法、不伪造PASS。

保留COV-1A底层source-region配对与COV-2 refs/link/exclusion完整闭包的独立覆盖；实现已修了complete闭包时更新旧注释与预期，不能坚持旧不对称是假设。错误类/结构观察、子进程退出码、manifest缺项/重复/未知case和类型检查仍严。最好使各case故障可诊断而不吞其他case，至少保留非零/缺case ERROR。

## 交付

更新judges+观察器+矩阵+报告，保存实际2925cef完整门禁结果到新文件。ADV-4仍FINDING应保持非零，可作为诚实发现交付；工具要求交付不是把全部业务染绿。若P3新commit已交付，另对精确新HEAD跑门禁并清楚记录，不能跑正在修改的dirty源码。禁止复制其他树代码/改其文件；只读合成源码/fixtures允许，无商业/.env/真实网络。自检/必要小检查先跑，最终证据script digest与实际代码同步，避免提交证据后再不必要改代码导致循环更新。

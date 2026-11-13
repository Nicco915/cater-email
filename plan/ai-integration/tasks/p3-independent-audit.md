# P3 独立审核：票域、数据留存与确认权威（白天 Claude）

独立Orca worktree，固定审核未合入P3提交9b8c576。你是reviewer，不是原实现者；只允许新增 `reviews/p3-independent/` 的纯合成脚本/报告，不改src、迁移、模板、现有tests/评测资产或协调者计划，不push、不启动子agent。用户授权独立worker监督与审核，本轮全部Claude。

政策与最新发现请只读主树绝对路径 `/Users/nz/Downloads/cater/plan/ai-integration/contracts.md`、`p3-contract-review.md`、`tasks/p3-review1.md`。主树代码尚未集成P3；你的checkout含固定待审核实现。P3修复在原cater-ai-p3树独立进行，不私下合并其新提交，本次报告注明审核base。

协调者已实证off参数绕过、pending job伪validated可采用、旧now超时通过、坏源UnboundLocalError，并要求原worker修复。你重点寻找**未被这些直接复现覆盖**的票域/留存/提案确认链缺陷：同文件异region/跨资产sheet笛卡尔积、直接evidence/question/link引用绕范围、批次绑定submit接受调用者bundle/allowed_ids造成provider前泄漏、裁剪/脱敏导致闭包不全仍标完整、metadata/坏响应/异常日志泄漏、stage/confirm的job/模式/版本绑定与并发竞态、immutable stage漂移。至少3个独立对抗例与1个合法公共链正例；输出实际API/CLI可达条件、预期/实际、严重程度与零越权写/无交付证明。无发现也明确覆盖/限制，不能靠测试数量或两个模型意见一致宣称正确。

不允许读取/复制主树.env/keychain/商业input/runtime、不使用任何真实模型/邮箱网络。AppService仅FakeModelProvider、Simulator与临时合成config/runtime，全部CATER_*清理且CATER_ENV_FILE明确指向不存在合成env，cwd在tmp或隔离case。可以读本树tests合成builder作脚手架，预期自己推导，不mock业务validator制造ready。新增审核脚本先处理工具错误与业务拒绝的区别，发现不能当PASS，输出带真实HEAD/代码与脚本摘要；临时材料不提交。

发现阻断问题通过status/ask及时报协调者，不自行修复业务代码、不要求原worker私下改；最后commit拥有的报告/脚本、报告hash与可重放证据并worker_done停止。P4和真实Gate A不在本任务范围。

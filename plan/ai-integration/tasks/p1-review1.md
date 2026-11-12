# P1协调者审核返工1（Claude，原独立worktree）

原P1交付05678a4暂不集成。继续在/Users/nz/orca/workspaces/cater/cater-ai-p1、Nicco915/cater-ai-p1修复，保持原P1文件所有权，不改主checkout/模板/生产状态/旧parts override，不启动P2。用户授权worktree内commit；不push。最终新提交hash和精确验证证据。不要pull主树来取本任务书，派发正文是完整任务。

协调者已独立在该树PYTHONPATH=src:tests/core，通过test_mapping_validation的_write_invoice/_proposal构造临时合成数据（两行SYN-A/SYN-B，8/9行）复现：

A. missing_qty: 第二行qty=None，validate_mapping.blocking=False，build_standard_records返回该行但无qty。nan_qty: 第二行qty字符串NaN，blocking=False且输出value=NaN。FIELD_TYPES只检查整列至少有一个值；逐行必填和finite/bounds校验必须在正式入口执行，含Infinity/-Infinity/极端指数/bool/无意义字符串等，统一结构化拒绝，不让InvalidOperation/Overflow泄漏。标量广播和每行必填分别处理，不用blank跳过。
B. 合法p得到v后，bad=deepcopy(p); bad[bundle_digest]=0*64；build_standard_records(bundle,bad,validation=v)仍ADAPTED2。调用者传的ValidationResult不能是审批凭据，必须对实际bundle+proposal重新校验，或安全地绑定完整规范化digest并不可伪造，空checks/跨bundle/改映射同proposal_id/改值后复用等均拒绝。单纯比较proposal_id不够；最简单可总是复核并把validation参数作为非权威提示。
C. 所有field_mappings.rows裁成first=last=9，ROW_COVERAGE pass且仅输出1行，首行8静默消失。覆盖检查first来自模型选择，不能以模型裁剪范围证明完整。需要独立可信明细边界/全区域解释；不能解决时阻断，不猜测删行。不要只补这一行特例，覆盖头/尾/多业务区域和TOTAL边界。另engine只看touched regions的truncated，不看bundle.coverage.complete，所以max_sheets截断等全局incomplete可被绕开，必须fail closed。
D. extract_workbook(...WorkbookLimits(max_cell_text=4))截断单元格但coverage.complete=True；extract_mail_text('Long field value truncated',MailLimits(max_cell_text=4))输出Long却complete=True。所有文本/单元格/表数量/行数量/嵌套内容等截断均有明确incomplete与可重放原始定位，不能将截断字符串当完整值。当前纯文本做空白归一化仍叫raw_value；应保留原值、另存规范值/派生展示。HTML的total cell count未实际用count限制，每行col_idx代替总数；必须覆盖多行超限并限制解析工作量。

代码审核另有必须处理的边界：
E. adapter.by_field_row只按row索引，跨sheet/region同row可拼错记录。所有字段需按完整物理行身份或显式身份关联结合；identity_links当前set相等不执行真实join、无法处理两表相同ID但顺序相反/重复数量不同。跨区域字段应有确定一对一join或拒绝，不能默认按相同行号。稳定行ID需source+region+row，显示record_key不能发生料号本身含#rowN导致碰撞。
F. load_bundle文档宣称严格但只重算digest，不复核source/region/evidence派生ID、重复ID/重复坐标、布尔版本/类型、coverage状态一致等；dict和dataclass路径差异允许可变对象绕过。结构校验必须一致，错误结构返回确定拒绝，不靠bool(str)接收假的完整性。hash只证明内容一致性，不是自我签名或事实认证，文档准确区分；原文件/可信manifest的绑定由应用快照保留。
G. profile无/多/不支持params及unresolved_questions等不得形成假已完成标准记录。按明确契约区分建议可展示和可执行资格，profile版本和参数受控，不能任取第一个。审查candidate范围必须由可信调用方限制，模型自己扩source_ids不是授权；可新增向后兼容trusted scope输入并在应用接线前明确必需边界。

HTML/正文还需检查：裸body文本、嵌套格式、合并表头rowspan/colspan、无效跨度、引用历史等不应无提示丢证据或错误定位。若首版不支持，应显式标记不完整/不支持并阻断依赖，不宣称完整；相关原文仍归档可追查。用实际反例测试，不只生成自证伪数据。

请优先修A-D，再解决E-G与相关证据契约；新增有意义的反例测试。保持已有72项及自包含相关回归。独立树缺少商业fixture已知，无需反复跑必失败全套；最终协调者主机验证。若某项需改变设计请尽早ask，不能延期到P2掩盖基础缺口。修复后commit并worker_done精确报告限制/测试/哈希，不开始P2。

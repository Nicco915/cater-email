# P0 实验单

模型服务固定 DeepSeek API。按 Claude Agent SDK、OpenAI Agents SDK、现有轻量执行器的顺序评估。先验证通用调用，再对可行候选验证隔离与恢复。生产只维护一个已选适配器。SDK 的最终选择和版本尚未确定。

## 统一探针

建议接口为 create_session、resume_session、execute、suspend、get_usage、terminate。每次传入票、角色、输入版本、会话标识、工具权限、预算和本次消息，返回结构化结果、终止原因、工具调用事件和实际用量。CATER 保存业务检查点与会话对应关系。

1. 固定同一模型、提示、参数、合成原件与预算。记录 Python、SDK、传输协议、模型和思考模式。先用受控模拟工具验证调用，隔离环境验证通过后才执行生成的代码。
2. 用两票同名文件，生成与审核各建独立会话。要求读取、编写脚本、看到计算错误后改正并提交结构化数据。记录每轮工具 ID、参数、结果、耗时和可见文件。
3. 在业务挂起、工具完成后及模型请求中断时分别重启执行器。指定 ID 恢复，模拟收到迟到回复。检查无串票、无重放外部操作、待答零调用、上下文与预算连续。
4. 验证无自主网络、无密钥暴露、无额外遥测出站，检查工具参数、中文、长消息、上下文压缩和错误分类。对选用的思考模式验证多轮工具调用字段传递。
5. 在相同样本上比较任务成功、漏检、调用量、实际输入输出 Token、缓存计量、成本、耗时和部署依赖。先判硬条件，再按维护成本和性能选型。

## 决策门槛

跨票或跨角色泄露、无法隔离生成代码、会话无法可靠恢复、无法记录用量或超限后继续调用，任一项失败均不可进入生产。允许由宿主补足 SDK 能力，需展示通过探针后的证据。所有候选都失败时记录具体阻塞与最小替代方案，暂停后续集成。

提交评估报告时逐候选填写版本、探针命令、各检查结果、成本明细、限制、选择理由和 P1 工期修订。仅配置本地凭据名称，不记录密钥值。

参考 [DeepSeek Anthropic 兼容接口](https://api-docs.deepseek.com/guides/anthropic_api/)、[思考模式](https://api-docs.deepseek.com/guides/thinking_mode/)、[Claude 会话](https://code.claude.com/docs/en/agent-sdk/sessions)、[Python SDK](https://code.claude.com/docs/en/agent-sdk/python)、[OpenAI Agents SDK 模型适配](https://openai.github.io/openai-agents-python/models/)。接入时重新核对版本和实际行为。

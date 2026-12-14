# CATER Lite 票内续聊与自动归档 Windows 实机验收结果

## 版本
- Git 基线 SHA：`602b50308b814ce5777eb3d52a110b134c320ea6`（`origin/feature/ticket-conversation-archive`，已核实包含修复基线 `f579843`；本轮在隔离检出内修复了 4 个实测缺陷，见下，未合并 `main`、未部署生产）
- 独立检出：`D:\project\cater-lite-feature-acceptance`（detached worktree）
- 操作系统：Windows 11 Pro 10.0.26300
- Python：3.13.0（MSC v.1941 64 bit，复用 `D:\project\cater\.venv`）
- 模块加载路径：`D:\project\cater-lite-feature-acceptance\src\cater\lite\agent.py`（已验证）

## 环境
- 本轮测试任务根：`D:\project\cater-lite-feature-acceptance\runtime\windows-acceptance\ticket-conversation-20261211-143634`
- 报告目录：`D:\project\cater-lite-feature-acceptance\runtime\windows-acceptance\reports\ticket-conversation-20261211-143634`
- 看板：`http://127.0.0.1:8781/`（回环，验收结束后已关闭）
- 生产守护处理：验收前 `CATER-Lite-Intake`（PID 10200，`runtime\production-intake`）正在运行。经用户确认，于 `2026-12-11T06:39Z` 暂停生产守护以复用唯一监控邮箱与飞书群；验收结束后已重新启动并恢复 `Running`。生产看板（8780）全程未动。
- 本轮配置：`test.toml`（无 BOM UTF-8；`[allowlist] mode="test"`，白名单仅 `nikozhong1995@outlook.com`；`[sending]` 默认 `enabled=false, dry_run=true`，仅在 A10 邮件投递窗口经用户明确授权临时开启并在投递完成后立即恢复关闭）。`CATER_ENV_FILE` 指向本轮独立 `test.env`。
- 初始水位：`feishu-cursor.json` `last_time=1796971197`；`mail-state.json` `INBOX last_uid=1793927391`；首轮三路 `feishu=ok mail=ok local=ok`。
- 凭据检查：全程未回显任何密钥，未向 Git 提交凭据或运行目录。

## 验收中发现并修复的问题（均在隔离检出，附回归测试）
1. **后台 collector 接线 Bug（`scripts/lite-daemon.py`）**
   - 现象：`collect_once = default_collect_once(root, state["since"])` 把返回的元组当成函数赋给 `collect_once`，导致后台线程每 10s 报 `TypeError: 'tuple' object is not callable`，慢票期间无法独立收取答复。
   - 修复：`default_collect_once` 校验凭据后返回零参数闭包 `collect()`；新增 3 项测试（`test_default_collect_once_returns_callable`、`test_default_collect_once_disabled_without_credentials`、`test_run_wires_default_collector_and_records_heartbeat`）。修复后心跳每 10s 稳定输出 `messages=N staged=M`。
2. **整机目的国未映射校验缺失 + 答复解析未规范化（`src/cater/core/transform.py`、`src/cater/lite/cli.py`）**
   - 现象：`t2` 答错别字「哈萨尔斯坦」命中零模型配方后直接出表 `ready`（`V3` 写入原文）；更正「更正：目的国为哈萨克斯坦」剥离「更正」后残留冒号；F4 答「刚果(金)，COD」未提取内嵌三位码而触发 `UNKNOWN_COUNTRY` 定格。
   - 根因：`build_machine_rows` 只查目的国为空，漏掉无法映射三位码的 `UNKNOWN_COUNTRY` 分支（配件路径已有）；`ask_business` 未清理更正标签/前导冒号，也未提取混合文本中的合法 ISO 三位码。
   - 修复：`build_machine_rows` 补 `UNKNOWN_COUNTRY` 阻断；`ask_business` 清理前导「更正」/冒号/「目的国为」标签，并用 `CountryIndex` 规范化标准国名与内嵌三位码；新增 2 项测试（`test_machine_recipe_rejects_unknown_destination_typo`、`test_ask_business_normalizes_correction_label_and_embedded_alpha3`）。修复后 `t2` 重出表 `V3=哈萨克斯坦`，F4 归档产物 `N6:N20=COD`。
3. **已出表子票收到相同文本更正时不失效（`src/cater/lite/mailintake.py`）**
   - 现象：`t2` 第二次收到相同文本的更正时，`answers_digest` 未变，`done.json` 未判为 stale，`correction_pending` 一直悬置。
   - 修复：版本核验时若存在未消费更正（`wakeup._correction_pending`），即使文本相同也判为 stale 并重新核验；新增测试 `test_identical_correction_after_done_still_invalidates`。
4. **Windows 二次失效重命名崩溃（`src/cater/lite/mailintake.py`）**
   - 现象：第二次失效时 `done.rename(done.stale.json)` 因目标已存在抛 `FileExistsError: [WinError 183]`（且守护将 `WinError` 笼统归入 `network:` 日志前缀）。
   - 修复：两处重命名前先 `unlink(missing_ok=True)` 清理旧 `done.stale.json`；回归测试预置旧 `done.stale.json` 覆盖二次失效场景。

## 自动化结果
1. `pytest -q tests/lite/test_lite_acceptance_fixes.py`：**12 passed**（4.42s）。
2. 基线 `pytest -q tests/lite tests/golden`：**174 passed, 1 failed**（唯一失败为 `test_target_dir_rejects_non_tasks_traversal_and_links` 的 `WinError 1314` symlink 权限环境限制）。
3. 基线排除 symlink 项：**174 passed, 1 deselected**（26.14s）。
4. 修复全部完成后 `pytest -q tests/lite tests/golden -k "not test_target_dir_rejects_non_tasks_traversal_and_links"`：**180 passed, 1 deselected**（43.33s，退出码 0）。
- 日志：`pytest-full.log`、`pytest-excluding-symlink.log`、`pytest-after-fixes.log`、`pytest-final.log`。

## A1–A10
| 用例 | 结果 | 证据级别与摘要 |
|---|---|---|
| **A1 跨票隔离** | **通过** | **实群**：`mail-d97ce97bb6c02807` 拆为 t1（M-5，`QF064D0ACA0`）与 t2（M-6，`QCC2A9AD6CD`）；先答 t2 后 t2 独立推进，t1 保持原编号待答；无引用无编号普通消息未推动任何票。**合成**：`test_a1_conflicting_quote_and_question_id_never_write_either_ticket`（引用 A 正文写 B 的冲突答复不写入任何票）。 |
| **A2 无答复零模型调用** | **通过** | **实群**：cycle 28→33 + 同一根重启守护后再跑 2 轮，飞书票 `om_x100b7e8da2d7a8b0b4b5e2acce796c9`（`QCF557EE596`）文件哈希/mtime 均未变，原消息 ID 不变，新增群问题 0，模型调用 0。 |
| **A3 刚果多轮澄清** | **通过** | **实群**：模型票 `om_x100b7ec7e80b94b8b34a11999fc3892` 在 `Q77A799E13F` 挂起；答「刚果」后从原工具调用 `call_00_9AzzFpfpAuTY959YsAow4842` 续跑（不重跑读表），追加新编号澄清 `QA698B514EF`（`previous=Q77A799E13F`，询问 COG/COD）；确认差额 `QBBA7C7FB11` 后，答 `COD 刚果民主共和国` 出表，产物 `N6:N20=COD`。 |
| **A4 部分及重复答复** | **通过（合成）** | 实单未稳定触发两项同问场景，由合成回归覆盖：`test_a4_multi_field_partial_answer_keeps_resolved_and_asks_remainder`、`test_repeated_same_answer_mutes_and_correction_wakes`、`test_muted_question_relief_answer_wakes_without_correction_prefix`。 |
| **A5 长等待与迟到答复** | **通过** | **实群**：2026-12-11 至 2026-12-14 跨 3 天（cycle 33→6827），待答票保持原编号零燃烧，邮件扫描稳定 ~1.8s；停机窗口补读、取消/手工归档不复活由合成覆盖：`test_offline_replies_caught_up_on_reconnect`、`test_poll_group_recovers_uncommitted_batch`、ops 取消/归档测试。 |
| **A6 断点及未落盘回执** | **通过** | **实群**：普通待答跨重启（cycle 33 与 00:39 后）恢复，问题不重复发，已确认工具不重复执行。**合成**：`test_a6_parallel_tool_batch_completes_pending_call_before_model`、`test_a6_crash_after_send_before_receipt_reconciles_without_duplicate`、`test_question_send_uncertain_reconciles_instead_of_duplicating`。 |
| **A7 更正、同名补件与外发保护** | **通过** | **实群**：未交付前引用 `QCC2A9AD6CD` 明确「更正」触发版本失效重跑（含二次相同文本更正与 Windows 重命名修复后验证通过）。**合成**：`test_a7_same_name_supplement_after_table_before_send_invalidates_done`、`test_correction_after_done_invalidates_artifacts`、`test_stale_done_artifacts_are_rerun_before_delivery`、`test_delivered_group_ignores_corrections`。 |
| **A8 慢票与技术退避** | **通过** | **实群**：修复 collector 接线后，后台每 10s 独立更新 `collector.last_at/last_result`；F4 触发 `UNKNOWN_COUNTRY` 确定性失败即刻定格 `blocked.json`，后续轮次零重试。**合成**：`test_a8_daemon_collector_lands_reply_while_scan_is_slow`、`test_scanned_ticket_retry_backoff_and_exhaustion`、`test_success_clears_retry_backoff`、`test_a7_returned_deterministic_failure_freezes_scanned_and_mail_tickets`。 |
| **A9 增量读取及漏建单** | **通过** | **实群**：三轮真实来件（1 邮件组 + 2 飞书建单命令）均只建单一次，`feishu-cursor.json` 增量推进至 `1797209734`；无新消息时扫描 ~1.3s。**合成**：`test_a9_mail_entry_stages_feishu_command_between_scans`、`test_a9_transient_get_message_failure_keeps_cursor_for_retry`、`test_a9_resume_answer_never_rereads_group_history`、`test_poll_window_is_incremental_not_from_fixed_start`。 |
| **A10 完成票归档与防重** | **通过** | **实群**：飞书票与多子票邮件父组均在确认交付后自动移入 `archive/` 并写入索引；用户在 Outlook 确认原线程仅 1 封合并回执、4 个附件且目的国正确，飞书确认收到《出口台账表体.xlsx》。待答复票 `om_x100b7e8da2d7a8b0b4b5e2acce796c9` 仍留活跃区。重投防重与归档中断恢复由合成覆盖：`test_mail_group_auto_archives_after_merged_delivery`、`test_redelivered_source_mail_is_not_rebuilt`、`test_interrupted_archive_rolls_forward`、`test_undelivered_tasks_stay_active`、`test_archive_lookup_and_dashboard_avoid_full_index_read`。 |

## 零调用证据
- 观察时间：`2026-12-11T06:57:53Z`（cycle 28）→ `07:00:47Z`（cycle 33）→ 守护重启 → `07:01:42Z`（cycle 2）；另持续观察至 `2026-12-14T00:37:53Z`（cycle 6827）。
- 模型计数来源：票级目录文件快照（`a2-baseline.json`）——`feishu-answers.json`、`events.jsonl`、输入工作簿哈希与 mtime 全部未变，未生成 `agent-state.json` / `conversation.json`。
- 新群问题数：0；游标正常推进。

## 交付证据
- **飞书票**：`om_x100b7ec7e80b94b8b34a11999fc3892` / `CQLALB261103FC03`，回执 `om_x100b7ec7af0d90bcc43d9ee855dfdaf`，产物 SHA256 `c55d8cd73df1370f202ee9d0801070cafcdfeed02d279655b17145c9d02561dc`，归档于 `archive/om_x100b7ec7e80b94b8b34a11999fc3892`，飞书群目视确认收到。
- **邮件父组**：`mail-d97ce97bb6c02807`（t1 `BHZRE|CQLMIT261208M-5`、t2 `BHZRF|CQLMIT261208M-6`），原 Message-ID `VI1PR10MB825455238B89B623FE104871AF532@VI1PR10MB8254.EURPRD10.PROD.OUTLOOK.COM`；合并回执 Message-ID `<7e373bde-b03f-50e3-8aae-6a1c296100a4@cater.local>`，`accepted_at=2026-12-14T00:58:29Z`，群通知 `om_x100b7ec7bdb67cacdf14b56bb27daa6`；归档于 `archive/mail-d97ce97bb6c02807`（`archived_at=2026-12-14T00:58:30Z`）。Outlook 目视确认仅 1 封合并回执、4 个附件且目的国正确。
- 归档索引：`archive/index.jsonl`、`archive/recent.json`、`archive/keys/{source,task,ticket}/*.json`。

## 结论
- **Windows 实机验收通过**（含 A1–A10，其中 A4 及故障注入/冲突/归档中断分支以 Windows 合成回归为证据）。
- 本轮在隔离检出修复了 4 个实测缺陷（后台 collector 接线、整机目的国校验与答复规范化、相同文本更正失效、Windows 二次重命名崩溃），最终离线回归 **180 passed, 1 deselected**（仅排除已知 `WinError 1314` symlink 环境限制）。
- 修复已提交为 `ceb5e17`（作者 `Windows Agent <agent@cater.local>`）并推送至 `origin/feature/ticket-conversation-archive`；`main` 与生产环境未改动，生产守护已恢复运行。

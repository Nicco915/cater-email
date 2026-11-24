"""A5 生产集成包（第二阶段：主线合入与全仓离线回归）。

本包由已通过 Grok v6（pass_with_findings）的 A5 第一阶段隔离实现
（宿主归档 runtime/a5-prod-integration-20261124/）原样合入主线，并闭合
Grok v6 非阻断发现（``rule_vs_skill._BUILTIN_CALL_NAMES`` 小写归一化，
PascalCase 内置名 ``SystemExit(1)``/``OSError(1)`` 等一律拒绝）；
另新增 ``comm_bridge``：A4 第二阶段 ``LiveGateway`` 认证答复 →
``TrustedProductionBridge`` 的薄桥接适配器（离线可测、零真实网络、
零真实凭据）。

硬边界（绝不在本包内扩大）：
  - 全部能力默认关闭：``IntegrationConfig.external_integration_enabled``
    硬默认 False，一键停用后所有外部接入入口 fail-closed；既有标准
    ``cater.app`` 路径 100% 不受影响；
  - Migration 23 保留在本包 ``migrations.backup_and_upgrade_to_v23``
    显式按需升级入口，**绝不写入** ``cater.app.migrations.MIGRATIONS``
    自动迁移列表——既有 ``Database(...)`` 打开任何旧 v22 库零自动迁移
    （PLAN-v0.1.md §6：生产集成前没有生产迁移；旧生产数据库不因试用
    结果而自动改变）；
  - Gate A（数据外联/预算）、Gate B（真实业务确认）、Gate C（真实目标
    上传）均保持未放行（pending）；旧 P5（5.1–5.6）未标记完成；
  - 仅使用纯合成数据与离线隔离临时库；零真实网络外连、零真实凭据、
    零真实商业数据；不操作旧 Orca Run 或旧 P5 任务书。

权限红线（全部保持关闭，硬默认 False）：
  production_authorized / upload_authorized / amount_exception_authorized /
  parts_draft_promoted / live_platform_authorized 恒为 False；
  touch_production_database = False；old_orca_run_untouched = True；
  t7_non_blocking_missing_records_listed_separately = True。

本包只复用既有冻结契约：
  - 主线 ``cater.app`` 既有服务（BatchService / SourceReviewService /
    BatchDestinationService / BatchOfflineRunner / OfflineTraceRegistry /
    RuleRegistry / MaintenanceService / ReviewTraceService / web）；
  - a13 状态层的任务/修订/问题/答复契约（只读参考，duck-typed 注入）；
  - A4 通讯网关契约（a4_comm / stage2 LiveGateway，只读参考，
    duck-typed 注入，绝不重写业务逻辑）。
"""

A5_PHASE = "mainline_merge_and_full_offline_regression_only"
PRODUCTION_AUTHORIZED = False
UPLOAD_AUTHORIZED = False
AMOUNT_EXCEPTION_AUTHORIZED = False
PARTS_DRAFT_PROMOTED = False
LIVE_PLATFORM_AUTHORIZED = False
TOUCH_PRODUCTION_DATABASE = False
OLD_ORCA_RUN_UNTOUCHED = True
T7_NON_BLOCKING_MISSING_RECORDS_LISTED_SEPARATELY = True
A4_STAGE2_FEISHU_TEST_COMPLETED = True

# 交付文档必须逐项写明的边界布尔值（供测试与文档生成共用）。
BOUNDARY_FLAGS = {
    "a5_phase": A5_PHASE,
    "production_authorized": PRODUCTION_AUTHORIZED,
    "upload_authorized": UPLOAD_AUTHORIZED,
    "amount_exception_authorized": AMOUNT_EXCEPTION_AUTHORIZED,
    "parts_draft_promoted": PARTS_DRAFT_PROMOTED,
    "live_platform_authorized": LIVE_PLATFORM_AUTHORIZED,
    "touch_production_database": TOUCH_PRODUCTION_DATABASE,
    "old_orca_run_untouched": OLD_ORCA_RUN_UNTOUCHED,
    "t7_non_blocking_missing_records_listed_separately":
        T7_NON_BLOCKING_MISSING_RECORDS_LISTED_SEPARATELY,
    "a4_stage2_feishu_test_completed": A4_STAGE2_FEISHU_TEST_COMPLETED,
}

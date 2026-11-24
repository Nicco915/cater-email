"""数据库 Migration 23（a5_external_integration）升级与回退演练模块。

基于既有 ``cater.app.db.Database``（当前 schema_version = 22，37 张业务
表）append-only 升级至 schema_version = 23：新增 4 张 A5 集成表，**不修改
既有表的列语义、不破坏历史数据**：

  1. ``skill_packages``：受控 Skill 包注册表（draft/reviewed/enabled/
     disabled 状态机；UNIQUE(package_id, version)；停用必须记录
     disable_reason 与 replay_policy，绝不删除旧版本）；
  2. ``skill_package_reviews``：包生命周期审核审计（create/review/
     enable/disable，from/to 状态与 actor/reason 留痕）；
  3. ``external_task_links``：外部任务 ↔ 生产批次关联（external_task_id
     ↔ batch_id/plan_id/candidate_key/prod_task_id/offline_run_id；
     UNIQUE(external_task_id, external_rev_no, candidate_key)）；
  4. ``external_integration_events``：集成审计事件（执行/拒绝全留痕）。

升级前置 ``backup_and_upgrade_to_v23``：先经
``MaintenanceService.backup("pre-a5-migration")`` 做一致性备份并校验
（quick_check == ok 且 schema_version == 22），再原子执行 Migration 23。
回退 ``rollback_to_backup``：经 ``MaintenanceService.restore``（自带
pre-restore 安全备份）恢复，并校验 schema_version == 22 与
PRAGMA quick_check == "ok"。任何指向受保护生产库路径的初始化/迁移一律
fail-closed 拒绝。
"""

from __future__ import annotations

from pathlib import Path

from cater.app.external.config import IntegrationConfig, IntegrationConfigError

SCHEMA_VERSION_BEFORE = 22
SCHEMA_VERSION_AFTER = 23
MIGRATION_NAME = "a5_external_integration"

MIGRATION_23_SQL = """
CREATE TABLE IF NOT EXISTS skill_packages (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id     TEXT NOT NULL,
    version        INTEGER NOT NULL,
    package_sha256 TEXT NOT NULL,
    entrypoint     TEXT NOT NULL,
    manifest_json  TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'draft',
    disable_reason TEXT,
    disable_category TEXT,
    replay_policy  TEXT,
    created_by     TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    UNIQUE (package_id, version)
);
CREATE INDEX IF NOT EXISTS idx_skill_packages_status
    ON skill_packages(status);

CREATE TABLE IF NOT EXISTS skill_package_reviews (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id   TEXT NOT NULL,
    version      INTEGER NOT NULL,
    action       TEXT NOT NULL,
    from_status  TEXT NOT NULL,
    to_status    TEXT NOT NULL,
    actor        TEXT NOT NULL,
    reason       TEXT NOT NULL,
    replay_policy TEXT,
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_skill_reviews_package
    ON skill_package_reviews(package_id, version);

CREATE TABLE IF NOT EXISTS external_task_links (
    link_id               TEXT PRIMARY KEY,
    external_task_id      TEXT NOT NULL,
    external_rev_no       INTEGER NOT NULL,
    external_source_sha256 TEXT NOT NULL,
    source_channel        TEXT NOT NULL,
    batch_id              TEXT NOT NULL,
    plan_id               TEXT NOT NULL,
    candidate_key         TEXT NOT NULL,
    prod_task_id          TEXT,
    offline_run_id        TEXT,
    link_status           TEXT NOT NULL,
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL,
    UNIQUE (external_task_id, external_rev_no, candidate_key)
);
CREATE INDEX IF NOT EXISTS idx_external_links_task
    ON external_task_links(external_task_id);

CREATE TABLE IF NOT EXISTS external_integration_events (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type       TEXT NOT NULL,
    external_task_id TEXT,
    prod_task_id     TEXT,
    package_id       TEXT,
    actor            TEXT,
    status           TEXT,
    code             TEXT,
    detail_json      TEXT,
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_external_events_task
    ON external_integration_events(external_task_id);
"""

A5_TABLES = (
    "skill_packages",
    "skill_package_reviews",
    "external_task_links",
    "external_integration_events",
)


def list_user_tables(db) -> list:
    rows = db.fetchall(
        "SELECT name FROM sqlite_master WHERE type='table'"
        " AND name NOT LIKE 'sqlite_%' ORDER BY name")
    return [str(r[0]) for r in rows]


def assert_v22_baseline(db) -> None:
    version = db.schema_version()
    if version != SCHEMA_VERSION_BEFORE:
        raise IntegrationConfigError(
            "SCHEMA_VERSION_NOT_22",
            f"当前 schema_version={version}，Migration 23 只能从 v22 升级")


def upgrade_to_v23(db, *, config: IntegrationConfig | None = None,
                   protected_paths=()) -> dict:
    """原子执行 Migration 22 → 23（单事务，append-only）。

    ``config`` 提供时执行 fail-closed 闸：总开关关闭 / 数据库路径命中
    受保护前缀 / 库不存在，一律拒绝。幂等：已是 v23 时直接返回。
    """
    assert_v22_baseline(db)
    if config is not None:
        if not config.external_integration_enabled:
            raise IntegrationConfigError(
                "EXTERNAL_INTEGRATION_DISABLED",
                "external_integration_enabled=False：Migration 23 升级被拒绝"
                "（一键停用后所有外部接入入口 fail-closed）")
        config.validate()
        config.assert_db_allowed(db.path)
    if config is not None:
        for prefix in protected_paths or ():
            config.register_protected_db_path(prefix)
    for prefix in protected_paths or ():
        if config is not None:
            reason = config.is_protected_db_path(db.path)
        else:
            import os
            resolved = os.path.realpath(str(db.path))
            prefix_resolved = os.path.realpath(str(prefix))
            reason = ("DB_PATH_PROTECTED"
                      if resolved == prefix_resolved or resolved.startswith(
                          prefix_resolved.rstrip("/") + "/") else None)
        if reason is not None:
            raise IntegrationConfigError(
                reason, f"数据库路径命中受保护生产库前缀 {prefix!r}：拒绝迁移")
    before_tables = set(list_user_tables(db))
    from cater.app.migrations import sql_statements
    with db.transaction() as conn:
        for statement in sql_statements(MIGRATION_23_SQL):
            conn.execute(statement)
        from cater.app.util import utc_now
        conn.execute(
            "INSERT INTO schema_migrations(version, name, applied_at)"
            " VALUES (?, ?, ?)",
            (SCHEMA_VERSION_AFTER, MIGRATION_NAME, utc_now()))
    after_tables = set(list_user_tables(db))
    added = sorted(after_tables - before_tables)
    if sorted(added) != sorted(A5_TABLES):
        raise IntegrationConfigError(
            "MIGRATION_23_INCOMPLETE",
            f"Migration 23 新增表不符：{added}（期望 {sorted(A5_TABLES)}）")
    if db.schema_version() != SCHEMA_VERSION_AFTER:
        raise IntegrationConfigError(
            "MIGRATION_23_VERSION_MISMATCH",
            f"升级后 schema_version={db.schema_version()}（期望 "
            f"{SCHEMA_VERSION_AFTER}）")
    return {"schema_version": SCHEMA_VERSION_AFTER, "added_tables": added,
            "before_table_count": len(before_tables),
            "after_table_count": len(after_tables)}


def backup_and_upgrade_to_v23(maintenance, db, *, config=None,
                              protected_paths=()) -> dict:
    """先备份（pre-a5-migration）并校验，再原子升级至 v23。"""
    if config is not None:
        config.validate()
        if not config.external_integration_enabled:
            raise IntegrationConfigError(
                "EXTERNAL_INTEGRATION_DISABLED",
                "external_integration_enabled=False：拒绝备份后升级")
    backup_path = maintenance.backup("pre-a5-migration")
    verification = maintenance.verify_backup(backup_path)
    if not verification.get("ok"):
        raise IntegrationConfigError(
            "BACKUP_VERIFICATION_FAILED",
            f"备份校验失败：{verification.get('detail')}")
    if int(verification.get("schema_version") or 0) != SCHEMA_VERSION_BEFORE:
        raise IntegrationConfigError(
            "BACKUP_SCHEMA_NOT_22",
            f"备份 schema_version={verification.get('schema_version')}，"
            f"期望 {SCHEMA_VERSION_BEFORE}：拒绝升级")
    result = upgrade_to_v23(db, config=config,
                            protected_paths=protected_paths)
    result["backup_path"] = str(backup_path)
    result["backup_verification"] = verification
    return result


def rollback_to_backup(maintenance, backup_path, *, confirm: bool = False,
                       expect_version: int = SCHEMA_VERSION_BEFORE) -> dict:
    """经 MaintenanceService.restore 回退并校验。

    **默认 fail-closed**：``confirm`` 默认 False，调用方必须显式传
    ``confirm=True`` 才会真正回退；漏传参数一律 ``RESTORE_CONFIRM_REQUIRED``
    拒绝（O5）。
    """
    if not confirm:
        raise IntegrationConfigError(
            "RESTORE_CONFIRM_REQUIRED",
            "回退必须显式 confirm=True；confirm=False 一律拒绝")
    source = Path(str(backup_path))
    if not source.is_file():
        raise IntegrationConfigError(
            "BACKUP_NOT_FOUND", f"备份不存在：{source}")
    result = maintenance.restore(source, confirm=True)
    version = maintenance.db.schema_version()
    quick_check = maintenance.db.quick_check()
    if version != expect_version:
        raise IntegrationConfigError(
            "ROLLBACK_VERSION_MISMATCH",
            f"回退后 schema_version={version}（期望 {expect_version}）")
    if quick_check != "ok":
        raise IntegrationConfigError(
            "ROLLBACK_QUICK_CHECK_FAILED",
            f"回退后 PRAGMA quick_check={quick_check!r}（期望 'ok'）")
    tables = set(list_user_tables(maintenance.db))
    leftovers = sorted(set(A5_TABLES) & tables)
    return {"restored_from": str(source), "schema_version": version,
            "quick_check": quick_check,
            "a5_tables_present": leftovers,
            "restore_result": result}


def v22_table_count(db) -> int:
    """v22 既有业务表数（不含 sqlite_% 内部表）。"""
    return len(list_user_tables(db))

"""Versioned SQLite schema migrations.

Applied migration numbers are recorded in ``schema_migrations``. Migrations are
append-only; never edit an applied migration, add a new numbered entry.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str


def sql_statements(sql: str):
    """Split a migration script into complete statements.

    ``sqlite3.executescript`` implicitly commits any open transaction, so
    migrations execute statement-by-statement inside an explicit transaction
    instead. ``sqlite3.complete_statement`` understands quoted strings and
    comments, unlike a naive ``split(';')``.
    """

    buffer = ""
    for line in (sql or "").splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            statement = buffer.strip()
            if statement and statement != ";":
                yield statement
            buffer = ""
    remainder = buffer.strip()
    if remainder and remainder != ";":
        yield remainder


MIGRATION_1 = """
CREATE TABLE IF NOT EXISTS mail_messages (
    id              TEXT PRIMARY KEY,
    account         TEXT NOT NULL,
    folder          TEXT NOT NULL,
    uid_validity    INTEGER,
    uid             INTEGER NOT NULL,
    message_id      TEXT,
    raw_hash        TEXT NOT NULL,
    sender          TEXT NOT NULL,
    sender_name     TEXT,
    subject         TEXT,
    received_at     TEXT,
    direction       TEXT NOT NULL DEFAULT 'inbound',
    size_bytes      INTEGER NOT NULL DEFAULT 0,
    raw_path        TEXT,
    task_id         TEXT,
    filter_reason   TEXT,
    created_at      TEXT NOT NULL,
    UNIQUE (account, folder, uid_validity, uid)
);
CREATE INDEX IF NOT EXISTS idx_mail_raw_hash ON mail_messages(raw_hash);
CREATE INDEX IF NOT EXISTS idx_mail_message_id ON mail_messages(message_id);
CREATE INDEX IF NOT EXISTS idx_mail_task ON mail_messages(task_id);

CREATE TABLE IF NOT EXISTS mailbox_cursors (
    account         TEXT NOT NULL,
    folder          TEXT NOT NULL,
    uid_validity    INTEGER,
    last_uid        INTEGER NOT NULL DEFAULT 0,
    first_scan_completed INTEGER NOT NULL DEFAULT 0,
    last_scan_at    TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (account, folder)
);

CREATE TABLE IF NOT EXISTS tasks (
    id                  TEXT PRIMARY KEY,
    owner               TEXT NOT NULL,
    owner_name          TEXT,
    kind                TEXT NOT NULL,
    business_key        TEXT,
    business_identity   TEXT,
    version             INTEGER NOT NULL DEFAULT 1,
    status              TEXT NOT NULL,
    destination_name    TEXT,
    destination_alpha3  TEXT,
    content_hash        TEXT,
    config_version      INTEGER,
    template_hash       TEXT,
    last_error          TEXT,
    reprocess_confirmed INTEGER NOT NULL DEFAULT 0,
    origin_mail_id      TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    next_retry_at       TEXT,
    FOREIGN KEY (origin_mail_id) REFERENCES mail_messages(id)
);
CREATE INDEX IF NOT EXISTS idx_tasks_owner_kind ON tasks(owner, kind);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_content_hash ON tasks(content_hash);
CREATE INDEX IF NOT EXISTS idx_tasks_business_identity ON tasks(business_identity);

CREATE TABLE IF NOT EXISTS task_versions (
    task_id             TEXT NOT NULL,
    version             INTEGER NOT NULL,
    status              TEXT NOT NULL,
    content_hash        TEXT,
    business_identity   TEXT,
    destination_name    TEXT,
    destination_alpha3  TEXT,
    output_dir          TEXT,
    template_hash       TEXT,
    created_at          TEXT NOT NULL,
    processed_at        TEXT,
    PRIMARY KEY (task_id, version),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_inputs (
    id              TEXT PRIMARY KEY,
    task_id         TEXT NOT NULL,
    version         INTEGER NOT NULL,
    mail_id         TEXT,
    file_hash       TEXT NOT NULL,
    path            TEXT NOT NULL,
    filename        TEXT NOT NULL,
    source_type     TEXT NOT NULL,
    mime_type       TEXT,
    size_bytes      INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    UNIQUE (task_id, version, file_hash, mail_id),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
    FOREIGN KEY (mail_id) REFERENCES mail_messages(id)
);
CREATE INDEX IF NOT EXISTS idx_task_inputs_task ON task_inputs(task_id, version);

CREATE TABLE IF NOT EXISTS task_overrides (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id             TEXT NOT NULL,
    record_key          TEXT NOT NULL,
    field               TEXT NOT NULL,
    value               TEXT NOT NULL,
    source_message_id   TEXT,
    created_at          TEXT NOT NULL,
    UNIQUE (task_id, record_key, field, value, source_message_id),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id         TEXT NOT NULL,
    version         INTEGER NOT NULL,
    attempt_id      TEXT,
    stage           TEXT NOT NULL,
    from_status     TEXT,
    to_status       TEXT,
    code            TEXT,
    detail_json     TEXT,
    actor           TEXT NOT NULL DEFAULT 'system',
    created_at      TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_task_events_task ON task_events(task_id, created_at);
CREATE INDEX IF NOT EXISTS idx_task_events_code ON task_events(code);

CREATE TABLE IF NOT EXISTS field_provenance (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id         TEXT NOT NULL,
    version         INTEGER NOT NULL,
    record_key      TEXT,
    field           TEXT,
    value_json      TEXT,
    source_kind     TEXT,
    source_ref_json TEXT,
    mail_id         TEXT,
    created_at      TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_provenance_task ON field_provenance(task_id, version);

CREATE TABLE IF NOT EXISTS task_issues (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id         TEXT NOT NULL,
    version         INTEGER NOT NULL,
    code            TEXT NOT NULL,
    record_key      TEXT,
    field           TEXT,
    message         TEXT NOT NULL,
    sources_json    TEXT,
    required_action TEXT,
    blocking        INTEGER NOT NULL DEFAULT 1,
    status          TEXT NOT NULL DEFAULT 'open',
    created_at      TEXT NOT NULL,
    resolved_at     TEXT,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_issues_task ON task_issues(task_id, version, status);

CREATE TABLE IF NOT EXISTS task_artifacts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id         TEXT NOT NULL,
    version         INTEGER NOT NULL,
    path            TEXT NOT NULL,
    filename        TEXT NOT NULL,
    sha256          TEXT NOT NULL,
    size_bytes      INTEGER NOT NULL,
    kind            TEXT,
    created_at      TEXT NOT NULL,
    UNIQUE (task_id, version, path),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS outbox (
    id                  TEXT PRIMARY KEY,
    dedupe_key          TEXT NOT NULL UNIQUE,
    task_id             TEXT NOT NULL,
    version             INTEGER NOT NULL,
    purpose             TEXT NOT NULL,
    recipient           TEXT NOT NULL,
    recipient_name      TEXT,
    subject             TEXT NOT NULL,
    body                TEXT NOT NULL,
    attachment_paths    TEXT NOT NULL DEFAULT '[]',
    in_reply_to         TEXT,
    references_header   TEXT,
    payload_hash        TEXT NOT NULL,
    message_id          TEXT NOT NULL UNIQUE,
    status              TEXT NOT NULL,
    attempts            INTEGER NOT NULL DEFAULT 0,
    last_error          TEXT,
    response            TEXT,
    provider_message_id TEXT,
    created_at          TEXT NOT NULL,
    sending_at          TEXT,
    sent_at             TEXT,
    checked_at          TEXT,
    next_attempt_at     TEXT,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox(status);
CREATE INDEX IF NOT EXISTS idx_outbox_task ON outbox(task_id, version);

CREATE TABLE IF NOT EXISTS countries (
    alpha3          TEXT PRIMARY KEY,
    name_zh         TEXT NOT NULL,
    name_en         TEXT NOT NULL,
    source          TEXT NOT NULL DEFAULT 'builtin',
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS country_aliases (
    alias_norm      TEXT PRIMARY KEY,
    alpha3          TEXT NOT NULL,
    alias_raw       TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    FOREIGN KEY (alpha3) REFERENCES countries(alpha3)
);

CREATE TABLE IF NOT EXISTS machine_materials (
    model_norm      TEXT PRIMARY KEY,
    model           TEXT NOT NULL,
    english_name    TEXT,
    hs_code         TEXT,
    product_name    TEXT,
    declaration     TEXT,
    notes           TEXT,
    source          TEXT,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS machine_aliases (
    alias_norm      TEXT PRIMARY KEY,
    model_norm      TEXT NOT NULL,
    alias_raw       TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    FOREIGN KEY (model_norm) REFERENCES machine_materials(model_norm) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS config_versions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    key             TEXT NOT NULL,
    value_json      TEXT NOT NULL,
    previous_json   TEXT,
    actor           TEXT NOT NULL,
    reason          TEXT,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_config_versions_key ON config_versions(key, id);
"""


MIGRATION_2 = """
CREATE INDEX IF NOT EXISTS idx_mail_account_folder ON mail_messages(account, folder, uid);
CREATE INDEX IF NOT EXISTS idx_outbox_message_id_status ON outbox(message_id, status);
CREATE INDEX IF NOT EXISTS idx_versions_task ON task_versions(task_id, version);
"""


MIGRATION_3 = """
ALTER TABLE task_versions ADD COLUMN record_count INTEGER NOT NULL DEFAULT 0;
"""


MIGRATION_4 = """
PRAGMA defer_foreign_keys=ON;
CREATE TABLE machine_materials_new (
    model_norm          TEXT NOT NULL,
    destination_scope   TEXT NOT NULL DEFAULT '',
    model               TEXT NOT NULL,
    english_name        TEXT,
    hs_code             TEXT,
    product_name        TEXT,
    declaration         TEXT,
    notes               TEXT,
    special             TEXT,
    verification        TEXT,
    source_row          INTEGER,
    source              TEXT,
    updated_at          TEXT NOT NULL,
    PRIMARY KEY (model_norm, destination_scope)
);
INSERT INTO machine_materials_new (
    model_norm, destination_scope, model, english_name, hs_code, product_name,
    declaration, notes, source, updated_at
)
SELECT model_norm, '', model, english_name, hs_code, product_name,
       declaration, notes, source, updated_at
  FROM machine_materials;
CREATE TABLE machine_aliases_new (
    alias_norm          TEXT NOT NULL,
    destination_scope   TEXT NOT NULL DEFAULT '',
    model_norm          TEXT NOT NULL,
    alias_raw           TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    PRIMARY KEY (alias_norm, destination_scope),
    FOREIGN KEY (model_norm, destination_scope)
        REFERENCES machine_materials_new(model_norm, destination_scope)
        ON DELETE CASCADE
);
INSERT INTO machine_aliases_new (
    alias_norm, destination_scope, model_norm, alias_raw, created_at
)
SELECT alias_norm, '', model_norm, alias_raw, created_at FROM machine_aliases;
DROP TABLE machine_aliases;
DROP TABLE machine_materials;
ALTER TABLE machine_materials_new RENAME TO machine_materials;
ALTER TABLE machine_aliases_new RENAME TO machine_aliases;
CREATE INDEX IF NOT EXISTS idx_machine_scope
    ON machine_materials(model_norm, destination_scope);
"""


MIGRATION_5 = """
ALTER TABLE machine_materials
    ADD COLUMN special_rule_confirmed INTEGER NOT NULL DEFAULT 0;
"""


MIGRATION_6 = """
ALTER TABLE tasks ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tasks ADD COLUMN failure_notified INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tasks ADD COLUMN failure_seq INTEGER NOT NULL DEFAULT 0;
"""


MIGRATION_7 = """
PRAGMA defer_foreign_keys=ON;
CREATE TABLE outbox_v7 (
    id                  TEXT PRIMARY KEY,
    dedupe_key          TEXT NOT NULL UNIQUE,
    task_id             TEXT,
    version             INTEGER NOT NULL DEFAULT 0,
    purpose             TEXT NOT NULL,
    recipient           TEXT NOT NULL,
    recipient_name      TEXT,
    subject             TEXT NOT NULL,
    body                TEXT NOT NULL,
    attachment_paths    TEXT NOT NULL DEFAULT '[]',
    in_reply_to         TEXT,
    references_header   TEXT,
    payload_hash        TEXT NOT NULL,
    message_id          TEXT NOT NULL UNIQUE,
    status              TEXT NOT NULL,
    attempts            INTEGER NOT NULL DEFAULT 0,
    last_error          TEXT,
    response            TEXT,
    provider_message_id TEXT,
    created_at          TEXT NOT NULL,
    sending_at          TEXT,
    sent_at             TEXT,
    checked_at          TEXT,
    next_attempt_at     TEXT,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);
INSERT INTO outbox_v7 (
    id, dedupe_key, task_id, version, purpose, recipient, recipient_name,
    subject, body, attachment_paths, in_reply_to, references_header,
    payload_hash, message_id, status, attempts, last_error, response,
    provider_message_id, created_at, sending_at, sent_at, checked_at,
    next_attempt_at
)
SELECT
    id, dedupe_key, task_id, version, purpose, recipient, recipient_name,
    subject, body, attachment_paths, in_reply_to, references_header,
    payload_hash, message_id, status, attempts, last_error, response,
    provider_message_id, created_at, sending_at, sent_at, checked_at,
    next_attempt_at
  FROM outbox;
DROP TABLE outbox;
ALTER TABLE outbox_v7 RENAME TO outbox;
CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox(status);
CREATE INDEX IF NOT EXISTS idx_outbox_task ON outbox(task_id, version);
CREATE INDEX IF NOT EXISTS idx_outbox_message_id_status ON outbox(message_id, status);
"""


MIGRATION_8 = """
ALTER TABLE tasks ADD COLUMN archived_at TEXT;
ALTER TABLE tasks ADD COLUMN deleted_at TEXT;
ALTER TABLE tasks ADD COLUMN deletion_reason TEXT;
CREATE INDEX IF NOT EXISTS idx_tasks_lifecycle ON tasks(archived_at, deleted_at);

ALTER TABLE countries ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1;
ALTER TABLE countries ADD COLUMN disabled_at TEXT;
ALTER TABLE countries ADD COLUMN disabled_reason TEXT;

ALTER TABLE country_aliases ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1;

ALTER TABLE machine_materials ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1;
ALTER TABLE machine_materials ADD COLUMN disabled_at TEXT;
ALTER TABLE machine_materials ADD COLUMN disabled_reason TEXT;

ALTER TABLE machine_aliases ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1;

CREATE INDEX IF NOT EXISTS idx_countries_enabled ON countries(enabled);
CREATE INDEX IF NOT EXISTS idx_machines_enabled
    ON machine_materials(model_norm, destination_scope, enabled);

CREATE TABLE IF NOT EXISTS runtime_meta (
    key          TEXT PRIMARY KEY,
    value        TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS import_previews (
    token              TEXT PRIMARY KEY,
    filename           TEXT NOT NULL,
    source_path        TEXT NOT NULL,
    reference_version  INTEGER NOT NULL,
    rows_json          TEXT NOT NULL,
    summary_json       TEXT NOT NULL,
    status             TEXT NOT NULL DEFAULT 'open',
    actor              TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    expires_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_import_previews_status ON import_previews(status, expires_at);
"""


MIGRATION_9 = """
ALTER TABLE tasks ADD COLUMN auto_retry_hold INTEGER NOT NULL DEFAULT 0;
"""


MIGRATION_10 = """
CREATE TABLE IF NOT EXISTS reference_tombstones (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,
    key         TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE (kind, key)
);
"""


MIGRATION_11 = """
ALTER TABLE task_versions ADD COLUMN layout_json TEXT;

-- 已确认表格布局：显式人工确认，不自动信任未知布局。
-- 基准为已确认布局，不是上封邮件或未经确认的单次修正。
CREATE TABLE IF NOT EXISTS confirmed_layouts (
    kind            TEXT NOT NULL,
    fingerprint     TEXT NOT NULL,
    structure_json  TEXT NOT NULL,
    confirmed_at    TEXT NOT NULL,
    actor           TEXT NOT NULL,
    PRIMARY KEY (kind, fingerprint)
);
"""


MIGRATION_12 = """
-- 每个版本的补充来源邮件：某版本的业务表由哪封（补件）邮件提供。
-- role 目前仅有 supplement_table；同一版本同一角色只记录一封最新邮件。
-- 与 task_versions 同生共死（CASCADE），随补件事务一起回滚。
CREATE TABLE IF NOT EXISTS task_version_mails (
    task_id     TEXT NOT NULL,
    version     INTEGER NOT NULL,
    mail_id     TEXT NOT NULL,
    role        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (task_id, version, role),
    FOREIGN KEY (task_id, version) REFERENCES task_versions(task_id, version) ON DELETE CASCADE,
    FOREIGN KEY (mail_id) REFERENCES mail_messages(id)
);
CREATE INDEX IF NOT EXISTS idx_task_version_mails_mail ON task_version_mails(mail_id);
"""


MIGRATION_13 = """
-- 版本来源邮件需要“累积”：连续多封表格补件各提供部分字段时，新版本必须
-- 继承之前所有版本积累的来源邮件（否则早先补件填充的字段会丢）。
-- 主键扩为 (task_id, version, role, mail_id)，允许同版本多封来源邮件。
CREATE TABLE task_version_mails_v2 (
    task_id     TEXT NOT NULL,
    version     INTEGER NOT NULL,
    mail_id     TEXT NOT NULL,
    role        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (task_id, version, role, mail_id),
    FOREIGN KEY (task_id, version) REFERENCES task_versions(task_id, version) ON DELETE CASCADE,
    FOREIGN KEY (mail_id) REFERENCES mail_messages(id)
);
INSERT OR IGNORE INTO task_version_mails_v2
    SELECT task_id, version, mail_id, role, created_at FROM task_version_mails;
DROP TABLE task_version_mails;
ALTER TABLE task_version_mails_v2 RENAME TO task_version_mails;
CREATE INDEX IF NOT EXISTS idx_task_version_mails_mail ON task_version_mails(mail_id);
"""


MIGRATION_14 = """
-- 多票批次（阶段 2）：本地导入 .eml -> 持久化批次/方案版本 -> 人工确认 ->
-- 幂等创建逐票任务。只新增表，不改既有表结构。
--
-- 身份分层：
-- * mail_batches 的永久邮件身份是 (account, owner, mail_hash)：同一原邮件
--   重复/并发导入只建一批；不同邮箱/发件人/原文不会只因附件相同而混批。
-- * source_fingerprint 含识别器/别名版本，只标识某次识别结果，不作为邮件
--   身份（规则升级只产生新方案版本，不产生新批次）。
-- * 批次ID / 方案版本ID / 候选内容寻址ID / 单票任务ID 是四种不同ID。

CREATE TABLE IF NOT EXISTS mail_batches (
    id                   TEXT PRIMARY KEY,
    mail_id              TEXT NOT NULL REFERENCES mail_messages(id),
    account              TEXT NOT NULL,
    owner                TEXT NOT NULL,
    owner_name           TEXT,
    mail_hash            TEXT NOT NULL,
    subject              TEXT,
    message_id           TEXT,
    status               TEXT NOT NULL DEFAULT 'open',
    current_plan_id      TEXT,
    confirmed_plan_id    TEXT,
    confirmed_fingerprint TEXT,
    confirmed_at         TEXT,
    confirmed_by         TEXT,
    materialized_at      TEXT,
    created_at           TEXT NOT NULL,
    created_by           TEXT NOT NULL,
    UNIQUE (account, owner, mail_hash)
);
CREATE INDEX IF NOT EXISTS idx_mail_batches_status ON mail_batches(status);

-- 每次识别/调整产生一个不可变新版本；旧版本永不覆写。
CREATE TABLE IF NOT EXISTS batch_plan_versions (
    id                TEXT PRIMARY KEY,
    batch_id          TEXT NOT NULL REFERENCES mail_batches(id),
    version           INTEGER NOT NULL,
    source_fingerprint TEXT NOT NULL,
    inspector_version TEXT NOT NULL,
    alias_marker      TEXT,
    preview_json      TEXT NOT NULL,
    assignments_json  TEXT NOT NULL DEFAULT '[]',
    derived_from      TEXT,
    batch_ready       INTEGER NOT NULL DEFAULT 0,
    reason            TEXT,
    created_at        TEXT NOT NULL,
    created_by        TEXT NOT NULL,
    UNIQUE (batch_id, version)
);
CREATE INDEX IF NOT EXISTS idx_batch_plans_batch
    ON batch_plan_versions(batch_id, version);

-- 每个方案版本下的候选票快照及人工选入/排除决定（未选=pending，不丢票）。
CREATE TABLE IF NOT EXISTS batch_candidates (
    id              TEXT PRIMARY KEY,
    plan_id         TEXT NOT NULL REFERENCES batch_plan_versions(id),
    batch_id        TEXT NOT NULL REFERENCES mail_batches(id),
    candidate_key   TEXT NOT NULL,
    kind            TEXT,
    preview_json    TEXT NOT NULL,
    decision        TEXT NOT NULL DEFAULT 'pending',
    decision_reason TEXT,
    decided_by      TEXT,
    decided_at      TEXT,
    UNIQUE (plan_id, candidate_key)
);
CREATE INDEX IF NOT EXISTS idx_batch_candidates_batch
    ON batch_candidates(batch_id);

-- 邮件原件与原始附件：不可变保存一次，内容哈希 + 来源定位。
CREATE TABLE IF NOT EXISTS batch_assets (
    id          TEXT PRIMARY KEY,
    batch_id    TEXT NOT NULL REFERENCES mail_batches(id),
    role        TEXT NOT NULL,
    filename    TEXT,
    sha256      TEXT NOT NULL,
    size_bytes  INTEGER NOT NULL,
    path        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE (batch_id, role, sha256)
);

-- 批次与单票任务的一对多关联；legacy mail_messages.task_id 保持单票语义，
-- 多票归属只通过本表表达。execution_hold=1：本阶段任务不可执行。
CREATE TABLE IF NOT EXISTS batch_tasks (
    id              TEXT PRIMARY KEY,
    batch_id        TEXT NOT NULL REFERENCES mail_batches(id),
    plan_id         TEXT NOT NULL REFERENCES batch_plan_versions(id),
    candidate_key   TEXT NOT NULL,
    task_id         TEXT NOT NULL REFERENCES tasks(id),
    snapshot_path   TEXT NOT NULL,
    execution_hold  INTEGER NOT NULL DEFAULT 1,
    hold_reason     TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    UNIQUE (batch_id, candidate_key),
    UNIQUE (task_id)
);
CREATE INDEX IF NOT EXISTS idx_batch_tasks_task ON batch_tasks(task_id);

CREATE TABLE IF NOT EXISTS batch_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id    TEXT NOT NULL REFERENCES mail_batches(id),
    plan_id     TEXT,
    action      TEXT NOT NULL,
    actor       TEXT NOT NULL,
    detail_json TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_batch_events_batch ON batch_events(batch_id, id);
"""


MIGRATION_15 = """
ALTER TABLE batch_tasks ADD COLUMN snapshot_hash TEXT;
"""


MIGRATION_16 = """
-- 阶段 P2：规则记忆、审查与冻结映射（plan/ai-integration README §55-63）。
-- 规则模板不可变：内容/适用条件/测试依据只允许新增版本（parent 指针），
-- status 生命周期单独走 rule_reviews 审计；模板不含任何单票实例引用
-- （bundle_id/digest/source_id/evidence_id），实例化在采用时重建。

CREATE TABLE IF NOT EXISTS mapping_rules (
    rule_key        TEXT NOT NULL,
    version         INTEGER NOT NULL,
    status          TEXT NOT NULL DEFAULT 'draft'
                    CHECK (status IN ('draft', 'enabled', 'disabled')),
    name            TEXT NOT NULL,
    description     TEXT NOT NULL DEFAULT '',
    applies_to      TEXT NOT NULL,
    rejects         TEXT NOT NULL DEFAULT '[]',
    mapping_template TEXT NOT NULL,
    profile_refs    TEXT NOT NULL DEFAULT '[]',
    profile_pins    TEXT NOT NULL DEFAULT '{}',
    test_source     TEXT,
    parent_key      TEXT,
    parent_version  INTEGER,
    created_by      TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    updated_by      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (rule_key, version)
);
CREATE INDEX IF NOT EXISTS idx_mapping_rules_status
    ON mapping_rules(status, rule_key, version);

-- 审批分层：模型提案 / 本票确认 / 通用规则启用是三个不同权限动作；
-- enable/disable 必须有对应 review 记录，actor/role/time 仅服务端注入。
CREATE TABLE IF NOT EXISTS rule_reviews (
    id              TEXT PRIMARY KEY,
    rule_key        TEXT NOT NULL,
    rule_version    INTEGER NOT NULL,
    action          TEXT NOT NULL
                    CHECK (action IN ('create', 'enable', 'disable', 'supersede')),
    actor           TEXT NOT NULL,
    role            TEXT NOT NULL,
    reason          TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    FOREIGN KEY (rule_key, rule_version)
        REFERENCES mapping_rules(rule_key, version)
);
CREATE INDEX IF NOT EXISTS idx_rule_reviews_rule
    ON rule_reviews(rule_key, rule_version);

-- 模型/系统提案存储：与规则模板、本票确认分开；payload 必须过
-- parse_proposal（不含任何审批键）；采用时保存验证结果快照。
CREATE TABLE IF NOT EXISTS mapping_proposals (
    proposal_id     TEXT PRIMARY KEY,
    batch_id        TEXT,
    plan_id         TEXT,
    candidate_key   TEXT,
    bundle_id       TEXT,
    bundle_digest   TEXT,
    payload_json    TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'adopted', 'rejected')),
    validation_json TEXT,
    created_by      TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    decided_by      TEXT,
    decided_at      TEXT
);

-- 本票窄范围审查（旧 BL / 模板身份尾行残留等）：绑定确切
-- batch/plan version/fingerprint/candidate/source hash/region/issue
-- occurrence；生成新的不可变 plan 版本（原 issue 保留 + reviewed 元数据），
-- 绝不查询时删问题或给旧确认动态补授权。
CREATE TABLE IF NOT EXISTS source_reviews (
    id              TEXT PRIMARY KEY,
    batch_id        TEXT NOT NULL,
    plan_id         TEXT NOT NULL,
    plan_version    INTEGER NOT NULL,
    fingerprint     TEXT NOT NULL,
    candidate_key   TEXT NOT NULL,
    source_sha256   TEXT NOT NULL,
    region_sheet    TEXT,
    cell            TEXT,
    code            TEXT NOT NULL,
    approval_type   TEXT NOT NULL,
    actor           TEXT NOT NULL,
    reason          TEXT NOT NULL,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_source_reviews_batch
    ON source_reviews(batch_id, candidate_key, code);
"""


MIGRATION_17 = """
-- 阶段 P2 返工：提案服务端绑定与冻结块服务端留存。
-- proposal_digest：record 时服务端计算的提案规范摘要（绑定全部内容）；
-- validation_json 改在 record 时由 staging 服务端写入（decide 只认该
-- 服务端证据，客户端当场 checks 不构成采用依据）；frozen_block_json
-- 保存服务端 staging 产出的冻结映射块（确认建票只接受 staged ID，
-- 绝不封入客户端自制块）；source_manifest_json 绑定候选资产哈希清单；
-- decision_reason 保存每次采用/拒绝的审计理由。
-- 历史不完整 stage 记录（缺 digest/验证/冻结块）在确认时被明确拒绝并
-- 要求重新 staging，绝不伪造验证。

ALTER TABLE mapping_proposals ADD COLUMN proposal_digest TEXT;
ALTER TABLE mapping_proposals ADD COLUMN frozen_block_json TEXT;
ALTER TABLE mapping_proposals ADD COLUMN source_manifest_json TEXT;
ALTER TABLE mapping_proposals ADD COLUMN decision_reason TEXT;
"""


MIGRATION_18 = """
-- 阶段 P3：模型建议 durable 作业队列、提案 per-ticket staging lineage
-- （plan/ai-integration README §65-75，contracts.md §5）。
--
-- model_jobs：SQLite 持久队列。幂等键绑定完整规范化上下文（批次/方案
-- 版本/fingerprint/候选/角色/模式/provider 身份/提示与 schema/提取器/
-- 验证器版本/packet 摘要）；租约 token 每次获取随机签发，完成/ Renew /
-- 取消全部走同一 DB 原子条件；mode=off 时提交与执行都拒绝（零 provider
-- 调用）；晚到/旧 token/取消/终态响应一律拒绝且只追加审计事件（零业务
-- 状态变更）；非重试错误（坏 schema/越权输出/假引用）立即 rejected 不重试。
CREATE TABLE IF NOT EXISTS model_jobs (
    id                TEXT PRIMARY KEY,
    idempotency_key   TEXT NOT NULL UNIQUE,
    idempotency_context TEXT NOT NULL,
    role              TEXT NOT NULL
                      CHECK (role IN ('document_understanding',
                                      'issue_explanation',
                                      'semantic_review')),
    mode              TEXT NOT NULL CHECK (mode IN ('shadow', 'assisted')),
    status            TEXT NOT NULL
                      CHECK (status IN ('pending', 'running', 'succeeded',
                                        'failed', 'cancelled')),
    suggestion_status TEXT NOT NULL DEFAULT 'none'
                      CHECK (suggestion_status IN ('none', 'pending_record',
                                                   'recorded', 'rejected',
                                                   'rejected')),
    batch_id          TEXT,
    plan_id           TEXT,
    plan_fingerprint  TEXT,
    plan_version      INTEGER,
    candidate_key     TEXT,
    task_id           TEXT,
    bundle_id         TEXT,
    bundle_digest     TEXT,
    provider_id       TEXT NOT NULL DEFAULT 'fake',
    model_id          TEXT,
    model_revision    TEXT,
    prompt_version    INTEGER NOT NULL,
    input_json        TEXT NOT NULL,
    input_digest      TEXT NOT NULL,
    input_complete    INTEGER NOT NULL DEFAULT 1,
    redactions        INTEGER NOT NULL DEFAULT 0,
    evidence_index_json TEXT,
    result_json       TEXT,
    reject_reasons_json TEXT,
    proposal_id       TEXT,
    error_json        TEXT,
    attempts          INTEGER NOT NULL DEFAULT 0,
    max_attempts      INTEGER NOT NULL DEFAULT 3,
    lease_owner       TEXT,
    lease_token       TEXT,
    lease_expires_at  TEXT,
    run_after         TEXT NOT NULL,
    deadline_at       TEXT NOT NULL,
    tokens_used       INTEGER,
    latency_ms        INTEGER,
    cancel_reason     TEXT,
    created_by        TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    started_at        TEXT,
    finished_at       TEXT,
    updated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_model_jobs_status
    ON model_jobs(status, run_after);
CREATE INDEX IF NOT EXISTS idx_model_jobs_batch
    ON model_jobs(batch_id, candidate_key);
CREATE INDEX IF NOT EXISTS idx_model_jobs_proposal
    ON model_jobs(proposal_id);

-- 作业全事件审计（创建/租约/完成/失败/取消/恢复/拒绝/晚到丢弃），
-- append-only；actor 服务端注入，detail 落脱敏后的摘要。
CREATE TABLE IF NOT EXISTS model_job_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      TEXT NOT NULL REFERENCES model_jobs(id) ON DELETE CASCADE,
    action      TEXT NOT NULL,
    actor       TEXT NOT NULL DEFAULT 'system',
    detail_json TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_model_job_events_job
    ON model_job_events(job_id, id);

-- per-ticket proposal staging 的明确 lineage（stage/restage/reject 全留痕；
-- 提案原文/模型响应/审核决定不可覆盖，服务端派生新版本在此追踪）。
CREATE TABLE IF NOT EXISTS mapping_stage_events (
    id          TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL REFERENCES mapping_proposals(proposal_id),
    action      TEXT NOT NULL
                CHECK (action IN ('stage', 'restage', 'reject')),
    actor       TEXT NOT NULL,
    reason      TEXT NOT NULL,
    plan_id     TEXT,
    fingerprint TEXT,
    detail_json TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mapping_stage_events_proposal
    ON mapping_stage_events(proposal_id, id);

-- 提案行新增 staged_context_json：服务端 staging 上下文（scope/资产清单/
-- lineage）；payload_json/validation 语义不变，模型响应与人工决定仍不可变。
ALTER TABLE mapping_proposals ADD COLUMN staged_context_json TEXT;
"""


MIGRATION_19 = """
-- 阶段 P3 二审：作业绑定**原始受保护请求版本/执行授权代次/结果摘要**。
-- request_versions_json：提交时的 schema/prompt/validator/extractor/
-- minimizer/adapter/profile 目录/provider 身份与配置修订；执行、发布、
-- stage、confirm 均与当前代码逐项比较，漂移显式失效而非静默重签。
-- execution_mode/_epoch：认领事务内绑定的执行模式与 ai.mode 审计代次
-- （config_versions 最大 id）；off/shadow 切换/回切都不能让在途旧结果
-- 变成可采用提案。result_digest：落库 validated 结果的规范摘要，发布时
-- 与提案载荷/既有行核对（防半发布/冒用）。
-- 历史行新列为 NULL：采用/stage 侧 fail-closed 要求显式重新分析。
ALTER TABLE model_jobs ADD COLUMN request_versions_json TEXT;
ALTER TABLE model_jobs ADD COLUMN execution_mode TEXT;
ALTER TABLE model_jobs ADD COLUMN execution_mode_epoch INTEGER;
ALTER TABLE model_jobs ADD COLUMN result_digest TEXT;
"""


MIGRATION_20 = """
-- 阶段 P4：输出产物绑定实际写入所用的固定模板契约与模板字节哈希。
-- 历史产物新列为 NULL（追溯界面如实显示"未记录"，绝不按当前模板
-- 反推历史哈希）；输出文件本身不新增任何审计列/表头。
ALTER TABLE task_artifacts ADD COLUMN template_key TEXT;
ALTER TABLE task_artifacts ADD COLUMN template_sha256 TEXT;

-- 字段来源绑定稳定的**输出行号**（同一料号重复出现时按行区分）；
-- 历史行 NULL 时只能按记录键展示并显式标注歧义，绝不任取一行。
ALTER TABLE field_provenance ADD COLUMN row_index INTEGER;
"""


MIGRATION_21 = """
-- P4 rework F7：模板标签/哈希必须经服务端校验后才可作为固定模板契约
-- 展示。template_verified=1 表示 key/hash 与当前固定模板字节及产物
-- 目标工作表匹配；0 表示显式校验失败（保留原始标签但拒绝展示为契约）；
-- NULL 表示 P4 rework 之前的历史产物（按历史未验证/partial 处理）。
ALTER TABLE task_artifacts ADD COLUMN template_verified INTEGER;
ALTER TABLE task_artifacts ADD COLUMN template_error TEXT;
"""


MIGRATION_22 = """
-- P4 rework F2：已确认批次子任务的**显式离线运行**只读追溯目录。
-- 这些数据不是 task_artifacts/production output，不参与发送/下载/交付；
-- 仅用于证明“确认映射→离线输出→来源/快照/模板”的可审计链。运行记录
-- 只追加、不覆盖；每次运行有独立不可变目录与 manifest，查询时复核。
CREATE TABLE IF NOT EXISTS offline_trace_runs (
    id                  TEXT PRIMARY KEY,
    run_key             TEXT NOT NULL UNIQUE,
    task_id             TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    task_version        INTEGER NOT NULL,
    batch_id            TEXT NOT NULL,
    plan_id             TEXT NOT NULL,
    candidate_key       TEXT NOT NULL,
    source_fingerprint  TEXT,
    snapshot_hash       TEXT NOT NULL,
    snapshot_path       TEXT,
    destination_json    TEXT,
    reference_version   INTEGER,
    reference_sha256    TEXT,
    reference_relative_path TEXT,
    status              TEXT NOT NULL,
    kind                TEXT,
    content_hash        TEXT,
    business_identity   TEXT,
    records_count       INTEGER NOT NULL DEFAULT 0,
    report_sha256       TEXT NOT NULL,
    report_relative_path TEXT NOT NULL,
    manifest_sha256     TEXT NOT NULL,
    directory_relative_path TEXT NOT NULL,
    issues_json         TEXT,
    layout_json         TEXT,
    boundary_before_json TEXT,
    boundary_after_json TEXT,
    state_unchanged     INTEGER NOT NULL,
    task_status_before  TEXT,
    task_status_after   TEXT,
    execution_hold_before INTEGER,
    execution_hold_after INTEGER,
    error               TEXT,
    created_by          TEXT NOT NULL,
    created_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_offline_runs_task
    ON offline_trace_runs(task_id, task_version, created_at);

CREATE TABLE IF NOT EXISTS offline_trace_artifacts (
    run_id              TEXT NOT NULL REFERENCES offline_trace_runs(id)
                        ON DELETE CASCADE,
    artifact_key        TEXT NOT NULL,
    filename            TEXT NOT NULL,
    relative_path       TEXT NOT NULL,
    sha256              TEXT NOT NULL,
    size_bytes          INTEGER NOT NULL,
    template_key        TEXT,
    template_sha256     TEXT,
    template_verified   INTEGER,
    template_error      TEXT,
    PRIMARY KEY (run_id, artifact_key),
    UNIQUE (run_id, relative_path)
);

CREATE TABLE IF NOT EXISTS offline_trace_provenance (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT NOT NULL REFERENCES offline_trace_runs(id)
                ON DELETE CASCADE,
    record_key  TEXT,
    field       TEXT,
    value_json  TEXT,
    source_kind TEXT,
    source_ref_json TEXT,
    mail_id     TEXT,
    row_index   INTEGER,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_offline_provenance_run
    ON offline_trace_provenance(run_id, id);
"""


MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, "initial_schema", MIGRATION_1),
    Migration(2, "additional_indexes", MIGRATION_2),
    Migration(3, "task_version_record_count", MIGRATION_3),
    Migration(4, "machine_reference_destination_scope", MIGRATION_4),
    Migration(5, "machine_special_rule_confirmed", MIGRATION_5),
    Migration(6, "task_retry_budget", MIGRATION_6),
    Migration(7, "outbox_taskless_guidance", MIGRATION_7),
    Migration(8, "lifecycle_reference_authority_import_preview", MIGRATION_8),
    Migration(9, "restored_task_retry_hold", MIGRATION_9),
    Migration(10, "reference_tombstones", MIGRATION_10),
    Migration(11, "confirmed_layouts", MIGRATION_11),
    Migration(12, "task_version_source_mails", MIGRATION_12),
    Migration(13, "task_version_source_mails_accumulate", MIGRATION_13),
    Migration(14, "multi_ticket_batches", MIGRATION_14),
    Migration(15, "batch_task_snapshot_hash", MIGRATION_15),
    Migration(16, "rule_registry_reviews_proposals", MIGRATION_16),
    Migration(17, "mapping_proposal_server_binding", MIGRATION_17),
    Migration(18, "model_jobs_and_proposal_staging", MIGRATION_18),
    Migration(19, "model_job_request_version_authority", MIGRATION_19),
    Migration(20, "artifact_template_and_provenance_row_identity",
              MIGRATION_20),
    Migration(21, "artifact_template_verification", MIGRATION_21),
    Migration(22, "offline_trace_runs", MIGRATION_22),
)

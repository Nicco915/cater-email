"""A5 第二阶段主线集成测试（纯合成、离线、零真实网络、零生产库触碰）。

覆盖（对应 A5 第二阶段任务书 §二.4）：
  1. Grok v6 非阻断发现闭合：PascalCase/大写内置名调用（SystemExit(1)/
     OSError(1)/KeyboardInterrupt(1)/MemoryError(1)/Exception(1)/
     Ellipsis(1)/NotImplemented(1)）经 admit_declarative_rule 全部
     EXECUTABLE_PAYLOAD_REJECTED 且 mapping_rules/rule_reviews 增量为 0；
     Invoice (2)/Invoice(2)/gross.weight/parts_invoice_v1 正常入库；
  2. 规则库与受控执行器核心不变量：os['posix_spawn'](...) 注入、相对路径
     jump/../fresh、祖父级 grandlink/keep/fresh、包内未登记文件与
     symlink 目录全部拒绝；
  3. 可信桥接端到端与不可信声明拒绝：Provenance/simulated 键/
     DECISION_BINDING_MISMATCH/归档 jump/../失败回滚零残留；正例产出
     出口台账表体.xlsx 并 openpyxl 读回校验 H/I/V 列；
  4. Migration 22→23 备份/升级/回退与受保护库防护：默认 Database(path)
     保持 schema_version==22（零自动迁移）；显式 backup_and_upgrade_to_v23
     升级、历史快照兼容、rollback_to_backup 默认 confirm=False 拒绝、
     confirm=True 恢复至 22；硬链接与 chdir 后相对受保护路径仍拒绝；
  5. create_app(service, a5_context=...) Web 集成：默认 None 不挂载 A5
     路由；传入后 GET /api/a5/health /external-tasks /skills 200，无
     CSRF/跨 Origin/非 loopback Host 的 POST 一律 403；
  6. A4 Stage 2 LiveGateway 契约接线端到端（comm_bridge.py）：离线
     LiveStore + LiveGateway（Fake transport，零凭据、零网络）→ allow →
     stage_question → approve → 投递 → 认证用户引用回复 A 写回 a13
     （user_confirmed, simulated=0）→ LiveFeishuToA5Bridge 驱动
     TrustedProductionBridge 完成服务端确认快照与
     BatchOfflineRunner(register_trace=True) 追溯；未审批/错人/撤销后
     回复均被拒绝且零 A5 写入；
  7. Grok 独审阻断项闭合（直接篡改 SQLite 对抗测试）：未审批篡改 sent +
     伪造 remote_id + 借用无关入站行 + HostAPI.submit_answer 无
     feishu_receipt_digest；借用同通道另一题入站行 + 翻转本题绑定状态；
     撤销后用真实 parent=remote_id 回复（网关 IDENTITY_NOT_WHITELISTED）；
     已答复后再 revoke（桥接 LIVE_SCOPE_REVOKED）；调用方传
     register_trace=False（LIVE_TRACE_REQUIRED）——全部抛
     A5LiveBridgeReject 且业务五表增量严格为 0（拒绝审计行如实留痕于
     external_integration_events）。

a13 / a4_comm / live_gateway 为只读参考契约（sources/），本测试仅将其
加入 sys.path 做 duck-typed 联调；主线 src/cater 绝不硬依赖这些包。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
for _extra in (
    REPO_ROOT / "sources" / "a13_state",
    REPO_ROOT / "sources",
    REPO_ROOT / "sources" / "a4_stage2",
    REPO_ROOT / "runtime" / "a1-question-recovery-20261118" / "accepted-s-rework-v1" / "work",
    REPO_ROOT / "runtime" / "a4-comm-entry-20261124",
    REPO_ROOT / "runtime" / "a4-comm-entry-20261124" / "stage2",
):
    if _extra.is_dir() and str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from cater.app.db import Database  # noqa: E402
from cater.app.external import BOUNDARY_FLAGS  # noqa: E402
from cater.app.external.comm_bridge import (A5LiveBridgeReject,  # noqa: E402
                                            LiveFeishuToA5Bridge)
from cater.app.external.config import (IntegrationConfig,  # noqa: E402
                                       IntegrationConfigError)
from cater.app.external.migrations import (A5_TABLES,  # noqa: E402
                                           backup_and_upgrade_to_v23,
                                           list_user_tables,
                                           rollback_to_backup,
                                           upgrade_to_v23)
from cater.app.external.rule_vs_skill import (A5Reject,  # noqa: E402
                                              ControlledSkillExecutor,
                                              EventSink,
                                              SkillPackageRegistry,
                                              admit_declarative_rule)
from cater.app.external.trusted_bridge import (A5BridgeReject,  # noqa: E402
                                               A5ServiceContext,
                                               TrustedProductionBridge)
from cater.app.registry import RuleRegistry  # noqa: E402

from a5kit import (DECL_SHEET, PRICE_SHEET, build_kit_workbook,  # noqa: E402
                   build_synthetic_templates, kit_sha, ledger_rows,
                   make_bridge_fields)
from batchkit import machine_workbook_bytes  # noqa: E402
from helpers import make_config, make_mail  # noqa: E402

ACTOR = "a5-stage2-synthetic"


# ---------------------------------------------------------------------------
# 共享构造
# ---------------------------------------------------------------------------

_DECL_TEMPLATE = {
    "schema_version": 1,
    "candidate_scope_kind": "parts",
    "field_mappings": [
        {"field": "part_no", "role": "detail",
         "op": {"op": "column",
                "column": {"kind": "header", "text": "DESCRIPTION OF GOODS"},
                "rows": {"kind": "explicit", "first": 5, "last": 8}}},
        {"field": "qty", "role": "detail",
         "op": {"op": "column", "column": {"kind": "index", "index": 8},
                "rows": {"kind": "explicit", "first": 5, "last": 8}}},
    ],
    "identity_links": [],
    "profile_refs": ["parts_invoice_kit_v1"],
    "identity_strategy": "row_keyed",
}


def _build_a5_context(service, *, enabled: bool = True):
    """在既有 AppService（v22 库）上显式升级 v23 并组装 A5 服务上下文。"""
    icfg = IntegrationConfig(external_integration_enabled=enabled)
    upgrade_to_v23(service.db, config=icfg)
    events = EventSink(service.db)
    skill_registry = SkillPackageRegistry(service.db, service.logger)
    ctx = A5ServiceContext(
        integration_config=icfg, app_config=service.config, db=service.db,
        batches=service.batches, source_reviews=service.source_reviews,
        references=service.references, tasks_repo=service.tasks,
        logger=service.logger, skill_registry=skill_registry, events=events)
    return SimpleNamespace(icfg=icfg, ctx=ctx, events=events,
                           skill_registry=skill_registry,
                           executor=ControlledSkillExecutor(
                               icfg, skill_registry, events=events))


@pytest.fixture
def a5(service):
    return _build_a5_context(service)


@pytest.fixture
def templates(tmp_path, monkeypatch):
    """纯合成核心输出模板（CATER_TEMPLATE_DIR 指向，绝不使用生产模板）。"""
    directory = build_synthetic_templates(tmp_path / "a5-synth-templates")
    monkeypatch.setenv("CATER_TEMPLATE_DIR", str(directory))
    return directory


class A13World:
    """a13 状态层世界（任务/修订/问题/答复契约，只读参考包）。"""

    def __init__(self, base: Path):
        from a13.executor import FakeExecutor
        from a13.hostapi import HostAPI, HostChannel
        from a13.store import Store
        from a13.surface import AgentSurface
        base = Path(base)
        base.mkdir(parents=True, exist_ok=True)
        self.a13 = Store(str(base / "a13.sqlite3"))
        self.channel = HostChannel(actor="a5-host")
        self.host_api = HostAPI(self.a13, FakeExecutor(str(base / "exec")),
                                self.channel)
        self.surface = AgentSurface(self.a13)
        self._seq = 0

    def enter_workbook_task(self, wb: Path):
        self._seq += 1
        nonce = f"{self._seq}-{time.time_ns()}"
        sha = kit_sha(wb)
        manifest = [{"asset_id": Path(wb).name, "path": Path(wb).name,
                     "sha256": sha}]
        task_id, rev, created = self.host_api.enter_task(
            self.channel, mode="business", asset_manifest=manifest,
            dependency_pins={"a5_phase": BOUNDARY_FLAGS["a5_phase"],
                             "transport": "synthetic-upload",
                             "nonce": nonce},
            plan_version="a5-stage2-v1",
            plan_digest=hashlib.sha256(
                f"a5-stage2-plan:{nonce}".encode()).hexdigest())
        assert created
        rev_row = self.a13.one(
            "SELECT * FROM revision WHERE task_id=? AND rev_no=?",
            (task_id, rev))
        return task_id, rev, rev_row["source_hash"]

    def ask_sheet_roles(self, task_id: str, rev_no: int) -> str:
        return self.surface.request_business_answer(
            task_id=task_id, rev_no=rev_no, ticket_id="A5-001",
            category="INVOICE_SHEET_CONFLICT",
            evidence_ref="a5/bridge-preview",
            proposal_summary="双发票页角色确认：A='Invoice ' 为价格页；"
                             "B='Invoice  (2)' 为价格页",
            allowed_options=["A", "B"], affected_assets=[])

    def confirm_answer(self, qid: str, *, simulated: bool = False,
                       mode: str = "user_confirmed", answer: str = "A") -> str:
        return self.host_api.submit_answer(
            self.channel, qid, raw_answer=answer,
            structured={"decision_mode": mode, "option": answer},
            simulated=simulated, declared_ticket="A5-001")

    def close(self):
        self.a13.close()


@pytest.fixture
def a13_factory(tmp_path):
    worlds = []

    def make(name: str) -> A13World:
        world = A13World(tmp_path / name)
        worlds.append(world)
        return world

    yield make
    for world in worlds:
        world.close()


def _rule_table_counts(db):
    return (int(db.scalar("SELECT COUNT(*) FROM mapping_rules") or 0),
            int(db.scalar("SELECT COUNT(*) FROM rule_reviews") or 0))


def _admit(registry, key, *, description="", template=None, actor=ACTOR,
           reason="合成验证：声明式规则登记"):
    from cater.app.registry import current_pins
    return admit_declarative_rule(
        registry, rule_key=key,
        template=template if template is not None else _DECL_TEMPLATE,
        applies_to={"kind": "parts"}, actor=actor, reason=reason,
        description=description,
        profile_pins=current_pins(["parts_invoice_kit_v1"]))


# ---------------------------------------------------------------------------
# 1. Grok v6 发现闭合：PascalCase 内置名调用全部拒绝，正例零误伤
# ---------------------------------------------------------------------------

_PASCAL_BUILTIN_CALLS = ("SystemExit(1)", "OSError(1)", "KeyboardInterrupt(1)",
                         "MemoryError(1)", "Exception(1)", "Ellipsis(1)",
                         "NotImplemented(1)")


def test_grok_v6_pascalcase_builtins_rejected(a5):
    registry = RuleRegistry(a5.ctx.db, a5.ctx.logger)
    before = _rule_table_counts(a5.ctx.db)
    for index, payload in enumerate(_PASCAL_BUILTIN_CALLS):
        with pytest.raises(A5Reject) as excinfo:
            _admit(registry, f"a5_v6_probe_{index}", description=payload)
        assert excinfo.value.code == "EXECUTABLE_PAYLOAD_REJECTED", payload
        assert _rule_table_counts(a5.ctx.db) == before, payload


def test_grok_v6_legitimate_values_still_admitted(a5):
    registry = RuleRegistry(a5.ctx.db, a5.ctx.logger)
    before = _rule_table_counts(a5.ctx.db)
    legit = {"a5_sheet_suffix_spaced": "Invoice (2)",
             "a5_sheet_suffix_compact": "Invoice(2)",
             "a5_plain_attribute": "gross.weight",
             "a5_profile_name": "parts_invoice_v1"}
    for key, description in legit.items():
        rule = _admit(registry, key, description=description)
        assert rule.get("status") == "draft", (key, rule.get("status"))
        stored = registry.require_rule(key, 1)
        assert stored["status"] == "draft"
    after = _rule_table_counts(a5.ctx.db)
    assert after[0] - before[0] == len(legit)
    assert after[1] - before[1] == len(legit)


# ---------------------------------------------------------------------------
# 2. 规则库与受控执行器核心不变量
# ---------------------------------------------------------------------------

SKILL_ENTRY_SRC = '''"""合成整机固定包受控入口（纯合成）。"""
import hashlib
import json
import pathlib
import sys

inp = pathlib.Path(sys.argv[1])
out = pathlib.Path(sys.argv[2])
data_file = inp / "machine.json"
data = json.loads(data_file.read_text(encoding="utf-8"))
result = {
    "package": "machine-1433-confirmed",
    "model": data["model"],
    "records": len(data["serials"]),
    "input_sha256": hashlib.sha256(data_file.read_bytes()).hexdigest(),
    "output_marker": "synthetic",
}
(out / "machine_result.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True),
    encoding="utf-8")
print("machine-1433-confirmed ok")
'''


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _build_machine_package(base: Path):
    pkg = base / "machine-1433-confirmed"
    (pkg / "data").mkdir(parents=True, exist_ok=True)
    entry = pkg / "run_machine_1433.py"
    entry.write_text(SKILL_ENTRY_SRC, encoding="utf-8")
    data = pkg / "data" / "machine_1433.json"
    data.write_text(json.dumps(
        {"model": "SYNTH-1433", "serials": ["SN-1433-001", "SN-1433-002"]},
        ensure_ascii=False), encoding="utf-8")
    files = {"run_machine_1433.py": _sha256_file(entry),
             "data/machine_1433.json": _sha256_file(data)}
    return pkg, files


def _register_enabled(registry, package_id, version, files, entrypoint):
    registry.register(package_id=package_id, version=version,
                      entrypoint=entrypoint, files=files,
                      manifest={"handler": "restricted_subprocess_py"},
                      actor=ACTOR, reason="合成验证：受控包登记")
    registry.review(package_id=package_id, version=version, action="review",
                    actor=ACTOR, reason="合成验证：审核")
    registry.review(package_id=package_id, version=version, action="enable",
                    actor=ACTOR, reason="合成验证：启用")


def _readonly_tree(root: Path) -> None:
    for p in sorted(root.rglob("*")):
        os.chmod(p, 0o444 if p.is_file() else 0o555)
    os.chmod(root, 0o555)


def _restore_tree(root: Path) -> None:
    for p in sorted(root.rglob("*")):
        try:
            os.chmod(p, 0o755)
        except OSError:
            pass
    try:
        os.chmod(root, 0o755)
    except OSError:
        pass


def test_subscript_call_injection_rejected(a5):
    registry = RuleRegistry(a5.ctx.db, a5.ctx.logger)
    before = _rule_table_counts(a5.ctx.db)
    for index, payload in enumerate((
            "os['posix_spawn']('/bin/echo', [])",
            "(os)['posix_spawnp']('/bin/echo', [])",
            "[os['system']][0]('id')")):
        with pytest.raises(A5Reject) as excinfo:
            _admit(registry, f"a5_subscript_probe_{index}",
                   description=payload)
        assert excinfo.value.code == "EXECUTABLE_PAYLOAD_REJECTED", payload
    assert _rule_table_counts(a5.ctx.db) == before


def test_skill_executor_positive_and_path_invariants(a5, tmp_path):
    pkg, files = _build_machine_package(tmp_path / "pkgs")
    _register_enabled(a5.skill_registry, "machine-1433-confirmed", 1, files,
                      "run_machine_1433.py")
    in_dir = tmp_path / "skill-in"
    in_dir.mkdir()
    (in_dir / "machine.json").write_text(
        json.dumps({"model": "SYNTH-1433",
                    "serials": ["SN-1433-001"]}), encoding="utf-8")
    _readonly_tree(in_dir)
    try:
        # 正例：全量校验通过后受控执行
        result = a5.executor.execute(
            "machine-1433-confirmed", 1, package_root=pkg, input_dir=in_dir,
            output_dir=tmp_path / "skill-out-ok", actor=ACTOR)
        assert result["status"] == "ready"
        marker = json.loads(
            (tmp_path / "skill-out-ok" / "machine_result.json").read_text(
                encoding="utf-8"))
        assert marker["output_marker"] == "synthetic"

        # 相对路径 jump/../fresh：原始组件含 .. 一律拒绝，两侧零写入
        rel_base = tmp_path / "rel"
        real = rel_base / "real"
        work = rel_base / "work"
        real.mkdir(parents=True)
        work.mkdir(parents=True)
        (work / "jump").symlink_to(real, target_is_directory=True)
        cwd = os.getcwd()
        try:
            os.chdir(work)
            with pytest.raises(A5Reject) as excinfo:
                a5.executor.execute(
                    "machine-1433-confirmed", 1, package_root=pkg,
                    input_dir=in_dir, output_dir=Path("jump/../fresh"),
                    actor=ACTOR)
            assert excinfo.value.code == "OUTPUT_SYMLINK"
        finally:
            os.chdir(cwd)
        assert not (rel_base / "fresh").exists()
        assert not (work / "fresh").exists()
        assert not (real / "fresh").exists()

        # 祖父级符号链接 grandlink/keep/fresh：全祖先检查拒绝，链接侧零写入
        outside = tmp_path / "grand" / "outside"
        (outside / "keep").mkdir(parents=True)
        grandlink = tmp_path / "grand" / "grandlink"
        grandlink.symlink_to(outside, target_is_directory=True)
        with pytest.raises(A5Reject) as excinfo:
            a5.executor.execute(
                "machine-1433-confirmed", 1, package_root=pkg,
                input_dir=in_dir, output_dir=grandlink / "keep" / "fresh",
                actor=ACTOR)
        assert excinfo.value.code == "OUTPUT_SYMLINK"
        assert not (outside / "keep" / "fresh").exists()

        # 包内清单外未登记文件拒绝
        untracked = pkg / "untracked.py"
        untracked.write_text("print('FROM_UNTRACKED')", encoding="utf-8")
        try:
            with pytest.raises(A5Reject) as excinfo:
                a5.executor.execute(
                    "machine-1433-confirmed", 1, package_root=pkg,
                    input_dir=in_dir, output_dir=tmp_path / "skill-out-x1",
                    actor=ACTOR)
            assert excinfo.value.code == "SKILL_UNTRACKED_FILES"
        finally:
            untracked.unlink()
        assert not (tmp_path / "skill-out-x1").exists()
    finally:
        _restore_tree(in_dir)


def test_skill_package_symlink_dir_rejected(a5, tmp_path):
    pkg = tmp_path / "pkg-linkdir"
    pkg.mkdir(parents=True)
    entry = pkg / "run_machine_1433.py"
    entry.write_text(SKILL_ENTRY_SRC, encoding="utf-8")
    hidden = tmp_path / "hidden-out"
    hidden.mkdir()
    (hidden / "hidden.py").write_text("print('FROM_HIDDEN')",
                                      encoding="utf-8")
    (pkg / "linkdir").symlink_to(hidden, target_is_directory=True)
    _register_enabled(a5.skill_registry, "f3-probe-pkg", 1,
                      {"run_machine_1433.py": _sha256_file(entry)},
                      "run_machine_1433.py")
    in_dir = tmp_path / "skill-in2"
    in_dir.mkdir()
    (in_dir / "machine.json").write_text("{}", encoding="utf-8")
    _readonly_tree(in_dir)
    try:
        with pytest.raises(A5Reject) as excinfo:
            a5.executor.execute("f3-probe-pkg", 1, package_root=pkg,
                                input_dir=in_dir,
                                output_dir=tmp_path / "skill-out-linkdir",
                                actor=ACTOR)
        assert excinfo.value.code == "SKILL_PACKAGE_SYMLINK"
    finally:
        _restore_tree(in_dir)
    assert not (tmp_path / "skill-out-linkdir").exists()


# ---------------------------------------------------------------------------
# 3. 可信桥接端到端与不可信声明拒绝
# ---------------------------------------------------------------------------

def _bridge_request(task_id, rev, source_sha, fields):
    return {"external_task_id": task_id, "rev_no": rev,
            "source_sha256": source_sha,
            "candidate_source": dict(fields["candidate_source"]),
            "residues": list(fields["residues"]),
            "historical_bl": dict(fields["historical_bl"])}


def _zero_write_counts(db):
    return {name: int(db.scalar(f"SELECT COUNT(*) FROM {name}") or 0)
            for name in ("external_task_links", "offline_trace_runs",
                         "tasks", "mail_batches", "mail_messages")}


def test_trusted_bridge_end_to_end_ledger(a5, a13_factory, tmp_path,
                                          templates):
    wb = tmp_path / "kit" / "a5_kit.xlsx"
    build_kit_workbook(wb)
    archive = tmp_path / "kit" / "archive"
    archive.mkdir(parents=True)
    (archive / wb.name).write_bytes(wb.read_bytes())
    a13w = a13_factory("bridge-ok-a13")
    task_id, rev, source_sha = a13w.enter_workbook_task(wb)
    qid = a13w.ask_sheet_roles(task_id, rev)
    a13w.confirm_answer(qid)
    fields = make_bridge_fields(wb)

    bridge = TrustedProductionBridge(a5.icfg, a13w.a13, ctx=a5.ctx)
    result = bridge.admit_and_execute_external_task(
        external_request=_bridge_request(task_id, rev, source_sha, fields),
        archive_dir=archive, output_dir=tmp_path / "kit" / "offline-output",
        actor=ACTOR)
    assert result["ok"] is True
    link = result["link"]
    assert link["external_task_id"] == task_id
    assert link["prod_task_id"] == result["prod_task_id"]
    assert link["offline_run_id"] == result["offline_run_id"]
    assert len(result["trusted_hash"]) == 64
    verify = a5.ctx.db and a5.ctx.batches.verify_batch_task_snapshot(
        result["prod_task_id"])
    assert verify.get("ok") is True
    assert verify.get("trusted_hash") == result["trusted_hash"]
    # openpyxl 读回出口台账 4 行 H/I/V 精确一致
    rows = ledger_rows(result["report"])
    assert len(rows) == 4
    # 执行边界：hold 保持、outbox=0、trace 已登记
    assert result["boundary"]["execution_hold"] is True
    assert int(result["boundary"]["outbox"]) == 0
    assert int(a5.ctx.db.scalar(
        "SELECT COUNT(*) FROM offline_trace_runs") or 0) == 1
    assert int(a5.ctx.db.scalar(
        "SELECT COUNT(*) FROM external_task_links") or 0) == 1
    event_types = {e["event_type"] for e in a5.events.buffer}
    assert {"external_task_verified", "external_task_executed"} \
        <= event_types


def test_trusted_bridge_rejections_zero_residue(service_factory, tmp_path,
                                                a13_factory):
    reject_service = service_factory(make_config(tmp_path / "reject-world"))
    ra5 = _build_a5_context(reject_service)
    wb = tmp_path / "rkit" / "a5_kit.xlsx"
    build_kit_workbook(wb)
    a13w = a13_factory("bridge-reject-a13")
    fields = make_bridge_fields(wb)
    archive = tmp_path / "rkit" / "archive"
    archive.mkdir(parents=True)
    (archive / wb.name).write_bytes(wb.read_bytes())

    def attempt(*, mutate=None, simulated=False,
                mode="user_confirmed", answer="A", archive_dir=archive):
        task_id, rev, source_sha = a13w.enter_workbook_task(wb)
        qid = a13w.ask_sheet_roles(task_id, rev)
        a13w.confirm_answer(qid, simulated=simulated, mode=mode,
                            answer=answer)
        request = _bridge_request(task_id, rev, source_sha, fields)
        if mutate is not None:
            mutate(request)
        bridge = TrustedProductionBridge(ra5.icfg, a13w.a13, ctx=ra5.ctx)
        with pytest.raises(A5BridgeReject) as excinfo:
            bridge.admit_and_execute_external_task(
                external_request=request, archive_dir=archive_dir,
                output_dir=tmp_path / f"rkit-out-{time.time_ns()}",
                actor=ACTOR)
        return excinfo.value

    # 不可信声明字段（含 simulated 键）一律拒绝
    exc = attempt(mutate=lambda r: r.update({"Provenance": {"forged": True}}))
    assert exc.code == "UNTRUSTED_CLAIM_REJECTED"
    exc = attempt(mutate=lambda r: r.update({"simulated": 1}))
    assert exc.code == "UNTRUSTED_CLAIM_REJECTED"
    exc = attempt(mutate=lambda r: r.update({"simulated": 0}))
    assert exc.code == "UNTRUSTED_CLAIM_REJECTED"
    # 服务端绑定：答复 B 但请求传 A 侧表名 → 拒绝
    exc = attempt(answer="B")
    assert exc.code == "DECISION_BINDING_MISMATCH"
    # simulated=1 决定拒绝
    exc = attempt(simulated=True)
    assert exc.code == "DECISION_SIMULATED"
    # historical_simulation 决定拒绝
    exc = attempt(mode="historical_simulation")
    assert exc.code == "DECISION_MODE_INVALID"
    # 归档相对路径 jump/.. 词法折叠绕过拒绝（不返回链接另一侧字节）
    rel_real = tmp_path / "arc-rel-real"
    rel_real.mkdir()
    (rel_real / wb.name).write_bytes(wb.read_bytes())
    rel_work = tmp_path / "arc-rel-work"
    rel_work.mkdir()
    (rel_work / "jump").symlink_to(rel_real, target_is_directory=True)
    cwd = os.getcwd()
    try:
        os.chdir(rel_work)
        exc = attempt(archive_dir=Path("jump/.."))
        assert exc.code == "ARCHIVE_INVALID"
    finally:
        os.chdir(cwd)
    # 失败路径零写入残留：historical_bl.cell=Z99 在 import 后失败 → 回滚
    exc = attempt(mutate=lambda r: r["historical_bl"].update({"cell": "Z99"}))
    assert exc.code == "VALIDATION_ERROR"
    counts = _zero_write_counts(reject_service.db)
    assert all(v == 0 for v in counts.values()), counts
    failed_events = [e for e in ra5.events.buffer
                     if e["event_type"] == "external_task_failed"]
    assert len(failed_events) == 1


# ---------------------------------------------------------------------------
# 4. Migration 22→23 备份/升级/回退与受保护库防护
# ---------------------------------------------------------------------------

def _single_ticket_machine_mail() -> bytes:
    header = ("<td>MSO</td><td>Serial Number</td><td>Total Sales Price</td>"
              "<td>Dealer Code</td><td>Dealer Order</td><td>Order</td>"
              "<td>Material</td>")
    cells = ("<td>MSOA1</td><td>S000001</td><td>1000</td><td>DCA1</td>"
             "<td>DOA1</td><td>ORDA1</td><td>TESTMODEL</td>")
    html = ("<html><body><p>一票整机订单。</p><table>"
            f"<tr>{header}</tr><tr>{cells}</tr></table></body></html>")
    attachments = (("a-invoice.xlsx",
                    machine_workbook_bytes("INV-A-001", "MSOA1", "S000001",
                                           1000)),)
    return make_mail(sender="tester@example.com", subject="整机发票",
                     text="见附件。", html=html, attachments=attachments)


def test_default_database_stays_v22_zero_auto_migration(tmp_path):
    from cater.app.migrations import MIGRATIONS
    assert max(m.version for m in MIGRATIONS) == 22
    assert all(m.version != 23 for m in MIGRATIONS)
    db = Database(str(tmp_path / "fresh.sqlite3"))
    try:
        assert db.schema_version() == 22
        tables = set(list_user_tables(db))
        assert not (set(A5_TABLES) & tables)
    finally:
        db.close()


def test_migration_23_backup_upgrade_rollback(service, tmp_path):
    icfg = IntegrationConfig(external_integration_enabled=True)
    # v22 下历史数据：导入并确认一票整机批次（含确认快照）
    result = service.batches.import_eml_bytes(
        _single_ticket_machine_mail(), filename="m.eml", actor="tester")
    batch = result["batch"]
    plan = result["plan"]
    keys = [c["candidate_id"] for c in result["preview"]["candidates"]]
    assert len(keys) == 1
    outcome = service.batches.confirm_and_create(
        batch["id"], plan_id=plan["id"],
        fingerprint=plan["source_fingerprint"],
        selected=keys, exclusions={}, actor="confirmer")
    task_id = outcome["tasks"][0]["task_id"]
    verify_before = service.batches.verify_batch_task_snapshot(task_id)
    assert verify_before.get("ok") is True

    assert service.db.schema_version() == 22
    tables_before = list_user_tables(service.db)
    counts_before = {t: service.db.scalar(f"SELECT COUNT(*) FROM {t}")
                     for t in tables_before if t != "schema_migrations"}

    upgraded = backup_and_upgrade_to_v23(service.maintenance, service.db,
                                         config=icfg)
    backup_path = upgraded["backup_path"]
    assert Path(backup_path).is_file()
    assert upgraded["backup_verification"]["ok"] is True
    assert upgraded["backup_verification"]["schema_version"] == 22
    assert service.db.schema_version() == 23
    assert sorted(upgraded["added_tables"]) == sorted(A5_TABLES)
    assert set(tables_before).issubset(set(list_user_tables(service.db)))
    assert all(service.db.scalar(f"SELECT COUNT(*) FROM {t}") == n
               for t, n in counts_before.items())

    # v23 下历史快照兼容（trusted_hash 不变）
    verify_after = service.batches.verify_batch_task_snapshot(task_id)
    assert verify_after.get("ok") is True
    assert verify_after.get("trusted_hash") == verify_before.get(
        "trusted_hash")

    # 回退：confirm=False / 默认参数一律拒绝（fail-closed）
    with pytest.raises(IntegrationConfigError) as excinfo:
        rollback_to_backup(service.maintenance, backup_path, confirm=False)
    assert excinfo.value.code == "RESTORE_CONFIRM_REQUIRED"
    with pytest.raises(IntegrationConfigError) as excinfo:
        rollback_to_backup(service.maintenance, backup_path)
    assert excinfo.value.code == "RESTORE_CONFIRM_REQUIRED"

    # 回退：confirm=True 恢复至 22，历史无损
    rolled = rollback_to_backup(service.maintenance, backup_path,
                                confirm=True)
    assert rolled["schema_version"] == 22
    assert rolled["quick_check"] == "ok"
    assert rolled["a5_tables_present"] == []
    assert set(list_user_tables(service.db)) == set(tables_before)
    verify_final = service.batches.verify_batch_task_snapshot(task_id)
    assert verify_final.get("ok") is True
    assert verify_final.get("trusted_hash") == verify_before.get(
        "trusted_hash")


def test_protected_db_paths_hardlink_and_chdir(tmp_path):
    import gc
    import sqlite3 as _sq
    protected = tmp_path / "protected-prod"
    protected.mkdir()
    decoy = protected / "cater.sqlite3"
    decoy_db = Database(str(decoy))
    assert decoy_db.schema_version() == 22
    decoy_db.close()
    decoy_db = None
    gc.collect()
    probe = _sq.connect(str(decoy))
    probe.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    probe.close()

    def snapshot():
        return {str(p.relative_to(protected)): _sha256_file(p)
                for p in sorted(protected.rglob("*")) if p.is_file()}

    before = snapshot()
    cfg = IntegrationConfig(external_integration_enabled=True)
    cfg.register_protected_db_path(str(protected))
    assert cfg.is_protected_db_path(str(decoy)) == "DB_PATH_PROTECTED"

    outside = tmp_path / "outside"
    outside.mkdir()
    # symlink 指向受保护库：解析后命中
    link = outside / "prod-link.sqlite3"
    link.symlink_to(decoy)
    assert cfg.is_protected_db_path(str(link)) == "DB_PATH_PROTECTED"
    # 硬链接同 inode 异名：身份核对命中，迁移 fail-closed 零触碰
    hard = outside / "prod-hardlink.sqlite3"
    os.link(str(decoy), str(hard))
    assert cfg.is_protected_db_path(str(hard)) == "DB_PATH_PROTECTED"
    hard_db = Database(str(hard))
    try:
        with pytest.raises(IntegrationConfigError) as excinfo:
            upgrade_to_v23(hard_db, config=cfg)
        assert excinfo.value.code == "DB_PATH_PROTECTED"
    finally:
        hard_db.close()
    check = Database(str(decoy))
    try:
        assert check.schema_version() == 22
    finally:
        check.close()
    hard.unlink()

    # 相对路径注册后 os.chdir() 漂移封堵
    cfg_rel = IntegrationConfig(external_integration_enabled=True)
    cwd = os.getcwd()
    try:
        os.chdir(tmp_path)
        cfg_rel.register_protected_db_path("protected-prod")
        os.chdir("/")
        assert cfg_rel.is_protected_db_path(str(decoy)) == "DB_PATH_PROTECTED"
    finally:
        os.chdir(cwd)
    # 不存在的“生产库”路径 fail-closed
    with pytest.raises(IntegrationConfigError) as excinfo:
        IntegrationConfig().assert_db_allowed(
            str(tmp_path / "ghost" / "missing.sqlite3"))
    assert excinfo.value.code == "DB_PATH_NOT_FOUND"
    assert snapshot() == before


# ---------------------------------------------------------------------------
# 5. create_app(service, a5_context=...) Web 集成
# ---------------------------------------------------------------------------

def test_create_app_default_none_mounts_no_a5_routes(service):
    from fastapi.testclient import TestClient

    from cater.app.web import create_app
    app = create_app(service)
    client = TestClient(app, base_url="http://127.0.0.1")
    assert client.get("/api/a5/health").status_code == 404
    assert client.get("/external-tasks").status_code == 404
    assert client.get("/skills").status_code == 404
    # 既有端点不受影响
    assert client.get("/").status_code == 200


def test_create_app_with_a5_context_routes_and_csrf(service, a5, tmp_path):
    from fastapi.testclient import TestClient

    from cater.app.web import create_app
    from cater.app.web.security import COOKIE_NAME
    pkg, files = _build_machine_package(tmp_path / "web-pkgs")
    a5.skill_registry.register(
        package_id="machine-1433-confirmed", version=1,
        entrypoint="run_machine_1433.py", files=files,
        manifest={"handler": "restricted_subprocess_py"},
        actor=ACTOR, reason="Web 集成测试合成包")

    app = create_app(service, a5_context=a5.ctx)
    client = TestClient(app, base_url="http://127.0.0.1")

    health = client.get("/api/a5/health")
    assert health.status_code == 200
    body = health.json()
    assert body["ok"] is True
    assert body["schema_version"] == 23
    assert body["external_integration_enabled"] is True
    assert not any(body["permission_redlines"].values())
    assert body["skill_packages"] == 1
    assert client.get("/external-tasks").status_code == 200
    assert client.get("/external-tasks").json()["items"] == []
    skills = client.get("/skills")
    assert skills.status_code == 200
    assert any(p["package_id"] == "machine-1433-confirmed"
               for p in skills.json()["items"])

    cookie = client.cookies.get(COOKIE_NAME)
    session = app.state.session_signer.load(cookie)
    csrf = session.get("csrf")
    assert csrf

    # 缺 CSRF → 403
    r = client.post("/skills/machine-1433-confirmed/1/review",
                    data={"action": "review", "actor": ACTOR,
                          "reason": "x"},
                    headers={"origin": "http://127.0.0.1"})
    assert r.status_code == 403
    # 错误 CSRF → 403
    r = client.post("/skills/machine-1433-confirmed/1/review",
                    data={"action": "review", "actor": ACTOR, "reason": "x",
                          "csrf_token": "wrong-token"},
                    headers={"origin": "http://127.0.0.1"})
    assert r.status_code == 403
    # 跨站 Origin → 403
    r = client.post("/skills/machine-1433-confirmed/1/review",
                    data={"action": "review", "actor": ACTOR, "reason": "x",
                          "csrf_token": csrf},
                    headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    # 非 loopback Host → 拒绝（冻结中间件 fail-closed）
    r = client.post("/skills/machine-1433-confirmed/1/review",
                    data={"action": "review", "actor": ACTOR, "reason": "x",
                          "csrf_token": csrf},
                    headers={"host": "evil.example"})
    assert r.status_code in (400, 403)
    # 全部拒绝零状态变更
    assert a5.skill_registry.require(
        "machine-1433-confirmed", 1)["status"] == "draft"
    # 合法 cookie+CSRF+loopback → 200
    r = client.post("/skills/machine-1433-confirmed/1/review",
                    data={"action": "review", "actor": ACTOR,
                          "reason": "合成验证：Web 审核", "csrf_token": csrf},
                    headers={"origin": "http://127.0.0.1"})
    assert r.status_code == 200
    assert r.json()["package"]["status"] == "reviewed"
    # 一键停用端点：合法请求生效并如实反映
    r = client.post("/integration/toggle",
                    data={"enabled": "false", "actor": ACTOR,
                          "reason": "合成验证：一键停用", "csrf_token": csrf},
                    headers={"origin": "http://127.0.0.1"})
    assert r.status_code == 200
    assert r.json()["external_integration_enabled"] is False
    assert client.get("/api/a5/health").json()[
        "external_integration_enabled"] is False


# ---------------------------------------------------------------------------
# 6. A4 Stage 2 LiveGateway 契约接线端到端（comm_bridge.py）
# ---------------------------------------------------------------------------

class _NoEmailTransport:
    """邮件兜底在本组测试中绝不使用（零网络）。"""

    def is_available(self):
        return False

    def send_question(self, **kwargs):
        raise RuntimeError("本测试不使用邮件兜底")


def _live_world(tmp_path, a13w):
    from a4_comm.config import CommConfig
    from a4_comm.feishu_adapter import FakeFeishuTransport
    from live_gateway import LiveGateway, LiveStore
    base = tmp_path / "live"
    base.mkdir(parents=True, exist_ok=True)
    store = LiveStore(str(base / "comm.sqlite3"))
    cfg4 = CommConfig()
    feishu = FakeFeishuTransport()
    gateway = LiveGateway(app_id="cli_synthetic_a5", config=cfg4,
                          comm_store=store, a13_store=a13w.a13,
                          host_api=a13w.host_api,
                          host_channel=a13w.channel,
                          feishu_transport=feishu,
                          email_transport=_NoEmailTransport())
    return SimpleNamespace(store=store, cfg4=cfg4, feishu=feishu,
                           gateway=gateway, base=base)


def test_live_gateway_contract_bridge_end_to_end(a5, a13_factory, tmp_path,
                                                 templates):
    from live_gateway import Reply
    tenant, user, chat = "tenant-synth-001", "ou-user-001", "oc-chat-001"
    approver = "ou-approver-001"
    a13w = a13_factory("live-a13")
    live = _live_world(tmp_path, a13w)
    gw = live.gateway
    gw.allow(tenant, user, chat)
    live.cfg4.add_feishu_user(approver, chat)

    wb = tmp_path / "lkit" / "a5_kit.xlsx"
    build_kit_workbook(wb)
    archive = tmp_path / "lkit" / "archive"
    archive.mkdir(parents=True)
    (archive / wb.name).write_bytes(wb.read_bytes())
    fields = make_bridge_fields(wb)
    bridge = TrustedProductionBridge(a5.icfg, a13w.a13, ctx=a5.ctx,
                                     source_channel="a13-feishu-live")
    live_bridge = LiveFeishuToA5Bridge(a5.icfg, live_gateway=gw,
                                       a13_store=a13w.a13, bridge=bridge)

    task_id, rev, source_sha = a13w.enter_workbook_task(wb)
    qid = a13w.ask_sheet_roles(task_id, rev)
    staged = gw.stage_question(
        tenant=tenant, chat=chat, recipient=user, task_id=task_id,
        rev_no=rev, question_id=qid, source_sha256=source_sha,
        content="票 A5-001：双发票页角色确认。A='Invoice '；"
                "B='Invoice  (2)'。",
        expires_at=time.time() + 3600)
    assert staged.get("ok") is True
    outbox_id = staged["outbox_ids"][0]

    # 未审批：投递拒绝；桥接拒绝且零 A5 写入
    early = gw.deliver_outbox(outbox_id)
    assert early.get("error_code") == "NOT_APPROVED"
    with pytest.raises(A5LiveBridgeReject) as excinfo:
        live_bridge.admit_and_execute(
            external_task_id=task_id, rev_no=rev, source_sha256=source_sha,
            question_id=qid, archive_dir=archive,
            output_dir=tmp_path / "lkit" / "out-early",
            candidate_source=fields["candidate_source"],
            residues=fields["residues"], historical_bl=fields["historical_bl"],
            actor=ACTOR)
    assert excinfo.value.code == "LIVE_ANSWER_NOT_CONFIRMED"
    assert _zero_write_counts(a5.ctx.db)["external_task_links"] == 0

    # 人工审批 → 投递（fake transport，零网络零凭据）
    appr = gw.approve_outbound(outbox_id, approver)
    assert appr.get("ok") is True
    dlv = gw.deliver_outbox(outbox_id)
    assert dlv.get("status") == "sent"
    remote_id = dlv["message_id"]

    # 错人：非白名单发送者 / 白名单但非收件人均拒绝
    wrong = gw.answer(Reply(tenant=tenant, sender="ou-intruder", chat=chat,
                            message_id="om-bad-1", parent=remote_id,
                            text="A"))
    assert wrong.get("ok") is not True
    assert wrong.get("error_code") == "IDENTITY_NOT_WHITELISTED"
    gw.allow(tenant, "ou-other", chat)
    wrong2 = gw.answer(Reply(tenant=tenant, sender="ou-other", chat=chat,
                             message_id="om-bad-2", parent=remote_id,
                             text="A"))
    assert wrong2.get("ok") is not True
    assert wrong2.get("error_code") == "RECIPIENT_MISMATCH"
    assert _zero_write_counts(a5.ctx.db)["external_task_links"] == 0

    # 认证用户引用回复 A → 写回 a13（user_confirmed, simulated=0）
    ok = gw.answer(Reply(tenant=tenant, sender=user, chat=chat,
                         message_id="om-ok-1", parent=remote_id, text="A"))
    assert ok.get("ok") is True
    decision = a13w.a13.one(
        "SELECT * FROM decision WHERE question_id=? AND state='active'",
        (qid,))
    assert decision is not None and int(decision["simulated"]) == 0
    structured = json.loads(decision["structured"] or "{}")
    assert structured.get("decision_mode") == "user_confirmed"
    assert structured.get("option") == "A"

    # 桥接驱动 TrustedProductionBridge 完成确认事务/快照/追溯
    result = live_bridge.admit_and_execute(
        external_task_id=task_id, rev_no=rev, source_sha256=source_sha,
        question_id=qid, archive_dir=archive,
        output_dir=tmp_path / "lkit" / "out-ok",
        candidate_source=fields["candidate_source"],
        residues=fields["residues"], historical_bl=fields["historical_bl"],
        actor=ACTOR)
    assert result["ok"] is True
    assert result["live"]["remote_id"] == remote_id
    assert result["live"]["authoritative_option"] == "A"
    assert result["link"]["external_task_id"] == task_id
    assert result["offline_run_id"]
    rows = ledger_rows(result["report"])
    assert len(rows) == 4
    assert result["boundary"]["execution_hold"] is True
    assert int(result["boundary"]["outbox"]) == 0
    links_after_ok = _zero_write_counts(a5.ctx.db)
    assert links_after_ok["external_task_links"] == 1
    assert links_after_ok["offline_trace_runs"] == 1

    # 撤销后回复：第二票走完投递后撤销白名单，用真实 parent=remote_id
    # 引用回复仍被网关拒绝（IDENTITY_NOT_WHITELISTED），桥接零新增 A5 写入
    task2, rev2, sha2 = a13w.enter_workbook_task(wb)
    qid2 = a13w.ask_sheet_roles(task2, rev2)
    staged2 = gw.stage_question(
        tenant=tenant, chat=chat, recipient=user, task_id=task2,
        rev_no=rev2, question_id=qid2, source_sha256=sha2,
        content="票 A5-002：双发票页角色确认。",
        expires_at=time.time() + 3600)
    assert staged2.get("ok") is True
    outbox2 = staged2["outbox_ids"][0]
    assert gw.approve_outbound(outbox2, approver).get("ok") is True
    dlv2 = gw.deliver_outbox(outbox2)
    assert dlv2.get("status") == "sent"
    remote_id2 = dlv2["message_id"]
    gw.revoke(tenant, user, chat)
    late = gw.answer(Reply(tenant=tenant, sender=user, chat=chat,
                           message_id="om-late-1", parent=remote_id2,
                           text="A"))
    assert late.get("ok") is not True
    assert late.get("error_code") == "IDENTITY_NOT_WHITELISTED"
    with pytest.raises(A5LiveBridgeReject) as excinfo:
        live_bridge.admit_and_execute(
            external_task_id=task2, rev_no=rev2, source_sha256=sha2,
            question_id=qid2, archive_dir=archive,
            output_dir=tmp_path / "lkit" / "out-late",
            candidate_source=fields["candidate_source"],
            residues=fields["residues"], historical_bl=fields["historical_bl"],
            actor=ACTOR)
    assert excinfo.value.code == "LIVE_ANSWER_NOT_CONFIRMED"
    assert _zero_write_counts(a5.ctx.db) == links_after_ok

    # 总开关关闭：桥接立即 fail-closed（零新增 A5 写入）
    a5.icfg.disable("合成验证：一键停用演练")
    with pytest.raises(A5LiveBridgeReject) as excinfo:
        live_bridge.admit_and_execute(
            external_task_id=task_id, rev_no=rev, source_sha256=source_sha,
            question_id=qid, archive_dir=archive,
            output_dir=tmp_path / "lkit" / "out-disabled",
            candidate_source=fields["candidate_source"],
            residues=fields["residues"], historical_bl=fields["historical_bl"],
            actor=ACTOR)
    assert excinfo.value.code == "EXTERNAL_INTEGRATION_DISABLED"
    assert _zero_write_counts(a5.ctx.db) == links_after_ok
    live.store.close()


# ---------------------------------------------------------------------------
# 7. Grok 独审阻断项闭合：直接篡改 SQLite 的对抗测试（全部 fail-closed）
# ---------------------------------------------------------------------------

def _live_bridge_world(a5, a13_factory, tmp_path, name):
    """组装一套独立 LiveGateway + LiveFeishuToA5Bridge 对抗测试世界。"""
    tenant, user, chat = "tenant-synth-001", "ou-user-001", "oc-chat-001"
    approver = "ou-approver-001"
    a13w = a13_factory(f"{name}-a13")
    live = _live_world(tmp_path / name, a13w)
    gw = live.gateway
    gw.allow(tenant, user, chat)
    live.cfg4.add_feishu_user(approver, chat)
    wb = tmp_path / name / "kit" / "a5_kit.xlsx"
    build_kit_workbook(wb)
    archive = tmp_path / name / "kit" / "archive"
    archive.mkdir(parents=True)
    (archive / wb.name).write_bytes(wb.read_bytes())
    fields = make_bridge_fields(wb)
    bridge = TrustedProductionBridge(a5.icfg, a13w.a13, ctx=a5.ctx,
                                     source_channel="a13-feishu-live")
    live_bridge = LiveFeishuToA5Bridge(a5.icfg, live_gateway=gw,
                                       a13_store=a13w.a13, bridge=bridge)
    return SimpleNamespace(a13w=a13w, live=live, gw=gw, wb=wb,
                           archive=archive, fields=fields,
                           live_bridge=live_bridge, tenant=tenant,
                           user=user, chat=chat, approver=approver,
                           out_base=tmp_path / name / "out")


def _live_stage(world, task_id, rev, source_sha, qid, content):
    staged = world.gw.stage_question(
        tenant=world.tenant, chat=world.chat, recipient=world.user,
        task_id=task_id, rev_no=rev, question_id=qid,
        source_sha256=source_sha, content=content,
        expires_at=time.time() + 3600)
    assert staged.get("ok") is True
    return staged["outbox_ids"][0]


def _live_approve_deliver(world, outbox_id):
    assert world.gw.approve_outbound(outbox_id, world.approver).get("ok") \
        is True
    delivered = world.gw.deliver_outbox(outbox_id)
    assert delivered.get("status") == "sent"
    return delivered["message_id"]


def _live_answer(world, remote_id, message_id):
    from live_gateway import Reply
    return world.gw.answer(Reply(tenant=world.tenant, sender=world.user,
                                 chat=world.chat, message_id=message_id,
                                 parent=remote_id, text="A"))


def _live_admit(world, task_id, rev, source_sha, qid, out_name, **kwargs):
    return world.live_bridge.admit_and_execute(
        external_task_id=task_id, rev_no=rev, source_sha256=source_sha,
        question_id=qid, archive_dir=world.archive,
        output_dir=world.out_base / out_name,
        candidate_source=world.fields["candidate_source"],
        residues=world.fields["residues"],
        historical_bl=world.fields["historical_bl"],
        actor=ACTOR, **kwargs)


def _live_honest_flow(world, tag):
    """完整诚实链路：入票 → 提问 → 审批 → 投递 → 认证引用回复。"""
    task_id, rev, sha = world.a13w.enter_workbook_task(world.wb)
    qid = world.a13w.ask_sheet_roles(task_id, rev)
    outbox_id = _live_stage(world, task_id, rev, sha, qid,
                            f"票 {tag}：双发票页角色确认。")
    remote_id = _live_approve_deliver(world, outbox_id)
    answered = _live_answer(world, remote_id, f"om-{tag}-ok")
    assert answered.get("ok") is True
    return task_id, rev, sha, qid


def test_live_bridge_sqlite_tamper_fail_closed(a5, a13_factory, tmp_path):
    """Grok 独审 5 条对抗场景：直接篡改 SQLite 一律 fail-closed。

    每条场景业务五表（external_task_links/offline_trace_runs/tasks/
    mail_batches/mail_messages）增量严格为 0；拒绝审计行如实留痕于
    external_integration_events（不属于业务写入）。
    """
    # 场景 1：未审批篡改 sent + 伪造 remote_id + 借用无关入站行 +
    #         HostAPI.submit_answer 直写无 feishu_receipt_digest 决定
    w1 = _live_bridge_world(a5, a13_factory, tmp_path, "tamper1")
    task1, rev1, sha1 = w1.a13w.enter_workbook_task(w1.wb)
    qid1 = w1.a13w.ask_sheet_roles(task1, rev1)
    outbox1 = _live_stage(w1, task1, rev1, sha1, qid1, "票 A5-T1：确认。")
    before = _zero_write_counts(a5.ctx.db)
    conn = w1.live.store.conn
    channel = f"feishu-live:{w1.gw.app_id}:{w1.tenant}"
    # 同通道塞入一条与本题无关的入站行（模拟“借用”）
    conn.execute("INSERT INTO inbound_events VALUES (?,?,?,?)",
                 (channel, "om-unrelated-1",
                  hashlib.sha256(b"unrelated-inbound").hexdigest(),
                  time.time()))
    # 直接篡改四列：绑定 answered / Outbox sent / 伪造 remote_id
    conn.execute("UPDATE question_bindings SET status='answered'"
                 " WHERE question_id=?", (qid1,))
    conn.execute("UPDATE outbound_messages SET status='sent'"
                 " WHERE outbox_id=?", (outbox1,))
    conn.execute("UPDATE live_delivery SET remote_id='forged-receipt'"
                 " WHERE outbox_id=?", (outbox1,))
    # HostAPI 直写决定：user_confirmed/simulated=0 但无回执摘要
    w1.a13w.host_api.submit_answer(
        w1.a13w.channel, qid1, raw_answer="A",
        structured={"decision_mode": "user_confirmed", "option": "A"},
        simulated=False, declared_ticket="A5-001")
    # 从未审批、从未真实投递
    assert w1.live.feishu.successful_sends == 0
    with pytest.raises(A5LiveBridgeReject) as excinfo:
        _live_admit(w1, task1, rev1, sha1, qid1, "out-tamper1")
    assert excinfo.value.code == "LIVE_OUTBOUND_NOT_DELIVERED"
    assert _zero_write_counts(a5.ctx.db) == before
    w1.live.store.close()

    # 场景 2：借用同通道另一题的入站行 + 翻转本题绑定状态——必须停在
    #         Live 校验层（A5LiveBridgeReject），绝不穿透到
    #         TrustedProductionBridge（A5BridgeReject）
    w2 = _live_bridge_world(a5, a13_factory, tmp_path, "tamper2")
    _live_honest_flow(w2, "A5-T2a")  # 同通道留下一条真实入站行
    task2, rev2, sha2 = w2.a13w.enter_workbook_task(w2.wb)
    qid2 = w2.a13w.ask_sheet_roles(task2, rev2)
    outbox2 = _live_stage(w2, task2, rev2, sha2, qid2, "票 A5-T2b：确认。")
    _live_approve_deliver(w2, outbox2)  # 审批投递但绝不答复
    before = _zero_write_counts(a5.ctx.db)
    conn2 = w2.live.store.conn
    conn2.execute("UPDATE question_bindings SET status='answered'"
                  " WHERE question_id=?", (qid2,))
    w2.a13w.host_api.submit_answer(
        w2.a13w.channel, qid2, raw_answer="A",
        structured={"decision_mode": "user_confirmed", "option": "A"},
        simulated=False, declared_ticket="A5-001")
    with pytest.raises(A5LiveBridgeReject) as excinfo:
        _live_admit(w2, task2, rev2, sha2, qid2, "out-tamper2")
    # 异常类型为 A5LiveBridgeReject 本身即证明未穿透到
    # TrustedProductionBridge（其拒绝类型为 A5BridgeReject）
    assert excinfo.value.code == "LIVE_RECEIPT_DIGEST_MISSING"
    assert _zero_write_counts(a5.ctx.db) == before
    w2.live.store.close()

    # 场景 2b：补齐格式合法的伪造回执摘要（仍不匹配任何入站行）——
    #          精确绑定 (channel, payload_sha256) 拒绝借用入站行
    w2b = _live_bridge_world(a5, a13_factory, tmp_path, "tamper2b")
    _live_honest_flow(w2b, "A5-T2c")
    task2b, rev2b, sha2b = w2b.a13w.enter_workbook_task(w2b.wb)
    qid2b = w2b.a13w.ask_sheet_roles(task2b, rev2b)
    outbox2b = _live_stage(w2b, task2b, rev2b, sha2b, qid2b,
                           "票 A5-T2d：确认。")
    _live_approve_deliver(w2b, outbox2b)
    before = _zero_write_counts(a5.ctx.db)
    conn2b = w2b.live.store.conn
    conn2b.execute("UPDATE question_bindings SET status='answered'"
                   " WHERE question_id=?", (qid2b,))
    forged_digest = hashlib.sha256(b"forged-receipt-digest").hexdigest()
    w2b.a13w.host_api.submit_answer(
        w2b.a13w.channel, qid2b, raw_answer="A",
        structured={"decision_mode": "user_confirmed", "option": "A",
                    "feishu_receipt_digest": forged_digest},
        simulated=False, declared_ticket="A5-001")
    with pytest.raises(A5LiveBridgeReject) as excinfo:
        _live_admit(w2b, task2b, rev2b, sha2b, qid2b, "out-tamper2b")
    assert excinfo.value.code == "LIVE_INBOUND_MISSING"
    assert _zero_write_counts(a5.ctx.db) == before
    w2b.live.store.close()

    # 场景 4：已答复后再 revoke——实时白名单/撤销位复核拒绝
    w4 = _live_bridge_world(a5, a13_factory, tmp_path, "tamper4")
    task4, rev4, sha4, qid4 = _live_honest_flow(w4, "A5-T4")
    before = _zero_write_counts(a5.ctx.db)
    w4.gw.revoke(w4.tenant, w4.user, w4.chat)
    with pytest.raises(A5LiveBridgeReject) as excinfo:
        _live_admit(w4, task4, rev4, sha4, qid4, "out-tamper4")
    assert excinfo.value.code == "LIVE_SCOPE_REVOKED"
    assert _zero_write_counts(a5.ctx.db) == before
    w4.live.store.close()

    # 场景 5：调用方传 register_trace=False——强制追溯登记拒绝
    w5 = _live_bridge_world(a5, a13_factory, tmp_path, "tamper5")
    task5, rev5, sha5, qid5 = _live_honest_flow(w5, "A5-T5")
    before = _zero_write_counts(a5.ctx.db)
    with pytest.raises(A5LiveBridgeReject) as excinfo:
        _live_admit(w5, task5, rev5, sha5, qid5, "out-tamper5",
                    register_trace=False)
    assert excinfo.value.code == "LIVE_TRACE_REQUIRED"
    assert _zero_write_counts(a5.ctx.db) == before
    w5.live.store.close()


def test_boundary_flags_all_closed():
    assert BOUNDARY_FLAGS["production_authorized"] is False
    assert BOUNDARY_FLAGS["upload_authorized"] is False
    assert BOUNDARY_FLAGS["amount_exception_authorized"] is False
    assert BOUNDARY_FLAGS["parts_draft_promoted"] is False
    assert BOUNDARY_FLAGS["live_platform_authorized"] is False
    assert BOUNDARY_FLAGS["touch_production_database"] is False
    assert BOUNDARY_FLAGS["old_orca_run_untouched"] is True
    assert BOUNDARY_FLAGS["t7_non_blocking_missing_records_listed_separately"] \
        is True
    cfg = IntegrationConfig()
    assert cfg.external_integration_enabled is False
    assert not any(getattr(cfg, name) for name in (
        "production_authorized", "upload_authorized",
        "amount_exception_authorized", "parts_draft_promoted",
        "live_platform_authorized"))

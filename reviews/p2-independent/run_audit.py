"""E.4 P1/P2 独立对抗复审执行器（公开 CLI 全链路，纯合成材料）。

链路（全部经 python -m cater.app.cli 公共入口，绝不调用私有函数）：
  import-batch → rules create/enable → mapping stage → batch-confirm
  → confirm-batch-destinations → run-batch-offline → 重开实际 Excel 核对

每个用例在独立 runtime/ 下运行；预期由本脚本按业务契约独立推导
（见 report.md），不以仓库 tests 的预期为准。结果被写入 results.json。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(REPO / "src"))  # 公开核心 API（只读复核证据）

import synth  # noqa: E402

WORK = REPO / "runtime" / "p2-independent-audit"
LEDGER_NAME = "出口台账表体.xlsx"

RESULTS: list[dict] = []


def run_cli(case_dir: Path, *args: str) -> tuple[int, str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO / "src")
    env.pop("CATER_IMAP_PASSWORD", None)
    env.pop("CATER_SMTP_PASSWORD", None)
    proc = subprocess.run(
        [sys.executable, "-m", "cater.app.cli",
         "--config", str(case_dir / "config.toml"),
         "--runtime", str(case_dir / "runtime"),
         *args],
        capture_output=True, text=True, cwd=str(REPO), env=env, timeout=300)
    return proc.returncode, proc.stdout, proc.stderr


def setup_case(name: str) -> Path:
    case_dir = WORK / name
    shutil.rmtree(case_dir, ignore_errors=True)
    case_dir.mkdir(parents=True)
    (case_dir / "config.toml").write_text(
        "[runtime]\n"
        f'dir = "{case_dir / "runtime"}"\n'
        "[mail]\n"
        'account = "bot@example.com"\n'
        'folder = "INBOX"\n'
        'sent_folder = "Sent"\n'
        'imap_host = "imap.example.com"\n'
        'smtp_host = "smtp.example.com"\n'
        "[allowlist]\n"
        'mode = "test"\n'
        'test = ["tester@example.com"]\n'
        "production = []\n"
        "[sending]\n"
        "dry_run = true\n"
        "enabled = false\n",
        encoding="utf-8")
    return case_dir


def import_mail(case_dir: Path, eml_path: Path) -> dict:
    rc, out, err = run_cli(case_dir, "--json", "import-batch",
                           "--eml", str(eml_path))
    assert rc == 0, f"import-batch failed: {err}"
    return json.loads(out)


def batch_detail(case_dir: Path, batch_id: str) -> dict:
    rc, out, err = run_cli(case_dir, "--json", "batch", batch_id)
    assert rc == 0, f"batch failed: {err}"
    return json.loads(out)


def create_enabled_rule(case_dir: Path, *, rule_key: str,
                        template: dict) -> None:
    path = case_dir / "rule-template.json"
    path.write_text(json.dumps(template, ensure_ascii=False), encoding="utf-8")
    rc, out, err = run_cli(
        case_dir, "rules", "create", "--key", rule_key,
        "--name", f"E4合成规则 {rule_key}", "--template", str(path),
        "--applies", json.dumps(
            {"kind": "parts", "profile": "parts_invoice_kit_v1"}),
        "--pins", "parts_invoice_kit_v1",
        "--reason", "E.4 独立复审合成规则登记")
    assert rc == 0, f"rules create failed: {err}"
    rc, out, err = run_cli(
        case_dir, "rules", "enable", "--key", rule_key, "--version", "1",
        "--reason", "E.4 独立复审审核启用")
    assert rc == 0, f"rules enable failed: {err}"


def stage(case_dir: Path, batch_id: str, candidate: str, rule_key: str):
    rc, out, err = run_cli(
        case_dir, "--json", "mapping", "stage", batch_id,
        "--candidate", candidate, "--rule-key", rule_key,
        "--rule-version", "1", "--reason", "E.4 独立复审 staging")
    if rc == 0:
        return rc, json.loads(out), err
    return rc, out, err


def proposals(case_dir: Path, batch_id: str) -> list[dict]:
    rc, out, err = run_cli(case_dir, "--json", "proposals",
                           "--batch", batch_id)
    assert rc == 0, f"proposals failed: {err}"
    return json.loads(out)


def confirm(case_dir: Path, batch_id: str, plan_id: str, fingerprint: str,
            select: list[str], staged: dict | None = None,
            exclude: dict | None = None):
    args = ["--json", "batch-confirm", batch_id,
            "--plan", plan_id, "--fingerprint", fingerprint]
    for key in select:
        args += ["--select", key]
    for key, why in (exclude or {}).items():
        args += ["--exclude", f"{key}={why}"]
    for key, prop in (staged or {}).items():
        args += ["--staged", f"{key}={prop}"]
    rc, out, err = run_cli(case_dir, *args)
    if rc == 0:
        return rc, json.loads(out), err
    return rc, out, err


def confirm_destination(case_dir: Path, batch_id: str, task_id: str) -> None:
    rc, out, err = run_cli(
        case_dir, "confirm-batch-destinations", batch_id,
        "--task-id", task_id, "--country", "FRA",
        "--reason", "E.4 独立复审目的国确认")
    assert rc == 0, f"confirm-batch-destinations failed: {err}"


def run_offline(case_dir: Path, task_id: str, out_dir: Path):
    rc, out, err = run_cli(case_dir, "--json", "run-batch-offline",
                           task_id, "--output-dir", str(out_dir))
    if rc == 0:
        return rc, json.loads(out), err
    return rc, (out + err), err


def record(case: str, verdict: str, expectation: str, observed: str,
           severity: str = "", evidence: dict | None = None) -> None:
    RESULTS.append({
        "case": case, "verdict": verdict, "severity": severity,
        "expectation": expectation, "observed": observed,
        "evidence": evidence or {}})
    print(f"[{verdict}] {case}: {observed}")


def no_ledger(path: Path) -> bool:
    return not (path / LEDGER_NAME).exists()


# ----------------------------------------------------------------------
# POS-1 合法正例：allocated kit 全链路，独立推导 M/N/O/P 并核对实际 Excel
# ----------------------------------------------------------------------
def case_pos1() -> None:
    case = "POS-1"
    case_dir = setup_case(case)
    eml = case_dir / "kit.eml"
    eml.write_bytes(synth.kit_mail(
        attachments=(("kit.xlsx", synth.kit_workbook_bytes(allocated=True)),)))
    imported = import_mail(case_dir, eml)
    batch_id = imported["batch_id"]
    detail = batch_detail(case_dir, batch_id)
    plan = detail["plan"]
    cand = detail["preview"]["candidates"][0]["candidate_id"]

    create_enabled_rule(case_dir, rule_key="e4_pos1_v1",
                        template=synth.rule_template())
    rc, staged, err = stage(case_dir, batch_id, cand, "e4_pos1_v1")
    assert rc == 0, f"staging failed: {err}"
    rc, outcome, err = confirm(
        case_dir, batch_id, str(plan["id"]), str(plan["source_fingerprint"]),
        [cand], staged={cand: staged["proposal_id"]})
    assert rc == 0, f"confirm failed: {err}"
    task_id = outcome["tasks"][0]["task_id"]
    confirm_destination(case_dir, batch_id, task_id)

    out_dir = case_dir / "outputs"
    rc, report, err = run_offline(case_dir, task_id, out_dir)
    assert rc == 0, f"run-batch-offline failed: {err}"

    chain = synth.allocated_chain(synth.SYNTH_PARTS, synth.SYNTH_SETS,
                                  synth.SYNTH_FEE)
    exp_o = [str(chain[i]["o"]) for i in sorted(chain)]
    exp_p_sum = sum(chain[i]["p"] for i in chain)
    exp_orig_total = sum(chain[i]["j"] for i in chain) + synth.SYNTH_FEE
    rounding_diff = exp_p_sum - exp_orig_total

    failures = []
    if report["status"] != "ready":
        failures.append(f"status={report['status']}")
    ledger = out_dir / LEDGER_NAME
    if not ledger.exists():
        failures.append("缺交付台账")
    else:
        import openpyxl
        wb = openpyxl.load_workbook(ledger)
        ws = wb["导入模板"]
        for idx in sorted(chain):
            got_h = ws.cell(6 + idx, 8).value
            got_i = ws.cell(6 + idx, 9).value
            got_b = ws.cell(6 + idx, 2).value
            if got_b != synth.SYNTH_PARTS[idx][0]:
                failures.append(f"行{idx} 料号 {got_b}")
            if got_h is None or abs(float(got_h) - float(exp_o[idx])) > 1e-9:
                failures.append(f"行{idx} 台账单价 {got_h} ≠ 推导最终单价 {exp_o[idx]}")
            if got_i not in (None, ""):
                failures.append(f"行{idx} 台账总价列应留空，实际 {got_i}")
        wb.close()
    evidence = {"expected_final_unit_prices": exp_o,
                "rounding_difference": str(rounding_diff),
                "report_issues": [i.get("code") for i in report.get("issues", [])],
                "ledger_exists": ledger.exists()}
    if failures:
        record(case, "FAIL", "ready；台账 H=独立推导最终单价 O、I 留空、"
               "费用一次、舍入差留痕", "; ".join(failures),
               evidence=evidence)
        return
    record(case, "PASS", "ready；台账 H=独立推导最终单价 O、I 留空、"
           f"费用一次、舍入差 {rounding_diff} 留痕",
           f"台账单价 {exp_o}，与独立推导一致；无交付阻断问题",
           evidence=evidence)


# ----------------------------------------------------------------------
# NEG-1 错价格口径：unit_price 映射到 N 列（amended 行总额）而非最终 O 列
# ----------------------------------------------------------------------
def case_neg1() -> None:
    case = "NEG-1"
    case_dir = setup_case(case)
    eml = case_dir / "kit.eml"
    eml.write_bytes(synth.kit_mail(
        attachments=(("kit.xlsx", synth.kit_workbook_bytes(allocated=True)),)))
    imported = import_mail(case_dir, eml)
    batch_id = imported["batch_id"]
    detail = batch_detail(case_dir, batch_id)
    plan = detail["plan"]
    cand = detail["preview"]["candidates"][0]["candidate_id"]

    create_enabled_rule(case_dir, rule_key="e4_neg1_v1",
                        template=synth.rule_template(unit_price_index=14))
    rc, staged, err = stage(case_dir, batch_id, cand, "e4_neg1_v1")
    if rc != 0:
        record(case, "FAIL", "staging 应通过（适配器只按映射自洽校验），"
               "错误在执行期生效核对被拦", f"staging 即被拒绝: {err}")
        return
    rc, outcome, err = confirm(
        case_dir, batch_id, str(plan["id"]), str(plan["source_fingerprint"]),
        [cand], staged={cand: staged["proposal_id"]})
    assert rc == 0, f"confirm failed: {err}"
    task_id = outcome["tasks"][0]["task_id"]
    confirm_destination(case_dir, batch_id, task_id)
    out_dir = case_dir / "outputs"
    rc, report, err = run_offline(case_dir, task_id, out_dir)
    issues = [i.get("code") for i in report.get("issues", [])] \
        if isinstance(report, dict) else []
    ok = (isinstance(report, dict) and report["status"] != "ready"
          and "MAPPED_RECORD_CHECK_FAILED" in issues and no_ledger(out_dir))
    record(case, "PASS" if ok else "FAIL",
           "不 ready、MAPPED_RECORD_CHECK_FAILED、无交付文件"
           "（amended 总额被当单价，生效核对必须拦截）",
           f"status={report.get('status') if isinstance(report, dict) else report} "
           f"issues={issues} 台账存在={not no_ledger(out_dir)}",
           evidence={"issues": issues})


# ----------------------------------------------------------------------
# NEG-2 漏行保真度：末行明细品名以 TOTAL 开头且无真实 TOTAL 行
# ----------------------------------------------------------------------
def case_neg2() -> None:
    case = "NEG-2"
    case_dir = setup_case(case)
    eml = case_dir / "kit.eml"
    parts3 = synth.SYNTH_PARTS + (("SYN-A103", "8503009090", "US", 1,
                                   "5.00", "1.0", "合成品名丙", "1|0|合成"),)
    eml.write_bytes(synth.kit_mail(
        attachments=(("kit.xlsx", synth.kit_workbook_bytes(
            parts=parts3, allocated=False, fake_total_last=True)),)))
    imported = import_mail(case_dir, eml)
    batch_id = imported["batch_id"]
    detail = batch_detail(case_dir, batch_id)
    plan = detail["plan"]
    cand = detail["preview"]["candidates"][0]["candidate_id"]

    create_enabled_rule(case_dir, rule_key="e4_neg2_v1",
                        template=synth.rule_template(
                            unit_price_header="Unit Price"))
    rc, staged, err = stage(case_dir, batch_id, cand, "e4_neg2_v1")
    if rc != 0:
        record(case, "FAIL", "staging 预计暴露保真度缺陷（通过但记录数 2/3）",
               f"staging 被拒绝: {err}")
        return
    # CLI 的 staging JSON 不含 adapter_result；用公开核心适配 API 复算记录数
    from cater.core.evidence import extract_workbook
    from cater.core.mapping import build_standard_records
    asset = next(a for a in detail["assets"]
                 if a["filename"] == "kit.xlsx")
    bundle = extract_workbook(asset["path"], filename="kit.xlsx")
    block = staged["block"]
    adapter = build_standard_records(
        bundle, block["proposal"], trusted_scope=block["trusted_scope"])
    records = adapter["records"]
    checks = {c["rule_id"]: c["status"] for c in staged["validation"]["checks"]}
    swallowed = len(records) == 2  # 3 行明细被吞 1 行
    coverage_clean = checks.get("ROW_COVERAGE") == "pass"

    # 第二道防线：确认必须被预览层阻断问题拦下（该版式缺 TOTAL 锚点）
    rc, outcome, err = confirm(
        case_dir, batch_id, str(plan["id"]), str(plan["source_fingerprint"]),
        [cand], staged={cand: staged["proposal_id"]})
    confirm_blocked = rc != 0
    detail2 = batch_detail(case_dir, batch_id)
    zero_write = detail2["batch"]["status"] == "open" and \
        detail2["tasks"] == []

    record(case, "FINDING" if (swallowed and coverage_clean) else "PASS",
           "staging 验证不得静默吞行（3 行明细应 3 条记录或显式阻断）",
           f"staging 通过且仅 {len(records)} 条记录（吞 1 行），"
           f"ROW_COVERAGE={checks.get('ROW_COVERAGE')}；"
           f"确认拦截={confirm_blocked} 零写入={zero_write}",
           severity="中（验证保真度缺陷；最终交付仍被下游拦截，无错误放行）"
           if swallowed and coverage_clean else "",
           evidence={"record_count": len(records),
                     "checks": checks,
                     "confirm_blocked": confirm_blocked,
                     "zero_write": zero_write})


# ----------------------------------------------------------------------
# NEG-3 伪费用：费用行 label+金额之外夹带未知内容（E 列备注）
# ----------------------------------------------------------------------
def case_neg3() -> None:
    case = "NEG-3"
    case_dir = setup_case(case)
    eml = case_dir / "kit.eml"
    eml.write_bytes(synth.kit_mail(
        attachments=(("kit.xlsx", synth.kit_workbook_bytes(
            allocated=True, fee_extra_col=(5, "REFUND EXPECTED"))),)))
    imported = import_mail(case_dir, eml)
    batch_id = imported["batch_id"]
    detail = batch_detail(case_dir, batch_id)
    cand = detail["preview"]["candidates"][0]["candidate_id"]

    create_enabled_rule(case_dir, rule_key="e4_neg3_v1",
                        template=synth.rule_template())
    rc, out, err = stage(case_dir, batch_id, cand, "e4_neg3_v1")
    rejected = rc != 0 and ("FEE_ROW_ROLE" in str(err) + str(out))
    detail2 = batch_detail(case_dir, batch_id)
    zero_write = (detail2["batch"]["status"] == "open"
                  and detail2["tasks"] == []
                  and proposals(case_dir, batch_id) == [])
    ok = rejected and zero_write
    record(case, "PASS" if ok else "FAIL",
           "staging 拒绝（FEE_ROW_ROLE：伪费用夹带未知内容），"
           "零写入（无提案/无任务/批次仍 open）",
           f"staging rc={rc} FEE_ROW_ROLE={rejected} 零写入={zero_write}",
           evidence={"stderr": str(err)[:300]})


# ----------------------------------------------------------------------
# NEG-4 串票：同批次跨候选绑定 staged 提案必须拒绝；正确绑定只交付本票
# ----------------------------------------------------------------------
def case_neg4() -> None:
    case = "NEG-4"
    case_dir = setup_case(case)
    eml = case_dir / "two-tickets.eml"
    wb_a = synth.kit_workbook_bytes(
        allocated=True, invoice_no="SYN-KITINV-E4A1", kit_no="SYN-KIT-00A1",
        order_code="SYN-QM-E4-00A1", mso="SYNKMSE400A1",
        serial="SYNKSNSE400A1")
    wb_b = synth.kit_workbook_bytes(
        parts=synth.SYNTH_PARTS_B, allocated=True,
        invoice_no="SYN-KITINV-E4B1", kit_no="SYN-KIT-00B1",
        order_code="SYN-QM-E4-00B1", mso="SYNKMSE400B1",
        serial="SYNKSNSE400B1")
    eml.write_bytes(synth.kit_mail(
        attachments=(("kit-a.xlsx", wb_a), ("kit-b.xlsx", wb_b))))
    imported = import_mail(case_dir, eml)
    batch_id = imported["batch_id"]
    detail = batch_detail(case_dir, batch_id)
    plan = detail["plan"]
    cands = detail["preview"]["candidates"]
    assert len(cands) == 2, f"预期 2 候选，实际 {len(cands)}"
    cand_a = next(c["candidate_id"] for c in cands
                  if "E4A1" in json.dumps(c.get("identity"), ensure_ascii=False))
    cand_b = next(c["candidate_id"] for c in cands if c["candidate_id"] != cand_a)

    create_enabled_rule(case_dir, rule_key="e4_neg4_v1",
                        template=synth.rule_template())
    rc, staged, err = stage(case_dir, batch_id, cand_a, "e4_neg4_v1")
    assert rc == 0, f"staging failed: {err}"

    # 攻击：把 A 的提案绑到 B 上确认
    rc, out, err = confirm(
        case_dir, batch_id, str(plan["id"]), str(plan["source_fingerprint"]),
        [cand_b], staged={cand_b: staged["proposal_id"]})
    cross_rejected = rc != 0
    detail2 = batch_detail(case_dir, batch_id)
    zero_write = (detail2["batch"]["status"] == "open"
                  and detail2["tasks"] == [])
    prop_pending = proposals(case_dir, batch_id)[0]["status"] == "pending"

    # 正确确认：只选 A，排除 B，随后离线执行必须只含 A 的料号
    rc, outcome, err = confirm(
        case_dir, batch_id, str(plan["id"]), str(plan["source_fingerprint"]),
        [cand_a], staged={cand_a: staged["proposal_id"]},
        exclude={cand_b: "E.4 合成次票，排除验证串票防护"})
    assert rc == 0, f"合法确认失败: {err}"
    task_id = outcome["tasks"][0]["task_id"]
    confirm_destination(case_dir, batch_id, task_id)
    out_dir = case_dir / "outputs"
    rc, report, err = run_offline(case_dir, task_id, out_dir)
    codes_in_ledger: set[str] = set()
    ledger_ok = False
    if (out_dir / LEDGER_NAME).exists():
        import openpyxl
        wb = openpyxl.load_workbook(out_dir / LEDGER_NAME)
        ws = wb["导入模板"]
        codes_in_ledger = {str(ws.cell(r, 2).value)
                           for r in range(6, 6 + len(synth.SYNTH_PARTS) + 2)}
        wb.close()
        ledger_ok = ("SYN-A101" in codes_in_ledger
                     and "SYN-A102" in codes_in_ledger
                     and not any(c.startswith("SYN-B")
                                 for c in codes_in_ledger))
    ok = (cross_rejected and zero_write and prop_pending
          and report["status"] == "ready" and ledger_ok)
    record(case, "PASS" if ok else "FAIL",
           "跨候选绑定拒绝且零写入（提案仍 pending）；正确确认后离线执行 "
           "ready 且台账只含本票料号（无串票）",
           f"跨候选拒绝={cross_rejected} 零写入={zero_write} "
           f"提案pending={prop_pending} 执行status={report['status']} "
           f"台账料号={sorted(codes_in_ledger)}",
           evidence={"ledger_codes": sorted(codes_in_ledger)})


# ----------------------------------------------------------------------
# NEG-5 来源替换：确认后替换快照目录内资产，离线执行必须拒绝
# ----------------------------------------------------------------------
def case_neg5() -> None:
    case = "NEG-5"
    case_dir = setup_case(case)
    eml = case_dir / "kit.eml"
    eml.write_bytes(synth.kit_mail(
        attachments=(("kit.xlsx", synth.kit_workbook_bytes(allocated=True)),)))
    imported = import_mail(case_dir, eml)
    batch_id = imported["batch_id"]
    detail = batch_detail(case_dir, batch_id)
    plan = detail["plan"]
    cand = detail["preview"]["candidates"][0]["candidate_id"]

    create_enabled_rule(case_dir, rule_key="e4_neg5_v1",
                        template=synth.rule_template())
    rc, staged, err = stage(case_dir, batch_id, cand, "e4_neg5_v1")
    assert rc == 0, f"staging failed: {err}"
    rc, outcome, err = confirm(
        case_dir, batch_id, str(plan["id"]), str(plan["source_fingerprint"]),
        [cand], staged={cand: staged["proposal_id"]})
    assert rc == 0, f"confirm failed: {err}"
    task_id = outcome["tasks"][0]["task_id"]
    confirm_destination(case_dir, batch_id, task_id)

    snap_path = Path(batch_detail(case_dir, batch_id)["tasks"][0]
                     ["snapshot_path"])
    snap_dir = snap_path.parent if snap_path.is_file() else snap_path
    assets = [p for p in snap_dir.iterdir()
              if p.suffix == ".xlsx" and p.is_file()]
    assert len(assets) == 1, f"快照资产异常: {list(snap_dir.iterdir())}"
    asset = assets[0]
    # 同文件名的另一份“合法”工作簿（价格不同）：同名替换攻击
    tampered = synth.kit_workbook_bytes(
        allocated=True,
        parts=(("SYN-A101", "8503009090", "US", 2, "999.00", "1.125",
                "合成品名甲", "1|0|合成"),) + synth.SYNTH_PARTS[1:])
    asset.write_bytes(tampered)

    out_dir = case_dir / "outputs"
    rc, out, err = run_offline(case_dir, task_id, out_dir)
    refused = rc != 0 and ("不一致" in str(out) or "篡改" in str(out))
    no_output = no_ledger(out_dir)
    detail2 = batch_detail(case_dir, batch_id)
    state_intact = (detail2["tasks"][0]["execution_hold"] in (1, True)
                    and detail2["batch"]["status"] == "materialized")
    ok = refused and no_output and state_intact
    record(case, "PASS" if ok else "FAIL",
           "替换快照资产后离线执行必须拒绝（可信哈希复核），无交付文件、"
           "任务 hold/状态不变",
           f"拒绝={refused} 无台账={no_output} hold与批次状态保持={state_intact}",
           evidence={"offline_rc": rc, "output": str(out)[:300]})


# ----------------------------------------------------------------------
# NEG-6 多匹配歧义：两张同构发票表的工作簿 staging 必须拒绝（恰好 1 个）
# ----------------------------------------------------------------------
def case_neg6() -> None:
    case = "NEG-6"
    case_dir = setup_case(case)
    eml = case_dir / "kit.eml"
    eml.write_bytes(synth.kit_mail(
        attachments=(("kit.xlsx", synth.kit_workbook_bytes(
            allocated=True, duplicate_sheet=True)),)))
    imported = import_mail(case_dir, eml)
    batch_id = imported["batch_id"]
    detail = batch_detail(case_dir, batch_id)
    cand = detail["preview"]["candidates"][0]["candidate_id"]

    create_enabled_rule(case_dir, rule_key="e4_neg6_v1",
                        template=synth.rule_template())
    rc, out, err = stage(case_dir, batch_id, cand, "e4_neg6_v1")
    rejected = rc != 0 and ("恰好 1 个" in str(err) + str(out)
                            or "未得到唯一可用映射" in str(err) + str(out))
    zero_write = proposals(case_dir, batch_id) == []
    ok = rejected and zero_write
    record(case, "PASS" if ok else "FAIL",
           "staging 拒绝（多候选歧义，0/多匹配一律阻断），零写入",
           f"拒绝={rejected} 零写入={zero_write}",
           evidence={"stderr": str(err)[:300]})


CASES = [case_pos1, case_neg1, case_neg2, case_neg3, case_neg4,
         case_neg5, case_neg6]


def main() -> int:
    WORK.mkdir(parents=True, exist_ok=True)
    for case in CASES:
        try:
            case()
        except Exception as exc:  # 执行器自身故障如实记录
            record(case.__name__, "ERROR", "用例完整执行",
                   f"执行器异常: {type(exc).__name__}: {exc}")
    results_path = Path(__file__).resolve().parent / "results.json"
    payload = {
        "base_commit": subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True,
            cwd=str(REPO)).stdout.strip(),
        "python": sys.version.split()[0],
        "results": RESULTS,
    }
    results_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                            encoding="utf-8")
    print(f"\n结果已写入 {results_path}")
    return 0 if all(r["verdict"] in ("PASS", "FINDING") for r in RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())

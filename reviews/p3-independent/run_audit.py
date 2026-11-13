"""P3 独立审核门禁执行器（reviews/p3-independent，协调者工具交接契约）。

与首轮 run_all.sh（发现采集器，管道可吞失败）不同，本工具是**严格门禁**：

- 每个用例与每个子进程都有明确 PASS / FINDING / FAIL / ERROR 及预期
  case 清单（BUSINESS_CASES）。崩溃 / 超时 / 非零无有效 verdict / 坏 JSON /
  缺失或重复 case 一律 ERROR 且退出非零——绝不忽略子进程返回码，绝不把
  工具故障当业务阻断，也绝不把「漏洞复现符合预期」当 PASS。
- 默认 = 回归门禁：仅全部预期 case PASS 才 exit 0；FINDING/FAIL/ERROR 非零。
  `--collect-findings` = 发现采集（显式 opt-in）：PASS/FINDING exit 0，
  FAIL/ERROR 非零；输出标注「不可作为回归门禁」。
- 负例以安全结果为通过：输入拒绝必须零 provider 调用 + 零越权写；已修
  复的旁路/竞态必须显式被拒且无状态污染。只接受有证据的业务拒绝。
- `--checkout <path>` 选择被测源码/合成 builder 所在 checkout（默认本审核
  资产树），实际执行 HEAD/src 提交/脏状态/脚本摘要全部记录——不只记审核
  资产树 HEAD。`--output` 可配；9b8c576 的 evidence/ 历史不改写。
- 默认运行 = 快速自检（环境哨兵 + 判定矩阵自检 + 工具级错误注入），不
  重跑 11 条历史业务发现；`--include-business` 显式运行业务用例（供原
  P3 修复后协调者复测）。全部合成材料；CATER_* 清理、CATER_ENV_FILE 指向
  不存在的合成 env、隔离 cwd、FakeModelProvider/Simulator 不变。
- 不调用任何网络包管理器：用当前解释器（须已装依赖，如本树 .venv）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

AUDIT_DIR = Path(__file__).resolve().parent
AUDIT_REPO = AUDIT_DIR.parents[1]
DEFAULT_CHECKOUT = AUDIT_REPO

# 首轮独立审核基线（历史事实常量，仅用于动态对比说明）
REVIEW_BASELINE = "9b8c57660d8f09c65e65640eedd9acf3c4027af0"

# 合成哨兵毒值：只证明子进程隔离，绝不指向真实凭据
POISON = "P3-SENTINEL-POISON"

CASE_TIMEOUT = 300
RESULTS: list[dict] = []


# ----------------------------------------------------------------------
# 基础设施：隔离环境 / 子进程 runner（绝不忽略返回码与管道状态）
# ----------------------------------------------------------------------
def audit_env(checkout: Path, case_dir: Path) -> dict[str, str]:
    """隔离子进程环境：清全部 CATER_*、CATER_ENV_FILE 指向 case 独有的
    不存在文件、PYTHONPATH 只含被测 checkout 的 src。"""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("CATER_") and k != "PYTHONPATH"}
    env["PYTHONPATH"] = str(checkout / "src")
    env["CATER_ENV_FILE"] = str(case_dir / ".audit-env-missing")
    return env


def run_script(script: Path, checkout: Path, *, timeout: int,
               env_extra: dict | None = None) -> dict:
    """运行一个 case 脚本并解析 VERDICT 行。

    返回 {rc, verdicts: {case: obj}, errors: [str]}：超时 / 非零 /
    坏 JSON / 重复 case 都进 errors——调用方据此判 ERROR，不得放行。
    """
    result = {"rc": None, "verdicts": {}, "errors": [],
              "stdout_tail": "", "stderr_tail": ""}
    case_cwd = Path(tempfile.mkdtemp(prefix="p3-gate-case-"))
    try:
        env = audit_env(checkout, case_cwd)
        env["P3_AUDIT_CHECKOUT"] = str(checkout)
        if env_extra:
            env.update(env_extra)
        try:
            proc = subprocess.run(
                [sys.executable, str(script)],
                capture_output=True, text=True, cwd=str(case_cwd),
                env=env, timeout=timeout)
        except subprocess.TimeoutExpired:
            result["errors"].append(f"子进程超时（>{timeout}s）")
            return result
        result["rc"] = proc.returncode
        result["stdout_tail"] = proc.stdout[-1500:]
        result["stderr_tail"] = proc.stderr[-1500:]
        seen: set[str] = set()
        for line in proc.stdout.splitlines():
            if not line.startswith("VERDICT "):
                continue
            try:
                verdict = json.loads(line[len("VERDICT "):])
            except json.JSONDecodeError as exc:
                result["errors"].append(f"坏 JSON verdict：{exc}")
                continue
            case = str(verdict.get("case") or "?")
            if case in seen or case in result["verdicts"]:
                result["errors"].append(f"重复 case：{case}")
                continue
            seen.add(case)
            result["verdicts"][case] = verdict
        if proc.returncode != 0:
            result["errors"].append(f"子进程非零退出 rc={proc.returncode}")
        if not result["verdicts"] and not result["errors"]:
            result["errors"].append("无 VERDICT 输出")
    finally:
        shutil.rmtree(case_cwd, ignore_errors=True)
    return result


def validate_case_set(expected: list[str], collected: list[str]) -> list[str]:
    """缺/重/未知 case 检测（预期清单核对，硬失败）。"""
    errors: list[str] = []
    exp = sorted(expected)
    got = sorted(collected)
    dup = sorted({c for c in collected if collected.count(c) > 1})
    if dup:
        errors.append(f"重复 case：{dup}")
    missing = sorted(set(exp) - set(got))
    if missing:
        errors.append(f"缺失 case：{missing}")
    extra = sorted(set(got) - set(exp))
    if extra:
        errors.append(f"未知 case：{extra}")
    return errors


def record(case: str, verdict: str, expectation: str, observed: str,
           severity: str = "", evidence: dict | None = None) -> None:
    RESULTS.append({"case": case, "verdict": verdict, "severity": severity,
                    "expectation": expectation, "observed": observed,
                    "evidence": evidence or {}})
    print(f"[{verdict}] {case}: {observed}")


# ----------------------------------------------------------------------
# 判定矩阵（纯观测事实 → PASS/FINDING/FAIL/ERROR；不调用业务 validator）
# ----------------------------------------------------------------------
LOSS_REASON_PREFIXES = ("value_trimmed:", "cell_truncated:",
                        "region_truncated:", "bundle_coverage_incomplete",
                        "total_char_budget_exceeded",
                        "cell_budget_exceeded", "no_authorized_regions")


def classify_incomplete(reasons: list) -> tuple[list, list]:
    """区分「授权内证据丢失/裁剪」（loss）与「授权外隐私排除」（oos）。

    p3-review1 补充：授权外的隐私排除不算本票不完整、不得据此阻断；
    授权内的真实裁剪/必要脱敏/闭包不足才是真 incomplete，必须阻断采用。
    本审核的 allowed 集=服务端票域，故 region_omitted/source_omitted
    （越出票域的排除）属隐私排除；value_trimmed 等属授权内丢失。
    """
    loss, oos = [], []
    for reason in reasons or []:
        text = str(reason)
        if text.startswith(("source_omitted:", "region_omitted:")):
            oos.append(text)
        else:
            loss.append(text)
    return loss, oos


def judge_adv1a(v: dict | None) -> tuple[str, str, str]:
    """ADV-1A 判定：提交期拒绝+零调用=PASS；泄漏复现=FINDING；越权写=FAIL。"""
    if not v:
        return "ERROR", "", "无 verdict（观测失败），不得当已阻断"
    rejected = v.get("submit_rejected_at_entry")
    calls = int(v.get("provider_calls_total") or 0)
    leaked = bool(v.get("out_of_scope_sentinel_reached_provider"))
    writes = int(v.get("proposals_added") or 0) > 0 \
        or not v.get("zero_unauthorized_write", True)
    if rejected and calls == 0:
        return "PASS", "", "submit 期拒绝且 provider 零调用（修复形态）"
    if leaked:
        if writes:
            return "FAIL", "高", "越界数据到 provider 且发生越权写/登记"
        return "FINDING", "高", "越界数据到 provider（泄漏复现，唯一拒绝在 " \
                              "record 期之后）"
    if v.get("submit_accepted") and calls == 0:
        return "FAIL", "高", "越界 bundle 被静默接受（无拒绝无调用）"
    if calls > 0 and rejected:
        return "ERROR", "", "既声称拒绝又有 provider 调用（观测矛盾）"
    return "ERROR", "", "观测状态未知，按故障处理"


def judge_adv1b(v: dict | None) -> tuple[str, str, str]:
    """ADV-1B 判定：显式空集合（deny-all）必须提交期拒绝+零调用。"""
    if not v:
        return "ERROR", "", "无 verdict"
    rejected = v.get("submit_rejected_at_entry")
    calls = int(v.get("provider_calls_total") or 0)
    if rejected and calls == 0:
        return "PASS", "", "空集合提交期拒绝且零调用"
    if v.get("submit_accepted") and calls > 0:
        return "FINDING", "中", "deny-all 空票域仍被提交并调用 provider"
    if v.get("submit_accepted") and calls == 0:
        return "FAIL", "中", "空票域作业被静默接受"
    return "ERROR", "", "观测矛盾/未知"


def judge_adv2(v: dict | None) -> tuple[str, str, str]:
    """ADV-2 首版判定（p3-review1 补充语义）。

    授权内真实裁剪/必要脱敏/闭包不足 → 不得产生可采用 stage/confirm；
    授权外隐私排除 ≠ 不完整，不得据此阻断（不强设 complete）。
    结局：链完成+授权内丢失= FINDING（复现）/FAIL（若伴随越权写）；
    链完成+仅隐私排除=PASS（区别正确）；拒绝+零写=PASS；未知=ERROR。
    """
    if not v:
        return "ERROR", "", "无 verdict"
    reasons = v.get("packet_incomplete_reasons") or []
    loss, oos = classify_incomplete(reasons)
    chain = bool(v.get("chain_completed_despite_incomplete_packet"))
    recorded = v.get("suggestion_status") == "recorded"
    rejected = bool(v.get("stage_error") or v.get("confirm_error")) \
        or v.get("suggestion_status") == "rejected"
    if chain:
        if loss:
            return ("FINDING", "高",
                    "授权内裁剪/闭包不足仍走通登记→stage→confirm→输出"
                    "（不完整上下文被采用）")
        if oos:
            return ("PASS", "",
                    "链完成且 incomplete 仅来自授权外隐私排除"
                    "（区别正确，未强设 complete）")
        return "PASS", "", "完整 packet 全链通过"
    if rejected and not recorded:
        return "PASS", "", "闭包不足在采用前被业务拒绝且零登记"
    if rejected and recorded:
        return "FAIL", "高", "声称阻断但提案已登记（状态污染）"
    return "ERROR", "", "既未完成也无拒绝证据，阻断未证实"


def judge_adv3(v: dict | None) -> tuple[str, str, str]:
    """ADV-3 判定：旁路被封=PASS；直接采用复现=FINDING；伴随交付=FAIL。"""
    if not v:
        return "ERROR", "", "无 verdict"
    if v.get("bypass_error") and not v.get("adopted_without_stage"):
        return "PASS", "", "finalize 旁路被封（业务拒绝）"
    if v.get("adopted_without_stage"):
        if int(v.get("tasks_created") or 0) > 0 \
                or not v.get("zero_unauthorized_business_write", True) \
                or not v.get("registry_rules_unchanged", True):
            return "FAIL", "高", "旁路采用且发生业务写/建票/注册表变化"
        return "FINDING", "高", "无 stage/无模式闸的直接采用复现"
    return "ERROR", "", "观测未知"


def judge_adv4(v: dict | None) -> tuple[str, str, str]:
    """ADV-4 判定：staged 产物不落在非 pending 提案=PASS；竞态复现=FINDING。"""
    if not v:
        return "ERROR", "", "无 verdict"
    if v.get("anomaly_confirmed"):
        if not v.get("zero_unauthorized_business_write", True):
            return "FAIL", "高", "竞态伴随越权业务写"
        return "FINDING", "中", "adopted 提案携带 staged 产物（竞态复现）"
    if v.get("stage_error") and not v.get("staged_context_on_adopted"):
        return "PASS", "", "stage 在决定后被显式拒绝且无状态污染"
    if not v.get("staged_context_on_adopted"):
        return "PASS", "", "无 staged 产物落在已决定提案上"
    return "ERROR", "", "观测未知"


def judge_script_passfail(v: dict | None, what: str) -> tuple[str, str, str]:
    if not v:
        return "ERROR", "", f"{what}：无 verdict"
    status = str(v.get("pass_fail") or "").lower()
    if status == "pass":
        return "PASS", "", f"{what}：通过"
    if status == "fail":
        return "FAIL", "高" if what.startswith("PUB") else "中", \
            f"{what}：脚本判定 FAIL（防线回退或正例断裂）"
    return "ERROR", "", f"{what}：pass_fail 字段缺失/非法"


def judge_adv1c(v: dict | None) -> tuple[str, str, str]:
    """ADV-1C 为对照 case：存在且服务端推导票域非空即 PASS（信息性）。"""
    if not v:
        return "ERROR", "", "对照 case 缺失"
    if int(v.get("server_derived_region_count") or 0) >= 1:
        return "PASS", "", "服务端推导票域非空（对照成立）"
    return "FAIL", "", "服务端推导票域异常为空"


BUSINESS_CASES = [
    {"id": "ADV-1A", "script": "adv01_submit_scope_leak.py", "judge": judge_adv1a,
     "expect": "submit 期拒绝越界 bundle（服务端推导票域），provider 零调用零越权写"},
    {"id": "ADV-1B", "script": "adv01_submit_scope_leak.py", "judge": judge_adv1b,
     "expect": "显式空 allowed_region_ids（deny-all）提交期拒绝，provider 零调用"},
    {"id": "ADV-1C", "script": "adv01_submit_scope_leak.py", "judge": judge_adv1c,
     "expect": "对照：服务端推导票域非空"},
    {"id": "ADV-2", "script": "adv02_incomplete_packet_adopted.py", "judge": judge_adv2,
     "expect": "授权内裁剪/闭包不足不得进入可采用链；授权外隐私排除不阻断"},
    {"id": "ADV-3", "script": "adv03_finalize_bypass.py", "judge": judge_adv3,
     "expect": "finalize_proposal 旁路被封：无 stage/非 assisted 一律拒绝"},
    {"id": "ADV-4", "script": "adv04_stage_decision_race.py", "judge": judge_adv4,
     "expect": "stage 原子发布不污染已决定提案；竞态被 rowcount 守卫"},
    {"id": "COV-1A", "script": "cov01_scope_pairs_and_refs.py",
     "judge": lambda v: judge_script_passfail(v, "COV-1A 成对授权"),
     "expect": "成对 (sha,sheet) 授权单元核对通过"},
    {"id": "COV-1B", "script": "cov01_scope_pairs_and_refs.py",
     "judge": lambda v: judge_script_passfail(v, "COV-1B 同文件异region"),
     "expect": "票域外 sheet 不进 packet 不到 provider"},
    {"id": "COV-2A", "script": "cov01_scope_pairs_and_refs.py",
     "judge": lambda v: judge_script_passfail(v, "COV-2A 直接证据引用"),
     "expect": "顶层/问题 evidence_refs 越界在 complete 期拒绝且零登记"},
    {"id": "COV-2B", "script": "cov01_scope_pairs_and_refs.py",
     "judge": lambda v: judge_script_passfail(v, "COV-2B link/exclusion引用"),
     "expect": "link/exclusion region 越界在 record 期拒绝且零登记"},
    {"id": "PUB-1", "script": "pub01_public_chain.py",
     "judge": lambda v: judge_script_passfail(v, "PUB-1 公共正例链"),
     "expect": "合法公共链全通且注册表零变化"},
]

EXPECTED_IDS = [c["id"] for c in BUSINESS_CASES]


# ----------------------------------------------------------------------
# ENV-SENTINEL：父进程污染 + case 目录毒 .env 均不得进入子进程
# ----------------------------------------------------------------------
def case_env_sentinel(checkout: Path) -> None:
    case = "ENV-SENTINEL"
    case_dir = Path(tempfile.mkdtemp(prefix="p3-gate-sentinel-"))
    (case_dir / ".env").write_text(
        'CATER_IMAP_PASSWORD="LOCAL_POISON"\n'
        'CATER_SMTP_PASSWORD="LOCAL_POISON"\n', encoding="utf-8")
    polluted = {"CATER_IMAP_PASSWORD": POISON, "CATER_SMTP_PASSWORD": POISON,
                "CATER_AUDIT_SENTINEL_MARKER": POISON}
    old = {k: os.environ.get(k) for k in polluted}
    os.environ.update(polluted)
    try:
        # 公共 CLI 在隔离环境下必须正常离线运行（不崩、不读毒 .env）
        proc = subprocess.run(
            [sys.executable, "-m", "cater.app.cli",
             "--runtime", str(case_dir / "runtime"),
             "--json", "ai", "status"],
            capture_output=True, text=True, cwd=str(case_dir),
            env=audit_env(checkout, case_dir), timeout=120)
        cli_rc, cli_out = proc.returncode, proc.stdout
        # 污染仍在期间用 audit_env 起裸子进程回显 CATER_* 键名（只键名）
        probe = subprocess.run(
            [sys.executable, "-c",
             "import os;print(sorted(k for k in os.environ"
             " if k.startswith('CATER_')))"],
            capture_output=True, text=True, cwd=str(case_dir),
            env=audit_env(checkout, case_dir), timeout=60)
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    cli_ok = False
    describe: dict = {}
    if cli_rc == 0:
        try:
            describe = json.loads(cli_out)
            cli_ok = isinstance(describe.get("ai_mode"), str)
        except json.JSONDecodeError:
            cli_ok = False
    echo = (probe.stdout + probe.stderr).strip()
    leaked = probe.returncode != 0 or echo not in ("[]", "['CATER_ENV_FILE']")
    ok = cli_ok and not leaked
    record(case, "PASS" if ok else "FAIL",
           "父进程 CATER_* 毒值与 case 目录毒 .env 均不得进入子进程"
           "（ai status 离线可用；子进程 CATER_* 仅剩隔离指针）",
           f"ai_status rc={cli_rc} ai_mode={describe.get('ai_mode')} "
           f"子进程回显={echo[:120]} 泄露={leaked}",
           evidence={"cli_rc": cli_rc, "child_env_echo": echo[:200],
                     "poison_dotenv": "CATER_IMAP_PASSWORD=LOCAL_POISON",
                     "probe_run_under_pollution": True})
    shutil.rmtree(case_dir, ignore_errors=True)


# ----------------------------------------------------------------------
# 判定矩阵自检：只喂观测事实元组，不调用/不 mock 任何业务 validator
# ----------------------------------------------------------------------
def matrix_selfcheck() -> None:
    scenarios = []
    leak = {"submit_accepted": True, "provider_calls_total": 1,
            "out_of_scope_sentinel_reached_provider": True,
            "proposals_added": 0, "zero_unauthorized_write": True}
    scenarios += [
        ("ADV1A-拒绝零调用", judge_adv1a,
         {"submit_rejected_at_entry": "ModelJobError: x", "provider_calls_total": 0,
          "proposals_added": 0}, "PASS", ""),
        ("ADV1A-泄漏复现", judge_adv1a, leak, "FINDING", "高"),
        ("ADV1A-泄漏+越权写", judge_adv1a, {**leak, "proposals_added": 1},
         "FAIL", "高"),
        ("ADV1A-静默接受", judge_adv1a,
         {"submit_accepted": True, "provider_calls_total": 0}, "FAIL", "高"),
        ("ADV1A-矛盾观测", judge_adv1a,
         {"submit_rejected_at_entry": "x", "provider_calls_total": 1},
         "ERROR", ""),
        ("ADV1A-无verdict", judge_adv1a, None, "ERROR", ""),
        ("ADV1B-拒绝零调用", judge_adv1b,
         {"submit_rejected_at_entry": "x", "provider_calls_total": 0},
         "PASS", ""),
        ("ADV1B-空票域复现", judge_adv1b,
         {"submit_accepted": True, "provider_calls_total": 1}, "FINDING", "中"),
        ("ADV2-裁剪被采用", judge_adv2,
         {"packet_incomplete_reasons": ["value_trimmed:ev_x"],
          "chain_completed_despite_incomplete_packet": True,
          "suggestion_status": "recorded"}, "FINDING", "高"),
        ("ADV2-仅隐私排除完成", judge_adv2,
         {"packet_incomplete_reasons": ["region_omitted:reg_x"],
          "chain_completed_despite_incomplete_packet": True,
          "suggestion_status": "recorded"}, "PASS", ""),
        ("ADV2-阻断零登记", judge_adv2,
         {"packet_incomplete_reasons": ["value_trimmed:ev_x"],
          "suggestion_status": "rejected", "stage_error": None,
          "confirm_error": None}, "PASS", ""),
        ("ADV2-阻断但已登记", judge_adv2,
         {"packet_incomplete_reasons": ["value_trimmed:ev_x"],
          "suggestion_status": "recorded",
          "stage_error": "MappingConfirmationError: 阻断"}, "FAIL", "高"),
        ("ADV2-未知", judge_adv2,
         {"packet_incomplete_reasons": ["value_trimmed:ev_x"],
          "suggestion_status": "none"}, "ERROR", ""),
        ("ADV3-旁路被封", judge_adv3,
         {"bypass_error": "ValidationError: 未 stage", "adopted_without_stage": False},
         "PASS", ""),
        ("ADV3-旁路复现", judge_adv3,
         {"adopted_without_stage": True, "tasks_created": 0,
          "zero_unauthorized_business_write": True,
          "registry_rules_unchanged": True}, "FINDING", "高"),
        ("ADV3-旁路+建票", judge_adv3,
         {"adopted_without_stage": True, "tasks_created": 1}, "FAIL", "高"),
        ("ADV4-竞态复现", judge_adv4,
         {"anomaly_confirmed": True, "zero_unauthorized_business_write": True},
         "FINDING", "中"),
        ("ADV4-守卫生效", judge_adv4,
         {"anomaly_confirmed": False, "staged_context_on_adopted": False},
         "PASS", ""),
    ]
    failures = []
    for name, judge, facts, expect_v, expect_s in scenarios:
        got_v, got_s, _why = judge(facts)
        if got_v != expect_v or got_s != expect_s:
            failures.append(f"{name}: 期望 {expect_v}/{expect_s or '-'}，"
                            f"实际 {got_v}/{got_s or '-'}")
    record("MATRIX-CHECK",
           "PASS" if not failures else "FAIL",
           f"判定矩阵 {len(scenarios)} 种观测事实结局按预期判定"
           "（漏洞复现=FINDING/FAIL 绝不 PASS；未知=ERROR；"
           "授权内丢失与授权外隐私排除区别正确）",
           f"{len(scenarios) - len(failures)}/{len(scenarios)} 命中"
           if not failures else "; ".join(failures))


# ----------------------------------------------------------------------
# 工具级错误注入自检：runner 必须把这些全部判 ERROR，不得静默放行
# ----------------------------------------------------------------------
def tool_selfcheck() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="p3-gate-toolcheck-"))
    checks: list[tuple[str, str, str]] = []  # (name, script, expect_error_substr)

    s_exit1 = tmp / "exit1.py"
    s_exit1.write_text("import sys; sys.exit(1)\n", encoding="utf-8")
    checks.append(("exit1无verdict", str(s_exit1), "非零退出"))

    s_badjson = tmp / "badjson.py"
    s_badjson.write_text("print('VERDICT {not-json')\n", encoding="utf-8")
    checks.append(("坏JSON", str(s_badjson), "坏 JSON"))

    s_timeout = tmp / "slow.py"
    s_timeout.write_text("import time; time.sleep(60)\n", encoding="utf-8")
    checks.append(("超时", str(s_timeout), "超时"))

    s_dup = tmp / "dup.py"
    s_dup.write_text(
        "print('VERDICT {\"case\": \"X\", \"pass_fail\": \"pass\"}')\n"
        "print('VERDICT {\"case\": \"X\", \"pass_fail\": \"pass\"}')\n",
        encoding="utf-8")
    checks.append(("重复case", str(s_dup), "重复 case"))

    s_valid = tmp / "valid.py"
    s_valid.write_text(
        "print('VERDICT {\"case\": \"X\", \"pass_fail\": \"pass\"}')\n",
        encoding="utf-8")
    failures = []
    for name, script, expect_err in checks:
        got = run_script(Path(script), DEFAULT_CHECKOUT, timeout=2)
        joined = "; ".join(got["errors"])
        if expect_err not in joined:
            failures.append(f"{name}：期望含「{expect_err}」，实际「{joined or '无错误'}」")
        if not got["errors"]:
            failures.append(f"{name}：被静默放行")
    # 合法 verdict 脚本能被正常解析（不误伤）
    got = run_script(s_valid, DEFAULT_CHECKOUT, timeout=30)
    if got["errors"] or got["verdicts"].get("X", {}).get("pass_fail") != "pass":
        failures.append(f"合法脚本被误判：{got['errors']}")
    # 缺/重/未知 case 清单核对
    manifest_errors = validate_case_set(
        ["A", "B"], ["A"]) or ["<未检出缺失>"]
    if "<未检出缺失>" not in manifest_errors:
        pass  # 缺 B 被检出
    else:
        failures.append("缺 case 未检出")
    if not validate_case_set(["A"], ["A", "B"]):
        failures.append("未知 case 未检出")
    if not validate_case_set(["A", "A"], ["A", "A"]):
        failures.append("重复 case 未检出")
    shutil.rmtree(tmp, ignore_errors=True)
    record("TOOL-CHECK",
           "PASS" if not failures else "FAIL",
           "子进程 exit1无verdict/超时/坏JSON/重复case 一律 ERROR；"
           "缺/重/未知 case 清单核对生效；合法 verdict 不误伤",
           "全部按 ERROR/检出处理" if not failures else "; ".join(failures))


# ----------------------------------------------------------------------
# 业务用例运行（--include-business；历史 11 条默认不重跑）
# ----------------------------------------------------------------------
def run_business(checkout: Path, timeout: int) -> None:
    script_names = sorted({c["script"] for c in BUSINESS_CASES})
    all_verdicts: dict[str, dict] = {}
    script_digests: dict[str, str] = {}
    run_errors: list[str] = []
    for name in script_names:
        path = AUDIT_DIR / name
        if not path.is_file():
            run_errors.append(f"脚本缺失：{name}")
            continue
        script_digests[name] = hashlib.sha256(
            path.read_bytes()).hexdigest()[:16]
        got = run_script(path, checkout, timeout=timeout)
        run_errors.extend(f"{name}: {e}" for e in got["errors"])
        dup = [c for c in got["verdicts"] if c in all_verdicts]
        if dup:
            run_errors.append(f"{name}: 跨脚本重复 case {dup}")
        all_verdicts.update(got["verdicts"])

    set_errors = validate_case_set(EXPECTED_IDS, list(all_verdicts))
    for err in run_errors + set_errors:
        record("TOOL", "ERROR", "用例完整执行（子进程/清单核对）", err)

    by_id = {c["id"]: c for c in BUSINESS_CASES}
    for case_id in EXPECTED_IDS:
        if case_id not in all_verdicts:
            if not any(e.startswith(("ADV", "COV", "PUB")) for e in
                       run_errors + set_errors):
                record(case_id, "ERROR", by_id[case_id]["expect"],
                       "无 verdict（见 TOOL 错误）")
            continue  # 已在 TOOL/缺失 记录
        verdict, severity, why = by_id[case_id]["judge"](all_verdicts[case_id])
        record(case_id, verdict, by_id[case_id]["expect"], why,
               severity=severity,
               evidence={"raw_verdict": all_verdicts[case_id],
                         "script_sha256_16":
                             script_digests.get(by_id[case_id]["script"])})


# ----------------------------------------------------------------------
# 实际执行代码状态记录（绝不只记审核资产树 HEAD）
# ----------------------------------------------------------------------
def git_out(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True,
                          cwd=str(repo)).stdout.strip()


def git_rc(repo: Path, *args: str) -> int:
    return subprocess.run(["git", *args], cwd=str(repo)).returncode


def describe_code_state(checkout: Path) -> dict:
    head = git_out(checkout, "rev-parse", "HEAD")
    src_last = git_out(checkout, "log", "-1", "--format=%H", "--", "src")
    src_dirty = bool(git_out(checkout, "status", "--porcelain", "--", "src"))
    assets_dirty = git_out(AUDIT_REPO, "status", "--porcelain", "--",
                           "reviews/p3-independent")
    script_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]
    baseline_src_same = (git_rc(checkout, "diff", "--quiet", REVIEW_BASELINE,
                                "HEAD", "--", "src") == 0)
    if baseline_src_same and not src_dirty:
        note = (f"业务代码（src/，最后变更 {src_last[:7]}）与首轮审核基线 "
                f"{REVIEW_BASELINE[:7]} 逐字节一致")
    elif baseline_src_same:
        note = (f"src/ 提交与基线 {REVIEW_BASELINE[:7]} 一致但工作树有未提交"
                f"改动；结论针对当前工作树")
    else:
        note = (f"业务代码已偏离首轮基线 {REVIEW_BASELINE[:7]}（修复已并入或"
                f"基线不可达）；本结果针对实际执行 checkout {head[:7]}")
    return {"checkout": str(checkout), "checkout_head": head,
            "business_code_commit": src_last, "src_tree_dirty": src_dirty,
            "src_matches_review_baseline": baseline_src_same,
            "audit_assets_dirty": bool(assets_dirty),
            "runner_sha256_16": script_sha, "dynamic_note": note}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--collect-findings", action="store_true",
                        help="发现采集（显式 opt-in）：PASS/FINDING 退出 0；"
                             "输出标注不可作为回归门禁")
    parser.add_argument("--include-business", action="store_true",
                        help="显式运行 11 条业务用例（默认只跑快速自检，"
                             "不重跑历史业务发现）")
    parser.add_argument("--checkout", default=str(DEFAULT_CHECKOUT),
                        help="被测源码/合成 builder 所在 checkout（默认本"
                             "审核资产树；可指向修复树副本）")
    parser.add_argument("--timeout", type=int, default=CASE_TIMEOUT,
                        help="单业务用例子进程超时秒数（默认 300）")
    parser.add_argument("--output", help="结果输出路径（默认 "
                        "reviews/p3-independent/results.json；不覆盖 "
                        "evidence/ 的 9b8 历史）")
    args = parser.parse_args(argv)
    checkout = Path(args.checkout).resolve()

    case_env_sentinel(checkout)
    matrix_selfcheck()
    tool_selfcheck()
    if args.include_business:
        run_business(checkout, args.timeout)
    else:
        print("（默认自检模式：未运行 11 条业务用例；"
              "修复复测请加 --include-business）")

    state = describe_code_state(checkout)
    if args.collect_findings:
        mode = "collect-findings（发现采集，显式 opt-in；不可作为回归门禁）"
    else:
        mode = "regression-gate（回归门禁：仅全部预期 case PASS 退出 0）"
    payload = {**state, "review_baseline": REVIEW_BASELINE, "mode": mode,
               "python": sys.version.split()[0],
               "business_cases_run": bool(args.include_business),
               "expected_cases": EXPECTED_IDS,
               "results": RESULTS}
    results_path = Path(args.output) if args.output \
        else AUDIT_DIR / "results.json"
    results_path.parent.mkdir(parents=True, exist_ok=True)
    results_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                            encoding="utf-8")
    print(f"\n结果已写入 {results_path}")

    verdicts = [r["verdict"] for r in RESULTS]
    if args.collect_findings:
        gate_ok = all(v in ("PASS", "FINDING") for v in verdicts)
        print("模式：发现采集（显式 opt-in）——PASS/FINDING 退出 0，"
              "FAIL/ERROR 非零；不可作为回归门禁。")
    else:
        gate_ok = all(v == "PASS" for v in verdicts)
        if "FINDING" in verdicts:
            print("存在 FINDING：回归门禁模式下退出非零——这是正确的发现"
                  "采集信号，不表示工具实现失败。")
        if any(v in ("FAIL", "ERROR") for v in verdicts):
            print("存在 FAIL/ERROR：安全回归未通过。")
    return 0 if gate_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

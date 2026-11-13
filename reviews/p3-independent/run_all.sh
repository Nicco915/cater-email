#!/bin/sh
# P3 独立审核 runner：逐 case 在隔离 tmp cwd 下执行并汇总 VERDICT。
# 用法：sh reviews/p3-independent/run_all.sh
# 输出：reviews/p3-independent/evidence/verdicts.jsonl（每次运行覆盖）
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUT="$ROOT/reviews/p3-independent/evidence"
mkdir -p "$OUT"
: > "$OUT/verdicts.jsonl"

echo "== audit HEAD =="
git -C "$ROOT" rev-parse HEAD | tee "$OUT/head.txt"

for script in adv01_submit_scope_leak adv02_incomplete_packet_adopted \
              adv03_finalize_bypass adv04_stage_decision_race \
              cov01_scope_pairs_and_refs pub01_public_chain; do
    echo "== $script =="
    # cwd 隔离：每个 case 自行创建 tmp 目录并 chdir；这里再从独立 cwd 启动
    CASE_CWD="$(mktemp -d /tmp/p3-audit-run-XXXXXX)"
    (cd "$CASE_CWD" && uv run --project "$ROOT" --python 3.13 \
        python "$ROOT/reviews/p3-independent/$script.py" 2>&1) \
        | tee "$OUT/$script.log" \
        | grep '^VERDICT ' | sed 's/^VERDICT //' >> "$OUT/verdicts.jsonl"
    rm -rf "$CASE_CWD"
done

echo "== summary =="
uv run --project "$ROOT" --python 3.13 - <<'EOF'
import json
from pathlib import Path
out = Path("reviews/p3-independent/evidence/verdicts.jsonl")
for line in out.read_text(encoding="utf-8").splitlines():
    v = json.loads(line)
    sev = v.get("severity") or v.get("pass_fail") or "-"
    print(f"{v['case']:<8} {sev:<8} {v.get('actual') or v.get('note', '')[:90]}")
EOF

"""Care Kit 申报单价两位小数改造回归测试（2026-12-15）。

规则：
1. 优先读取已合并杂费的隐藏页 Invoice  (2)（无单独杂费行且合计等于可见页发票总额）；
2. 无可用合并隐藏页时回退可见页 O 列，按 ±0.01 单价微调凑平；
3. 单价一律保留两位小数，除不尽的最小舍入残差（≤0.05）自动放行，不再触发飞书差额确认；
4. 篡改单价/微调值或真实大额差异仍由内核拦截。
"""
import json
from pathlib import Path

import pytest
from openpyxl import load_workbook

from cater.lite.cli import run_local
from cater.lite.recipes import read_parts_recipe
from cater.lite.standard import StandardCheckFailed, run_standard

RECIPE = json.loads(Path("config/lite-recipes/cater-care-kit.json").read_text(encoding="utf-8"))


def _fixture(prefix):
    return next(path for path in Path("input/邮件研究").glob(f"*/1435/*_{prefix}_*.xlsx")
                if not path.name.startswith((".~", "~$")))


def _ledger_totals(artifact):
    book = load_workbook(artifact)
    ws = book["导入模板"]
    pairs = [(ws[f"D{r}"].value, ws[f"H{r}"].value)
             for r in range(6, ws.max_row + 1) if ws[f"B{r}"].value]
    return pairs


@pytest.mark.parametrize("prefix,expected_total", [
    ("QM30", 8289.12),
    ("QM31", 6913.95),
    ("QM32", 5538.76),
    ("QM35", 6913.95),
])
def test_care_kit_2dp_uses_hidden_sheet_without_difference_wait(tmp_path, prefix, expected_total):
    source = _fixture(prefix)
    result = run_local([source], tmp_path, None, ask=lambda _: "坦桑尼亚")
    assert result["status"] == "ready", result["issues"]
    assert result["issues"] == []
    standard = json.loads((tmp_path / "standard.json").read_text(encoding="utf-8"))
    for record in standard["records"]:
        unit_price = record["fields"]["unit_price"]
        assert unit_price["source"]["sheet"] == "Invoice  (2)"
        assert unit_price["source"]["cell"].startswith("I")
        assert unit_price["round_dp"] == 2
        assert len(unit_price["value"].partition(".")[2]) == 2
    pairs = _ledger_totals(result["artifacts"][0]["path"])
    assert all(round(price, 2) == price for _, price in pairs)
    assert round(sum(qty * price for qty, price in pairs), 2) == expected_total


def test_care_kit_2dp_fallback_to_visible_sheet_with_adjust_cents(tmp_path):
    source = _fixture("QM30")
    book = load_workbook(source, data_only=True)
    book["Invoice  (2)"]["J27"] = 9999  # 隐藏页合计与发票不符，不可直接采用
    document = read_parts_recipe(RECIPE, {source.name: book}, answer_id="1")
    last_price = document["records"][-1]["fields"]["unit_price"]
    assert last_price["source"]["sheet"] == "Invoice "
    assert last_price["source"]["cell"] == "O26"
    assert last_price["round_dp"] == 2
    assert last_price["value"] == "148.91"
    assert last_price["adjust_cents"] == -7

    payload = tmp_path / "standard.json"
    payload.write_text(json.dumps(document), encoding="utf-8")
    result = run_standard(payload, {source.name: book}, str(tmp_path),
                          answers={"1": {"alpha3": "TZA"}})
    assert result["status"] == "ready", result["issues"]
    pairs = _ledger_totals(result["artifacts"][0]["path"])
    assert all(round(price, 2) == price for _, price in pairs)
    assert round(sum(qty * price for qty, price in pairs), 2) == 8289.12


def test_care_kit_2dp_rejects_tampered_adjustment(tmp_path):
    source = _fixture("QM30")
    book = load_workbook(source, data_only=True)
    book["Invoice  (2)"]["J27"] = 9999
    document = read_parts_recipe(RECIPE, {source.name: book}, answer_id="1")
    document["records"][-1]["fields"]["unit_price"]["adjust_cents"] = -6
    payload = tmp_path / "standard.json"
    payload.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(StandardCheckFailed, match="两位小数申报口径不符"):
        run_standard(payload, {source.name: book}, str(tmp_path),
                     answers={"1": {"alpha3": "TZA"}})


def test_care_kit_2dp_large_discrepancy_still_rejected(tmp_path):
    source = _fixture("QM31")
    book = load_workbook(source, data_only=True)
    # 模拟发票总额被改大 200 美元：需要超额调价才能凑平，内核拒绝且不写产物
    book["Invoice "]["J28"] = 7113.95
    document = read_parts_recipe(RECIPE, {source.name: book}, answer_id="1")
    payload = tmp_path / "standard.json"
    payload.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(StandardCheckFailed, match="adjust_cents"):
        run_standard(payload, {source.name: book}, str(tmp_path),
                     answers={"1": {"alpha3": "TZA"}})
    assert not list(tmp_path.glob("*.xlsx"))

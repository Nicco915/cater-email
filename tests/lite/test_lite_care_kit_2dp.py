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
    total = round(sum(qty * price for qty, price in pairs), 2)
    assert total == expected_total
    assert result["price_rounding"]["declared_total"] == f"{expected_total:.2f}"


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


@pytest.mark.parametrize("merged", [True, False])
def test_care_kit_rejects_consistent_but_unauthorized_price_change(tmp_path, merged):
    from decimal import Decimal

    source = _fixture("QM30")
    with source.open("rb") as file:
        book = load_workbook(file, data_only=True)
    if not merged:
        book["Invoice  (2)"]["J27"] = 9999
    document = read_parts_recipe(RECIPE, {source.name: book}, answer_id="1")
    price = document["records"][-1]["fields"]["unit_price"]
    price["adjust_cents"] = 100
    book_price = book[price["source"]["sheet"]][price["source"]["cell"]].value
    from cater.lite.recipes import _2dp

    price["value"] = str(_2dp(book_price) + Decimal("1"))
    payload = tmp_path / "standard.json"
    payload.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(StandardCheckFailed) as rejected:
        run_standard(payload, {source.name: book}, str(tmp_path),
                     answers={"1": {"alpha3": "TZA"}})
    assert rejected.value.code == "PRICE_ADJUST_INVALID"
    assert not list(tmp_path.glob("*.xlsx"))


@pytest.mark.parametrize("problem", ["duplicate", "missing", "quantity", "amount_column", "subtotal"])
def test_care_kit_rejects_invalid_coverage_before_writing(tmp_path, problem):
    source = _fixture("QM30")
    book = load_workbook(source, data_only=True)
    document = read_parts_recipe(RECIPE, {source.name: book}, answer_id="1")
    if problem == "duplicate":
        document["records"].append(document["records"][-1])
    elif problem == "missing":
        document["records"].pop()
    elif problem == "quantity":
        document["records"][0]["fields"]["qty"]["source"]["cell"] = "H13"
    elif problem == "amount_column":
        document["coverage"]["amount_column"] = "I"
    else:
        book["Invoice  (2)"]["J12"] = book["Invoice  (2)"]["J12"].value + 1
    payload = tmp_path / "standard.json"
    payload.write_text(json.dumps(document), encoding="utf-8")
    if problem in {"quantity", "amount_column"}:
        with pytest.raises(StandardCheckFailed):
            run_standard(payload, {source.name: book}, str(tmp_path),
                         answers={"1": {"alpha3": "TZA"}})
    else:
        result = run_standard(payload, {source.name: book}, str(tmp_path),
                              answers={"1": {"alpha3": "TZA"}})
        assert result["status"] != "ready"
        assert any(issue["code"] == "STANDARD_CHECK" for issue in result["issues"])
    assert not list(tmp_path.glob("*.xlsx"))


@pytest.mark.parametrize("amount", [20, "20.00"])
def test_ordinary_parts_accepts_numeric_or_text_line_amount(tmp_path, amount):
    from test_lite_submission_feedback import make_workbook, parts_doc

    source = make_workbook(tmp_path / "parts.xlsx")
    book = load_workbook(source, data_only=True)
    book["Invoice"]["F19"] = amount
    payload = tmp_path / "standard.json"
    payload.write_text(json.dumps(parts_doc(source, "E11")), encoding="utf-8")
    result = run_standard(payload, {source.name: book}, str(tmp_path),
                          answers={"1": {"alpha3": "TZA"}})
    assert result["status"] == "ready", result["issues"]


@pytest.mark.parametrize("residual,ready", [(0.05, True), (0.06, False)])
def test_care_kit_checks_actual_declared_total_against_invoice(tmp_path, residual, ready):
    source = _fixture("QM30")
    book = load_workbook(source, data_only=True)
    invoice = book["Invoice "]
    for row in range(12, 27):
        invoice[f"H{row}"], invoice[f"O{row}"], invoice[f"P{row}"] = 100, 1, 100
    invoice["P28"] = 1500
    invoice["J28"] = 1500 + residual
    document = read_parts_recipe(RECIPE, {source.name: book}, answer_id="1")
    payload = tmp_path / "standard.json"
    payload.write_text(json.dumps(document), encoding="utf-8")
    result = run_standard(payload, {source.name: book}, str(tmp_path),
                          answers={"1": {"alpha3": "TZA"}})
    assert (result["status"] == "ready") is ready
    if ready:
        assert result["issues"] == []
    else:
        assert result["invoice_difference"]["final_total"] == "1500.00"
        assert result["invoice_difference"]["invoice_total"] == "1500.06"
        assert not list(tmp_path.glob("*.xlsx"))


def test_care_kit_missing_invoice_total_is_clean_rejection_not_typeerror(tmp_path):
    source = _fixture("QM30")
    book = load_workbook(source, data_only=True)
    book["Invoice  (2)"]["J27"] = 9999  # 强制走可见页回退
    book["Invoice "]["J28"] = None
    # 配方不吞异常，交回模型路径
    assert read_parts_recipe(RECIPE, {source.name: book}, answer_id="1") is None

    from cater.lite.recipes import _2dp
    document = read_parts_recipe(RECIPE, {source.name: load_workbook(source, data_only=True)},
                                 answer_id="1")
    # 改为可见页 O/P 引用，直达内核回退分支的 _fallback_price_adjustments
    document["coverage"] = {"first": 12, "last": 26, "key_column": "D",
                            "amount_column": "P", "total_cell": "P28"}
    for record in document["records"]:
        row = record["row"]
        for field, col in (("part_code", "D"), ("qty", "H"), ("net_weight", "L"), ("coo", "C")):
            record["fields"][field]["source"] = {
                "type": "workbook", "file": source.name, "sheet": "Invoice ", "cell": f"{col}{row}"}
        raw_o = book["Invoice "][f"O{row}"].value
        record["fields"]["unit_price"] = {
            "source": {"type": "workbook", "file": source.name, "sheet": "Invoice ", "cell": f"O{row}"},
            "round_dp": 2, "value": str(_2dp(raw_o))}
    payload = tmp_path / "standard.json"
    payload.write_text(json.dumps(document), encoding="utf-8")
    book["Invoice "]["J28"] = None
    with pytest.raises(StandardCheckFailed) as rejected:
        run_standard(payload, {source.name: book}, str(tmp_path),
                     answers={"1": {"alpha3": "TZA"}})
    assert rejected.value.code == "MISSING_TOTAL"
    assert not list(tmp_path.glob("*.xlsx"))


@pytest.mark.parametrize("merged", [True, False])
def test_model_path_applies_care_kit_2dp_rules(tmp_path, monkeypatch, merged):
    """模型路径（绕过配方）：1 隐藏页直接两位小数出表；2 可见页按内核返回的调价值重提。"""
    import copy

    from cater.lite import recipes as recipes_mod
    from cater.lite.recipes import _2dp

    monkeypatch.setattr(recipes_mod, "read_recipe", lambda *args, **kwargs: None)
    source = _fixture("QM30")
    book = load_workbook(source, data_only=True)
    if not merged:
        book["Invoice  (2)"]["J27"] = 9999
    template = read_parts_recipe(RECIPE, {source.name: load_workbook(source, data_only=True)},
                                 answer_id="1")
    if not merged:
        template["coverage"] = {"first": 12, "last": 26, "key_column": "D",
                                "amount_column": "P", "total_cell": "P28"}
        for record in template["records"]:
            row = record["row"]
            for field, col in (("part_code", "D"), ("qty", "H"), ("net_weight", "L"), ("coo", "C")):
                record["fields"][field]["source"] = {
                    "type": "workbook", "file": source.name, "sheet": "Invoice ", "cell": f"{col}{row}"}
            record["fields"]["unit_price"] = {
                "source": {"type": "workbook", "file": source.name, "sheet": "Invoice ", "cell": f"O{row}"},
                "round_dp": 2, "value": str(_2dp(book["Invoice "][f"O{row}"].value))}

    calls = []

    def complete(messages, tools):
        last = messages[-1]
        if last["role"] == "user":
            return {"role": "assistant", "content": None, "tool_calls": [{
                "id": "ask-1", "type": "function",
                "function": {"name": "ask_business",
                             "arguments": json.dumps({"question": "请确认本票目的国。"})}}]}
        payload = json.loads(last["content"])
        calls.append(payload)
        document = copy.deepcopy(template)
        if last.get("tool_call_id") != "ask-1" and "observed" in payload:
            # 模拟模型读取内核返回的期望值并修正末行单价
            observed = payload["observed"]
            target = next(r for r in document["records"] if r["row"] == observed["row"])
            target["fields"]["unit_price"]["value"] = observed["expected_value"]
            if observed["expected_adjust_cents"]:
                target["fields"]["unit_price"]["adjust_cents"] = observed["expected_adjust_cents"]
        return {"role": "assistant", "content": None, "tool_calls": [{
            "id": f"submit-{len(calls)}", "type": "function",
            "function": {"name": "submit_standard",
                         "arguments": json.dumps({"document": document}, ensure_ascii=False)}}]}

    ticket_source = source
    if not merged:
        ticket_source = tmp_path / source.name
        book.save(ticket_source)  # 落盘无合并隐藏页的副本供 run_local 读取
    result = run_local([ticket_source], tmp_path / "out", complete,
                       ask=lambda _: "坦桑尼亚")
    assert result["status"] == "ready", result["issues"]
    if merged:
        assert len(calls) == 1  # 2 次模型调用（ask + submit）即出表
    else:
        assert len(calls) == 2  # 3 次模型调用：第 2 次收到内核期望调价值，第 3 次修正出表
        assert calls[1]["code"] == "PRICE_ADJUST_INVALID"
        assert calls[1]["observed"] == {
            "row": 26, "expected_value": "148.91",
            "expected_adjust_cents": -7, "submitted_value": "148.98"}

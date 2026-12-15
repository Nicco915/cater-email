from pathlib import Path

import pytest
from openpyxl import load_workbook

from cater.core.api import import_machine_reference
from cater.lite.cli import run_local
from lite_baseline import cells


@pytest.mark.parametrize("prefix,expected_total", [
    ("QM30", 8289.12),   # 隐藏页末行 148.911666… 保留两位小数为 148.91，残差 -0.02 自动放行
    ("QM31", 6913.95),   # 隐藏页已手工凑平到发票总额
    ("QM32", 5538.76),
    ("QM35", 6913.95),
])
def test_care_kit_recipe_uses_merged_hidden_sheet_2dp_without_confirmation(tmp_path, prefix, expected_total):
    workbook = next(path for path in Path("input/邮件研究").glob(f"*/1435/*_{prefix}_*.xlsx")
                    if not path.name.startswith((".~", "~$")))
    recipe = Path("config/lite-recipes/cater-care-kit.json")
    result = run_local([workbook], tmp_path, None, ask=lambda _: "坦桑尼亚")
    assert result["status"] == "ready", result["issues"]
    assert result["issues"] == []
    assert Path(result["reading_recipe"]).resolve() == recipe.resolve()
    assert not (tmp_path / "conversation.json").exists()
    book = load_workbook(result["artifacts"][0]["path"])
    ws = book["导入模板"]
    prices = [ws[f"H{r}"].value for r in range(6, ws.max_row + 1) if ws[f"B{r}"].value]
    qtys = [ws[f"D{r}"].value for r in range(6, ws.max_row + 1) if ws[f"B{r}"].value]
    assert prices and all(round(price, 2) == price for price in prices)
    assert round(sum(qty * price for qty, price in zip(qtys, prices)), 2) == expected_total


def test_second_1433_ticket_uses_recipe_without_model(tmp_path):
    workbook = next(Path("input/邮件研究").glob("*/1433/*CQLMIT261026M-2--*.xlsx"))
    recipe = Path("config/lite-recipes/cater-1433-machine.json")
    database = next(Path("database").glob("*.xlsx"))
    result = run_local(
        [workbook, workbook.parent / "body_4.html"], tmp_path, None,
        references={"machines": import_machine_reference(str(database))},
        recipe=recipe, ask=lambda _: "KAZ 哈萨克斯坦")
    assert result["status"] == "ready", result["issues"]
    assert Path(result["reading_recipe"]).resolve() == recipe.resolve()
    assert not (tmp_path / "conversation.json").exists()
    golden = next(Path("output/整机").glob("Agent最小测试*/CQLMIT261026M-2"))
    assert len(result["artifacts"]) == 2
    for artifact in result["artifacts"]:
        assert cells(artifact["path"]) == cells(golden / artifact["filename"], read_only=False)

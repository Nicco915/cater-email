from pathlib import Path

from cater.core.api import import_machine_reference
from cater.lite.cli import run_local
from lite_baseline import cells


def test_second_1433_ticket_uses_recipe_without_model(tmp_path):
    workbook = next(Path("input/邮件研究").glob("*/1433/*CQLMIT261026M-2--*.xlsx"))
    recipe = Path("config/lite-recipes/cater-1433-machine.json")
    database = next(Path("database").glob("*.xlsx"))
    result = run_local(
        [workbook, workbook.parent / "body_4.html"], tmp_path, None,
        references={"machines": import_machine_reference(str(database))},
        recipe=recipe, ask=lambda _: "KAZ 哈萨克斯坦")
    assert result["status"] == "ready", result["issues"]
    assert result["reading_recipe"] == str(recipe)
    assert not (tmp_path / "conversation.json").exists()
    golden = next(Path("output/整机").glob("Agent最小测试*/CQLMIT261026M-2"))
    assert len(result["artifacts"]) == 2
    for artifact in result["artifacts"]:
        assert cells(artifact["path"]) == cells(golden / artifact["filename"], read_only=False)

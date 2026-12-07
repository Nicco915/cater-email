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
    assert Path(result["reading_recipe"]).resolve() == recipe.resolve()
    assert not (tmp_path / "conversation.json").exists()
    golden = next(Path("output/整机").glob("Agent最小测试*/CQLMIT261026M-2"))
    assert len(result["artifacts"]) == 2
    for artifact in result["artifacts"]:
        assert cells(artifact["path"]) == cells(golden / artifact["filename"], read_only=False)


def test_qm35_reuses_qm30_layout_and_still_requires_confirmation(tmp_path):
    workbook = next(path for path in Path("input/邮件研究").glob("*/1435/*_QM35_*.xlsx")
                    if not path.name.startswith((".~", "~$")))
    recipe = Path("config/lite-recipes/cater-care-kit.json")
    options = dict(ask=lambda _: "ARE 阿联酋")
    waiting = run_local([workbook], tmp_path, None, **options)
    assert waiting["status"] == "waiting_input"
    assert waiting["issues"][0]["code"] == "INVOICE_DIFFERENCE"
    assert not list(tmp_path.glob("*.xlsx"))

    def historical_confirmation(pending):
        assert pending == dict(ticket="CQLALB261104OHCB", currency="USD",
                               final_total="6914.00", invoice_total="6913.95", difference="0.05")
        return dict(pending, type="invoice_difference_confirmed",
                    channel="feishu", reply_id="historical-QM35-fixture")

    result = run_local([workbook], tmp_path, None, confirm_difference=historical_confirmation, **options)
    assert result["status"] == "ready", result["issues"]
    assert Path(result["reading_recipe"]).resolve() == recipe.resolve()
    assert not (tmp_path / "conversation.json").exists()
    golden = next(Path("output/配件").glob("Agent最小测试*/QM35/*.xlsx"))
    assert cells(result["artifacts"][0]["path"]) == cells(golden, read_only=False)

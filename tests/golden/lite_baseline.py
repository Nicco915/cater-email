"""Run from the repository root with PYTHONPATH=src python3 tests/golden/lite_baseline.py."""
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import load_workbook
from cater.core.api import import_machine_reference, process_job


def cells(path, *, read_only=True):
    workbook = load_workbook(path, read_only=read_only)
    try:
        return {sheet.title: {c.coordinate: c.value for row in sheet for c in row
                              if c.value is not None} for sheet in workbook}
    finally:
        workbook.close()


def main():
    references = import_machine_reference(str(next(Path("database").glob("*.xlsx"))))
    sources = next(Path("input/邮件研究").glob("*/1433")).parent
    cases = [("parts", "1435", "*_QM*_*.xlsx", "配件", "ARE", "阿联酋", 4),
             ("machine", "1433", "*.xlsx", "整机", "KAZ", "哈萨克斯坦", 8)]
    for kind, folder, pattern, label, country, name, count in cases:
        files = sorted((sources / folder).glob(pattern))
        if len(files) != count:
            raise ValueError(f"{folder}: expected {count} inputs, found {len(files)}")
        for path in files:
            ticket = (path.stem.split("_")[-2] if kind == "parts"
                      else path.stem.split("--")[1])
            golden = next(Path("output", label).glob(f"Agent最小测试*/{ticket}"))
            with TemporaryDirectory() as directory:
                result = process_job(dict(task_id=ticket, kind=kind,
                    sources=[dict(path=str(path.resolve()), filename=path.name)],
                    mail=dict(html=(path.parent / "body_4.html").read_text()),
                    destination=dict(alpha3=country, name=name),
                    references=dict(machines=references, countries=[], machine_aliases={}),
                    overrides=[], output_dir=directory))
                print(ticket, result["status"],
                      sorted({issue["code"] for issue in result["issues"]}))
                if result["status"] == "ready":
                    expected = sorted(golden.glob("*.xlsx"))
                    artifacts = result["artifacts"]
                    assert len(artifacts) == len(expected)
                    for artifact in artifacts:
                        reference = expected[0] if kind == "parts" else golden / artifact["filename"]
                        print(artifact["filename"], "MATCH" if cells(reference, read_only=False) ==
                              cells(artifact["path"]) else "DIFFERENT")


if __name__ == "__main__":
    main()

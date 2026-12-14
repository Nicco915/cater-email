"""Exercise the operator delete entry points against a pending archive operation."""


import pytest

from cater.lite import archive, ops


TASK = "om_retry_identity"


def archive_ticket(root):
    task = root / TASK
    (task / "input").mkdir(parents=True)
    (task / "done.json").write_text('{"business_identity":"OLD"}', encoding="utf-8")
    return archive.archive_task(root, TASK, {"tickets": ["OLD"], "source_id": "source"})


def delete_ticket(root, batch):
    if batch:
        return ops.batch_delete(root, [TASK])
    return ops.delete(root, TASK, confirm="DELETE")


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("replacement", ["new_identity", "same_identity"])
def test_delete_retry_keeps_replacement_and_pending_operation(tmp_path, batch, replacement):
    directory = archive_ticket(tmp_path)
    with ops.task_lock(tmp_path, TASK):
        marker = archive.begin_index_removal(tmp_path, TASK, op="delete")
    if replacement == "same_identity":
        # Keep the original directory alive, so its filesystem identity
        # cannot be reused by a replacement with the same business ticket.
        directory.rename(tmp_path / "original")
        (directory / "input").mkdir(parents=True)
        (directory / "done.json").write_text('{"business_identity":"OLD"}', encoding="utf-8")
    else:
        (directory / "done.json").write_text('{"business_identity":"NEW"}', encoding="utf-8")
    original = directory / "input" / "new.xlsx"
    original.write_bytes(b"new input")
    index_before = archive.find(tmp_path, task=TASK)

    assert archive.resume_interrupted(tmp_path) == [(TASK, "conflict")]
    with pytest.raises(ops.OpRefused, match="无法确认待删除目录仍为原任务"):
        delete_ticket(tmp_path, batch)
    assert original.read_bytes() == b"new input"
    assert archive.find(tmp_path, task=TASK) == index_before
    assert archive._load_marker(tmp_path, TASK) == marker


@pytest.mark.parametrize("batch", [False, True])
def test_delete_retry_refuses_other_operation_marker(tmp_path, batch):
    directory = archive_ticket(tmp_path)
    with ops.task_lock(tmp_path, TASK):
        marker = archive.begin_index_removal(tmp_path, TASK, op="unarchive")
    with pytest.raises(ops.OpRefused, match="存在其他未完成操作"):
        delete_ticket(tmp_path, batch)
    assert directory.is_dir()
    assert archive._load_marker(tmp_path, TASK) == marker


@pytest.mark.parametrize("batch", [False, True])
def test_delete_retry_finishes_original_partial_deletion(tmp_path, batch):
    directory = archive_ticket(tmp_path)
    with ops.task_lock(tmp_path, TASK):
        archive.begin_index_removal(tmp_path, TASK, op="delete")
    # rmtree removed a metadata file before encountering a locked workbook.
    (directory / "done.json").unlink()

    delete_ticket(tmp_path, batch)

    assert not directory.exists()
    assert not archive.find(tmp_path, task=TASK)
    assert archive._load_marker(tmp_path, TASK) is None


def test_delete_retry_with_only_index_pending_preserves_active_task(tmp_path):
    directory = archive_ticket(tmp_path)
    with ops.task_lock(tmp_path, TASK):
        archive.begin_index_removal(tmp_path, TASK, op="delete")
    directory.rename(tmp_path / "removed")
    active = tmp_path / TASK
    (active / "input").mkdir(parents=True)
    original = active / "input" / "new.xlsx"
    original.write_bytes(b"new input")

    with pytest.raises(ops.OpRefused, match="存在其他未完成操作"):
        archive.archive_task(tmp_path, TASK, {"tickets": ["NEW"]})
    delete_ticket(tmp_path, batch=False)

    assert original.read_bytes() == b"new input"
    assert not archive.find(tmp_path, task=TASK)
    assert archive._load_marker(tmp_path, TASK) is None

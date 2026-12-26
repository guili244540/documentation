"""Tests for the ``purge-old-testlog-files`` activity against a fake Files API.

The activity is called directly (outside a workflow it runs locally) with the
``_files_client`` seam replaced by an in-memory fake and ``_now`` replaced by a
fake clock, so no test reaches the network and no real waiting happens.
"""

import base64

import pytest

from test_update_qa_records import FakeFilesAPI, install_fake_files
from worker.workflows import qr_mistral_files
from worker.workflows.qr_mistral_files import (
    PURGE_MAX_AGE,
    PublishQaRecordsFileInput,
    PurgeOldQaRecordsFilesInput,
    publish_qa_records_file,
    purge_old_qa_records_files,
)

CONTENT = b"fake-xlsx-bytes"


def make_input() -> PublishQaRecordsFileInput:
    return PublishQaRecordsFileInput(
        base64_content=base64.b64encode(CONTENT).decode("ascii"),
        file_name="Response Repository Matrix.xlsx",
    )


class Clock:
    def __init__(self, now: float = 1_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


async def test_purge_deletes_only_registered_entries_older_than_5_min(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = FakeFilesAPI()
    install_fake_files(monkeypatch, files)
    clock = Clock()
    monkeypatch.setattr(qr_mistral_files, "_now", clock)
    stale_at = clock.now - PURGE_MAX_AGE.total_seconds() - 1
    qr_mistral_files._published_registry.update({"file-old": stale_at, "file-new": clock.now})
    files.existing.update({"file-old", "file-new"})  # both exist remotely

    deleted = await purge_old_qa_records_files(PurgeOldQaRecordsFilesInput())

    assert deleted == 1
    # Only the registered stale id is deleted — a foreign same-named file would never be listed.
    assert files.deleted == ["file-old"]
    assert qr_mistral_files._published_registry == {"file-new": clock.now}


async def test_purge_with_empty_registry_deletes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = FakeFilesAPI()
    install_fake_files(monkeypatch, files)
    monkeypatch.setattr(qr_mistral_files, "_now", Clock())

    # Post-restart state: the registry is empty, so the previous upload is orphaned
    # until manual deletion and the purge must not guess via files.list.
    assert await purge_old_qa_records_files(PurgeOldQaRecordsFilesInput()) == 0
    assert files.deleted == []


async def test_purged_file_is_reuploaded_on_next_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = FakeFilesAPI()
    install_fake_files(monkeypatch, files)
    clock = Clock()
    monkeypatch.setattr(qr_mistral_files, "_now", clock)

    published = await publish_qa_records_file(make_input())
    assert published.file_id == "file-1"
    clock.now += PURGE_MAX_AGE.total_seconds() + 1

    assert await purge_old_qa_records_files(PurgeOldQaRecordsFilesInput()) == 1
    assert files.deleted == ["file-1"]
    assert qr_mistral_files._published_registry == {}

    # A later read uploads a fresh copy instead of referencing the purged file-1.
    again = await publish_qa_records_file(make_input())
    assert again.file_id == "file-2"
    assert len(files.uploads) == 2


async def test_purge_treats_a_404_delete_as_already_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = FakeFilesAPI()
    install_fake_files(monkeypatch, files)
    clock = Clock()
    monkeypatch.setattr(qr_mistral_files, "_now", clock)
    qr_mistral_files._published_registry["file-old"] = clock.now - PURGE_MAX_AGE.total_seconds() - 1
    files.delete_remotely("file-old")  # deleted manually: the worker's delete will 404

    assert await purge_old_qa_records_files(PurgeOldQaRecordsFilesInput()) == 1
    assert files.deleted == []  # nothing was actually deleted remotely
    assert qr_mistral_files._published_registry == {}


async def test_failed_delete_keeps_the_entry_for_the_next_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = FakeFilesAPI(fail_delete=True)
    install_fake_files(monkeypatch, files)
    clock = Clock()
    monkeypatch.setattr(qr_mistral_files, "_now", clock)
    qr_mistral_files._published_registry["file-old"] = clock.now - PURGE_MAX_AGE.total_seconds() - 1
    files.existing.add("file-old")

    assert await purge_old_qa_records_files(PurgeOldQaRecordsFilesInput()) == 0
    assert files.deleted == []  # the delete was attempted and failed
    assert list(qr_mistral_files._published_registry) == ["file-old"]

"""Tests for the ``publish-testlog-file`` activity against a fake Files API.

The activity is called directly (outside a workflow it runs locally) with the
``_files_client`` seam replaced by an in-memory fake, so no test reaches the network.
"""

import base64

import pytest

import utils.mistral
from test_update_qa_records import FakeFilesAPI, install_fake_files
from worker.workflows import qr_mistral_files
from worker.workflows.qr_mistral_files import (
    PublishedFile,
    PublishQaRecordsFileInput,
    publish_qa_records_file,
)

CONTENT = b"fake-xlsx-bytes"


def make_input() -> PublishQaRecordsFileInput:
    return PublishQaRecordsFileInput(
        base64_content=base64.b64encode(CONTENT).decode("ascii"),
        file_name="Response Repository Matrix.xlsx",
    )


async def test_upload_returns_file_id_and_signed_url(monkeypatch: pytest.MonkeyPatch) -> None:
    files = FakeFilesAPI()
    install_fake_files(monkeypatch, files)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")

    published = await publish_qa_records_file(make_input())

    assert published.file_id == "file-1"
    assert published.signed_url == "https://files.test/signed/file-1?expiry=1"
    assert "test-token" not in published.file_id
    assert "test-token" not in published.signed_url
    assert len(files.uploads) == 1
    upload = files.uploads[0]
    assert upload["file"]["file_name"] == "Response Repository Matrix.xlsx"
    assert upload["file"]["content"] == CONTENT
    assert upload["purpose"] == "ocr"
    assert upload["visibility"] == "workspace"
    assert upload["expiry"] is None  # not sent: the proven upload call omits it
    assert files.signed_urls == [{"file_id": "file-1", "expiry": 1}]  # shortest accepted TTL
    assert list(qr_mistral_files._published_registry) == ["file-1"]  # registered for the purge


async def test_every_call_uploads_a_fresh_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    files = FakeFilesAPI()
    install_fake_files(monkeypatch, files)

    first = await publish_qa_records_file(make_input())
    second = await publish_qa_records_file(make_input())  # same bytes: still a fresh upload

    assert first.file_id == "file-1"
    assert second.file_id == "file-2"
    assert len(files.uploads) == 2  # no cache: every call uploads
    assert files.signed_urls == [  # a signed URL is minted per upload (full TTL each time)
        {"file_id": "file-1", "expiry": 1},
        {"file_id": "file-2", "expiry": 1},
    ]
    assert files.deleted == []  # previous uploads are never deleted eagerly
    # Both uploads are registered for the retention purge.
    assert set(qr_mistral_files._published_registry) == {"file-1", "file-2"}


async def test_signed_url_failure_keeps_the_file_id(monkeypatch: pytest.MonkeyPatch) -> None:
    files = FakeFilesAPI(fail_sign=True)
    install_fake_files(monkeypatch, files)

    published = await publish_qa_records_file(make_input())

    assert published.file_id == "file-1"
    assert published.signed_url == ""
    assert files.signed_urls == []
    assert list(qr_mistral_files._published_registry) == ["file-1"]


async def test_upload_failure_returns_empty_and_registers_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = FakeFilesAPI(fail=True)
    install_fake_files(monkeypatch, files)

    published = await publish_qa_records_file(make_input())
    assert published == PublishedFile()
    assert qr_mistral_files._published_registry == {}

    # A later attempt with the API back up succeeds and is registered for the purge.
    files.fail = False
    published = await publish_qa_records_file(make_input())
    assert published.file_id == "file-1"
    assert list(qr_mistral_files._published_registry) == ["file-1"]


def test_files_client_prefers_the_files_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    spent: list[str] = []
    monkeypatch.setattr(
        utils.mistral, "mistral_client_with_api_key", lambda key: spent.append(key) or "key-client"
    )
    monkeypatch.setattr(utils.mistral, "mistral_client", lambda: "sa-token-client")

    monkeypatch.setenv("FILES_API_KEY", "files-key")
    assert qr_mistral_files._files_client() == "key-client"
    assert spent == ["files-key"]

    monkeypatch.delenv("FILES_API_KEY")
    assert qr_mistral_files._files_client() == "sa-token-client"

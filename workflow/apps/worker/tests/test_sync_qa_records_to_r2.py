"""Tests for the ``sync-testlog-to-r2`` workflow and its backup activities.

The GitHub contents API is replaced through the ``_github_async_client`` seam of
``update_qa_records`` (reused via import) and the S3 client through the ``_r2_client``
seam, so no test reaches the network. Activity tests call the activities directly;
workflow tests run the full workflow in Temporal's time-skipping test environment.
"""

import asyncio
import base64
import json
import re
from types import SimpleNamespace
from urllib.parse import unquote

import httpx
import pytest
from botocore.exceptions import ClientError

from mistralai.workflows import WorkflowError
from mistralai.workflows.testing import create_test_worker

from test_update_qa_records import CLIENT_TIMEOUT, WORKFLOW_EXECUTION_TIMEOUT
from worker.workflows import r2_common, sync_qa_records_to_r2, update_qa_records
from worker.workflows.sync_qa_records_to_r2 import (
    BackupEnvVarsInput,
    BackupFilesInput,
    BackupSkillsInput,
    BackupTimestampInput,
    PruneBackupsInput,
    SyncQaRecordsToR2,
    r2_backup_envvars,
    r2_backup_files,
    r2_backup_skills,
    r2_backup_timestamp,
    r2_prune_backups,
)
from worker.workflows.qa_records_workbook import XLSX_MEDIA_TYPE

WORKBOOK_PATH = "Response Repository Matrix.xlsx"
README_PATH = "README.md"
WORKBOOK_CONTENT = b"fake-xlsx-bytes"
README_CONTENT = b"# fake readme\n"
NOW_TS = "20261212221500"
ROOT = "bk"
PREFIX = f"{ROOT}/{NOW_TS}"

R2_ENV = {
    "R2_ACCESS_KEY_ID": "r2-access-key",
    "R2_SECRET_ACCESS_KEY": "r2-secret-key",
    "R2_ENDPOINT_URL": "https://accountid.r2.cloudflarestorage.com",
}

FILE_SECTION = {
    "origin": "gitrepo",
    "list": [WORKBOOK_PATH, README_PATH],
    "destbucket": "docs",
    "destfolder": "bk",
    "destsubfolder": "files",
}
SKILL_SECTION = {
    "origin": "aiskill",
    "list": ["update-github-log", "sync-testlog-to-r2"],
    "destbucket": "docs",
    "destfolder": "bk",
    "destsubfolder": "skill",
}
FILE_BACKUP_ENV = json.dumps({"file": FILE_SECTION})
SKILL_BACKUP_ENV = json.dumps({"skill": SKILL_SECTION})
BACKUP_ENV = json.dumps({"file": FILE_SECTION, "skill": SKILL_SECTION})

GITHUB_FILES = {
    WORKBOOK_PATH: (WORKBOOK_CONTENT, "blob-workbook"),
    README_PATH: (README_CONTENT, "blob-readme"),
}


_UNSET = object()


class FakeR2:
    """Serves the S3 ``put_object``/``list_objects_v2``/``delete_objects`` calls from memory."""

    def __init__(self, error: Exception | None = None) -> None:
        self.put_objects: list[dict] = []
        self.error = error
        self.objects: dict[tuple[str, str], bytes] = {}
        self.deleted: list[str] = []
        self.list_error: Exception | None = None
        self.delete_error: Exception | None = None
        self.list_tokens: list[str | None] = []

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str) -> dict:
        if self.error is not None:
            raise self.error
        self.put_objects.append(
            {"Bucket": Bucket, "Key": Key, "Body": Body, "ContentType": ContentType}
        )
        self.objects[(Bucket, Key)] = Body
        return {"ETag": '"fake-etag"'}

    def list_objects_v2(self, *, Bucket: str, Prefix: str = "", ContinuationToken=_UNSET, **kwargs) -> dict:
        if self.list_error is not None:
            raise self.list_error
        if ContinuationToken is _UNSET:
            token = None
        elif ContinuationToken is None:
            raise TypeError(
                "Invalid type for parameter ContinuationToken, value: None, "
                "type: <class 'NoneType'>, valid types: <class 'str'>"
            )
        else:
            token = ContinuationToken
        self.list_tokens.append(token)
        keys = sorted(
            key for (bucket, key) in self.objects if bucket == Bucket and key.startswith(Prefix)
        )
        start = int(token) if token else 0
        page = keys[start : start + 2]
        truncated = start + 2 < len(keys)
        return {
            "IsTruncated": truncated,
            "Contents": [{"Key": key} for key in page],
            "NextContinuationToken": str(start + 2) if truncated else None,
        }

    def delete_objects(self, *, Bucket: str, Delete: dict, **kwargs) -> dict:
        if self.delete_error is not None:
            raise self.delete_error
        keys = [obj["Key"] for obj in Delete["Objects"]]
        self.deleted.extend(keys)
        for key in keys:
            self.objects.pop((Bucket, key), None)
        return {"Deleted": [{"Key": key} for key in keys]}


def client_error(code: str, status: int) -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": "fake"}, "ResponseMetadata": {"HTTPStatusCode": status}},
        "PutObject",
    )


def install_fake_r2(monkeypatch: pytest.MonkeyPatch, fake: FakeR2, **env_overrides: str) -> None:
    env = {**R2_ENV, "R2_ADDITIONAL": FILE_BACKUP_ENV, **env_overrides}
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(r2_common, "_r2_client", lambda cfg: fake)
    monkeypatch.setattr(sync_qa_records_to_r2, "_backup_timestamp_now", lambda: NOW_TS)


class FakeGitHubFiles:
    """Serves the GitHub contents API for many repo files, from memory."""

    def __init__(
        self,
        files: dict[str, tuple[bytes, str]],
        statuses: dict[str, int] | None = None,
        network_error: bool = False,
    ) -> None:
        self.files = files
        self.statuses = statuses or {}
        self.network_error = network_error

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.network_error:
            raise httpx.ConnectError("connection reset")
        if request.method != "GET":
            return httpx.Response(405, json={"message": "not handled"})
        path = unquote(request.url.path).split("/contents/", 1)[-1]
        if path in self.statuses:
            return httpx.Response(self.statuses[path], json={"message": "fake error"})
        if path not in self.files:
            return httpx.Response(404, json={"message": "not found"})
        content, sha = self.files[path]
        return httpx.Response(
            200,
            json={
                "sha": sha,
                "content": base64.b64encode(content).decode("ascii"),
                "encoding": "base64",
            },
        )

    def client_factory(self, cfg: dict) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(self.handler),
            base_url=cfg["base_url"],
            timeout=15,
        )


def install_fake_github_files(monkeypatch: pytest.MonkeyPatch, fake: FakeGitHubFiles) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setattr(update_qa_records, "_github_async_client", fake.client_factory)


def files_input() -> BackupFilesInput:
    return BackupFilesInput(ts=NOW_TS)


def skills_input() -> BackupSkillsInput:
    return BackupSkillsInput(ts=NOW_TS)


def envvars_input() -> BackupEnvVarsInput:
    return BackupEnvVarsInput(ts=NOW_TS)


async def test_files_backed_up_under_timestamp_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2)
    install_fake_github_files(monkeypatch, FakeGitHubFiles(GITHUB_FILES))

    result = await r2_backup_files(files_input())

    assert result.failed == []
    assert [f.path for f in result.backed_up] == [WORKBOOK_PATH, README_PATH]
    workbook, readme = result.backed_up
    assert workbook.bucket == "docs"
    assert workbook.key == f"{PREFIX}/files/{WORKBOOK_PATH}"
    assert workbook.blob_sha == "blob-workbook"
    assert workbook.size_bytes == len(WORKBOOK_CONTENT)
    assert readme.key == f"{PREFIX}/files/{README_PATH}"
    assert readme.blob_sha == "blob-readme"
    assert readme.size_bytes == len(README_CONTENT)
    puts = {p["Key"]: p for p in fake_r2.put_objects}
    assert set(puts) == {f"{PREFIX}/files/{WORKBOOK_PATH}", f"{PREFIX}/files/{README_PATH}"}
    assert puts[f"{PREFIX}/files/{WORKBOOK_PATH}"]["ContentType"] == XLSX_MEDIA_TYPE
    assert puts[f"{PREFIX}/files/{README_PATH}"]["ContentType"] == "text/markdown"
    assert puts[f"{PREFIX}/files/{WORKBOOK_PATH}"]["Body"] == WORKBOOK_CONTENT
    for put in puts.values():
        assert put["Bucket"] == "docs"
    assert "r2-access-key" not in str(result)
    assert "r2-secret-key" not in str(result)


async def test_backup_timestamp_matches_format() -> None:
    result = await r2_backup_timestamp(BackupTimestampInput())

    assert re.fullmatch(r"\d{14}", result.ts)


async def test_content_type_falls_back_to_octet_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2()
    env = json.dumps(
        {
            "file": {
                "origin": "gitrepo",
                "list": ["notes.txt"],
                "destbucket": "docs",
                "destfolder": "bk",
                "destsubfolder": "files",
            }
        }
    )
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    install_fake_github_files(monkeypatch, FakeGitHubFiles({"notes.txt": (b"hi", "blob-notes")}))

    result = await r2_backup_files(files_input())

    assert result.failed == []
    assert fake_r2.put_objects[0]["ContentType"] == "application/octet-stream"


async def test_destfolder_sets_backup_root(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_r2 = FakeR2()
    env = json.dumps({"file": {**FILE_SECTION, "destfolder": "backups"}})
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    install_fake_github_files(monkeypatch, FakeGitHubFiles(GITHUB_FILES))

    result = await r2_backup_files(files_input())

    assert result.failed == []
    assert result.backed_up[0].key == f"backups/{NOW_TS}/files/{WORKBOOK_PATH}"


async def test_file_defaults_root_bk_and_no_subfolder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2()
    env = json.dumps(
        {
            "file": {
                "origin": "gitrepo",
                "list": [WORKBOOK_PATH],
                "destbucket": "docs",
            }
        }
    )
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    install_fake_github_files(monkeypatch, FakeGitHubFiles(GITHUB_FILES))

    result = await r2_backup_files(files_input())

    assert result.failed == []
    assert result.backed_up[0].key == f"{PREFIX}/{WORKBOOK_PATH}"


async def test_file_section_absent_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=SKILL_BACKUP_ENV)

    result = await r2_backup_files(files_input())

    assert result.backed_up == []
    assert result.failed == []
    assert fake_r2.put_objects == []


async def test_missing_r2_credentials_fail_non_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2)
    monkeypatch.delenv("R2_SECRET_ACCESS_KEY")

    with pytest.raises(WorkflowError, match="r2_not_configured") as exc_info:
        await r2_backup_files(files_input())

    assert exc_info.value.non_retryable is True
    assert fake_r2.put_objects == []


async def test_missing_r2_additional_is_non_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_r2(monkeypatch, FakeR2())
    monkeypatch.delenv("R2_ADDITIONAL")

    with pytest.raises(WorkflowError, match="r2_not_configured") as exc_info:
        await r2_backup_files(files_input())

    assert exc_info.value.non_retryable is True


async def test_no_backup_section_is_non_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_r2(monkeypatch, FakeR2(), R2_ADDITIONAL="{}")

    with pytest.raises(WorkflowError, match="r2_not_configured") as exc_info:
        await r2_backup_files(files_input())

    assert exc_info.value.non_retryable is True


async def test_non_https_endpoint_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_r2(monkeypatch, FakeR2(), R2_ENDPOINT_URL="http://insecure.example")

    with pytest.raises(WorkflowError, match="r2_endpoint_url_not_https") as exc_info:
        await r2_backup_files(files_input())

    assert exc_info.value.non_retryable is True


async def test_missing_destbucket_is_non_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    env = json.dumps(
        {"file": {"origin": "gitrepo", "list": [WORKBOOK_PATH], "destfolder": "bk"}}
    )
    install_fake_r2(monkeypatch, FakeR2(), R2_ADDITIONAL=env)

    with pytest.raises(WorkflowError, match="r2_backup_destbucket_not_configured:file") as exc_info:
        await r2_backup_files(files_input())

    assert exc_info.value.non_retryable is True


async def test_file_origin_unsupported_is_non_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = json.dumps({"file": {**FILE_SECTION, "origin": "aiskill"}})
    install_fake_r2(monkeypatch, FakeR2(), R2_ADDITIONAL=env)

    with pytest.raises(WorkflowError, match="r2_backup_origin_unsupported:aiskill") as exc_info:
        await r2_backup_files(files_input())

    assert exc_info.value.non_retryable is True


async def test_file_list_invalid_is_non_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    env = json.dumps({"file": {**FILE_SECTION, "list": WORKBOOK_PATH}})
    install_fake_r2(monkeypatch, FakeR2(), R2_ADDITIONAL=env)

    with pytest.raises(WorkflowError, match="r2_backup_file_list_invalid") as exc_info:
        await r2_backup_files(files_input())

    assert exc_info.value.non_retryable is True


async def test_invalid_backup_json_is_non_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_r2(monkeypatch, FakeR2(), R2_ADDITIONAL="{file:{origin:gitrepo}}")

    with pytest.raises(WorkflowError, match="r2_additional_not_json") as exc_info:
        await r2_backup_files(files_input())

    assert exc_info.value.non_retryable is True


async def test_backup_config_not_an_object_is_non_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_r2(monkeypatch, FakeR2(), R2_ADDITIONAL='["file"]')

    with pytest.raises(WorkflowError, match="r2_additional_not_an_object") as exc_info:
        await r2_backup_files(files_input())

    assert exc_info.value.non_retryable is True


async def test_missing_file_is_recorded_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2)
    install_fake_github_files(
        monkeypatch, FakeGitHubFiles({WORKBOOK_PATH: GITHUB_FILES[WORKBOOK_PATH]})
    )

    result = await r2_backup_files(files_input())

    assert [f.path for f in result.backed_up] == [WORKBOOK_PATH]
    assert result.failed == [f"{README_PATH}:not_found"]
    assert [p["Key"] for p in fake_r2.put_objects] == [f"{PREFIX}/files/{WORKBOOK_PATH}"]


async def test_github_http_error_is_recorded_per_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2)
    install_fake_github_files(
        monkeypatch, FakeGitHubFiles(GITHUB_FILES, statuses={README_PATH: 500})
    )

    result = await r2_backup_files(files_input())

    assert [f.path for f in result.backed_up] == [WORKBOOK_PATH]
    assert result.failed == [f"{README_PATH}:github_http_500"]


async def test_github_network_error_is_recorded_per_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2)
    install_fake_github_files(monkeypatch, FakeGitHubFiles(GITHUB_FILES, network_error=True))

    result = await r2_backup_files(files_input())

    assert result.backed_up == []
    assert result.failed == [
        f"{WORKBOOK_PATH}:github_api_unavailable",
        f"{README_PATH}:github_api_unavailable",
    ]
    assert fake_r2.put_objects == []


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "github_token_invalid_or_expired"), (403, "github_forbidden_check_token_scopes")],
)
async def test_github_auth_error_fails_non_retryable(
    monkeypatch: pytest.MonkeyPatch, status: int, code: str
) -> None:
    install_fake_r2(monkeypatch, FakeR2())
    install_fake_github_files(
        monkeypatch, FakeGitHubFiles(GITHUB_FILES, statuses={WORKBOOK_PATH: status})
    )

    with pytest.raises(WorkflowError, match=code) as exc_info:
        await r2_backup_files(files_input())

    assert exc_info.value.non_retryable is True


async def test_r2_client_error_is_recorded_per_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2(error=client_error("AccessDenied", 403))
    install_fake_r2(monkeypatch, fake_r2)
    install_fake_github_files(monkeypatch, FakeGitHubFiles(GITHUB_FILES))

    result = await r2_backup_files(files_input())

    assert result.backed_up == []
    assert result.failed == [
        f"{WORKBOOK_PATH}:r2_upload_failed:AccessDenied(403)",
        f"{README_PATH}:r2_upload_failed:AccessDenied(403)",
    ]


async def test_r2_server_error_is_recorded_per_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2(error=client_error("ServiceUnavailable", 503))
    install_fake_r2(monkeypatch, fake_r2)
    install_fake_github_files(monkeypatch, FakeGitHubFiles(GITHUB_FILES))

    result = await r2_backup_files(files_input())

    assert result.backed_up == []
    assert result.failed == [
        f"{WORKBOOK_PATH}:r2_upload_failed:ServiceUnavailable(503)",
        f"{README_PATH}:r2_upload_failed:ServiceUnavailable(503)",
    ]


async def test_envvars_backed_up_full_values(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_r2 = FakeR2()
    env = json.dumps(
        {
            "envvar": {
                "origin": "mistral workflows",
                "list": ["GITHUB_LOG_OWNER", "SYNC_TEST_PLAIN_VALUE"],
                "destbucket": "docs",
                "destfolder": "bk",
                "destsubfolder": "env",
            }
        }
    )
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    monkeypatch.setenv("GITHUB_LOG_OWNER", "guili244540")
    monkeypatch.setenv("SYNC_TEST_PLAIN_VALUE", "hello world")

    result = await r2_backup_envvars(envvars_input())

    assert result.failed == []
    assert [v.name for v in result.backed_up] == ["GITHUB_LOG_OWNER", "SYNC_TEST_PLAIN_VALUE"]
    owner, plain = result.backed_up
    assert owner.key == f"{PREFIX}/env/GITHUB_LOG_OWNER"
    assert owner.bucket == "docs"
    assert owner.note == ""
    puts = {p["Key"]: p for p in fake_r2.put_objects}
    assert puts[f"{PREFIX}/env/GITHUB_LOG_OWNER"]["Body"] == b"guili244540"
    assert puts[f"{PREFIX}/env/SYNC_TEST_PLAIN_VALUE"]["Body"] == b"hello world"
    for put in puts.values():
        assert put["ContentType"] == "text/plain"
        assert put["Bucket"] == "docs"


async def test_envvar_json_value_is_pretty_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_r2 = FakeR2()
    env = json.dumps(
        {
            "envvar": {
                "origin": "mistral workflows",
                "list": ["SYNC_TEST_JSON_VALUE", "SYNC_TEST_SCALAR_VALUE", "SYNC_TEST_RAW_VALUE"],
                "destbucket": "docs",
            }
        }
    )
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    monkeypatch.setenv("SYNC_TEST_JSON_VALUE", '{"a": 1, "b": [2, 3]}')
    monkeypatch.setenv("SYNC_TEST_SCALAR_VALUE", "123")
    monkeypatch.setenv("SYNC_TEST_RAW_VALUE", "not json {")

    result = await r2_backup_envvars(envvars_input())

    assert result.failed == []
    puts = {p["Key"]: p for p in fake_r2.put_objects}
    assert puts[f"{PREFIX}/env/SYNC_TEST_JSON_VALUE"]["Body"].decode() == (
        '{\n  "a": 1,\n  "b": [\n    2,\n    3\n  ]\n}'
    )
    assert puts[f"{PREFIX}/env/SYNC_TEST_SCALAR_VALUE"]["Body"] == b"123"
    assert puts[f"{PREFIX}/env/SYNC_TEST_RAW_VALUE"]["Body"] == b"not json {"


async def test_envvarnodisplay_backs_up_last_three_chars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2()
    env = json.dumps(
        {
            "envvarnodisplay": {
                "origin": "mistral workflows",
                "list": ["SYNC_TEST_SECRET_VALUE", "SYNC_TEST_SHORT_SECRET"],
                "destbucket": "docs",
            }
        }
    )
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    monkeypatch.setenv("SYNC_TEST_SECRET_VALUE", "super-secret-token")
    monkeypatch.setenv("SYNC_TEST_SHORT_SECRET", "ab")

    result = await r2_backup_envvars(envvars_input())

    assert result.failed == []
    puts = {p["Key"]: p for p in fake_r2.put_objects}
    assert puts[f"{PREFIX}/env/SYNC_TEST_SECRET_VALUE"]["Body"] == b"ken"
    assert puts[f"{PREFIX}/env/SYNC_TEST_SHORT_SECRET"]["Body"] == b"ab"
    assert "super-secret-token" not in str(result)


async def test_envvar_missing_and_empty_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_r2 = FakeR2()
    env = json.dumps(
        {
            "envvar": {
                "origin": "mistral workflows",
                "list": ["SYNC_TEST_MISSING_VALUE", "SYNC_TEST_EMPTY_VALUE"],
                "destbucket": "docs",
            }
        }
    )
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    monkeypatch.setenv("SYNC_TEST_EMPTY_VALUE", "")

    result = await r2_backup_envvars(envvars_input())

    assert result.failed == []
    notes = {v.name: v.note for v in result.backed_up}
    assert notes == {"SYNC_TEST_MISSING_VALUE": "Not found", "SYNC_TEST_EMPTY_VALUE": "empty"}
    puts = {p["Key"]: p for p in fake_r2.put_objects}
    assert puts[f"{PREFIX}/env/SYNC_TEST_MISSING_VALUE"]["Body"] == b"Not found"
    assert puts[f"{PREFIX}/env/SYNC_TEST_EMPTY_VALUE"]["Body"] == b"empty"


async def test_envvarnodisplay_markers_are_not_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2()
    env = json.dumps(
        {
            "envvarnodisplay": {
                "origin": "mistral workflows",
                "list": ["SYNC_TEST_MISSING_SECRET", "SYNC_TEST_EMPTY_SECRET"],
                "destbucket": "docs",
            }
        }
    )
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    monkeypatch.setenv("SYNC_TEST_EMPTY_SECRET", "")

    result = await r2_backup_envvars(envvars_input())

    assert result.failed == []
    puts = {p["Key"]: p for p in fake_r2.put_objects}
    assert puts[f"{PREFIX}/env/SYNC_TEST_MISSING_SECRET"]["Body"] == b"Not found"
    assert puts[f"{PREFIX}/env/SYNC_TEST_EMPTY_SECRET"]["Body"] == b"empty"


async def test_envvar_duplicates_are_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_r2 = FakeR2()
    env = json.dumps(
        {
            "envvar": {
                "origin": "mistral workflows",
                "list": ["SYNC_TEST_DUP_VALUE", "SYNC_TEST_DUP_VALUE"],
                "destbucket": "docs",
            }
        }
    )
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    monkeypatch.setenv("SYNC_TEST_DUP_VALUE", "once")

    result = await r2_backup_envvars(envvars_input())

    assert [v.name for v in result.backed_up] == ["SYNC_TEST_DUP_VALUE"]
    assert len(fake_r2.put_objects) == 1


async def test_envvar_sections_absent_return_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_r2(monkeypatch, FakeR2(), R2_ADDITIONAL=FILE_BACKUP_ENV)

    result = await r2_backup_envvars(envvars_input())

    assert result.backed_up == []
    assert result.failed == []


async def test_envvar_r2_failure_is_recorded_per_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2(error=client_error("AccessDenied", 403))
    env = json.dumps(
        {
            "envvar": {
                "origin": "mistral workflows",
                "list": ["SYNC_TEST_FAILURE_VALUE"],
                "destbucket": "docs",
            }
        }
    )
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    monkeypatch.setenv("SYNC_TEST_FAILURE_VALUE", "x")

    result = await r2_backup_envvars(envvars_input())

    assert result.backed_up == []
    assert result.failed == ["SYNC_TEST_FAILURE_VALUE:r2_upload_failed:AccessDenied(403)"]


async def test_envvar_origin_unsupported_is_non_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = json.dumps(
        {
            "envvar": {
                "origin": "gitrepo",
                "list": ["SYNC_TEST_ORIGIN_VALUE"],
                "destbucket": "docs",
            }
        }
    )
    install_fake_r2(monkeypatch, FakeR2(), R2_ADDITIONAL=env)

    with pytest.raises(WorkflowError, match="r2_backup_origin_unsupported:gitrepo") as exc_info:
        await r2_backup_envvars(envvars_input())

    assert exc_info.value.non_retryable is True


SKILLS = {
    "update-github-log": {"body": "# Skill: update-github-log\n\nLog tests.", "version": 38},
    "sync-testlog-to-r2": {
        "body": "# Skill: sync-testlog-to-r2\n\nBack up to R2.",
        "assets": {"scripts/run.sh": "#!/bin/sh\necho hi\n"},
    },
}


class FakeSkillsAPI:
    """Serves the Mistral skills API from memory: name -> definition."""

    def __init__(self, skills: dict[str, dict], fail: set[str] | None = None) -> None:
        self.skills = skills
        self.fail = fail or set()

    def client(self) -> SimpleNamespace:
        api = self

        class _Skills:
            async def list_async(self, *, page_size=None, page_token=None, **kwargs):
                entries = [
                    SimpleNamespace(
                        id=f"id-{name}",
                        name=name,
                        version=spec.get("version", 1),
                        latest_version=spec.get("version", 1),
                    )
                    for name, spec in api.skills.items()
                ]
                page = SimpleNamespace(data=entries, next_page_token=None)

                async def _next():
                    return None

                return SimpleNamespace(result=page, next=_next)

            async def get_async(self, *, skill_id, version=None, **kwargs):
                name = skill_id.removeprefix("id-")
                if name in api.fail:
                    raise RuntimeError("skills api unavailable")
                spec = api.skills[name]
                definition = None
                if not spec.get("no_definition"):
                    definition = SimpleNamespace(
                        description=spec.get("description", f"Skill {name}"),
                        body=spec.get("body", f"# Skill: {name}\n"),
                        assets={
                            path: SimpleNamespace(text_content=text)
                            for path, text in spec.get("assets", {}).items()
                        },
                    )
                return SimpleNamespace(
                    id=skill_id,
                    name=name,
                    version=spec.get("version", 1),
                    notes=None,
                    aliases=["main"],
                    sharing_scope="workspace",
                    definition=definition,
                )

        return SimpleNamespace(beta=SimpleNamespace(skills=_Skills()))


def install_fake_skills(monkeypatch: pytest.MonkeyPatch, fake: FakeSkillsAPI) -> None:
    monkeypatch.setattr(sync_qa_records_to_r2, "_skills_client", lambda: fake.client())
    monkeypatch.setenv("FILES_API_KEY", "files-key")


async def test_no_skill_section_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_r2(monkeypatch, FakeR2(), R2_ADDITIONAL=FILE_BACKUP_ENV)

    result = await r2_backup_skills(skills_input())

    assert result.backed_up == []
    assert result.failed == []


async def test_backs_up_configured_skills(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=SKILL_BACKUP_ENV)
    install_fake_skills(monkeypatch, FakeSkillsAPI(SKILLS))

    result = await r2_backup_skills(skills_input())

    assert result.backed_up == ["update-github-log", "sync-testlog-to-r2"]
    assert result.failed == []
    puts = {p["Key"]: p for p in fake_r2.put_objects}
    assert set(puts) == {
        f"{PREFIX}/skill/update-github-log.md",
        f"{PREFIX}/skill/sync-testlog-to-r2.md",
        f"{PREFIX}/skill/sync-testlog-to-r2/assets/scripts/run.sh",
    }
    for put in puts.values():
        assert put["Bucket"] == "docs"
    md = puts[f"{PREFIX}/skill/update-github-log.md"]
    assert md["ContentType"] == "text/markdown"
    body = md["Body"].decode("utf-8")
    assert body.startswith("---\nname: update-github-log\n")
    assert "version: 38" in body
    assert "# Skill: update-github-log" in body
    asset = puts[f"{PREFIX}/skill/sync-testlog-to-r2/assets/scripts/run.sh"]
    assert asset["Body"].decode("utf-8") == "#!/bin/sh\necho hi\n"
    assert "files-key" not in str(result)


async def test_skill_duplicates_are_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_r2 = FakeR2()
    env = json.dumps(
        {"skill": {**SKILL_SECTION, "list": ["update-github-log", "update-github-log"]}}
    )
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    install_fake_skills(monkeypatch, FakeSkillsAPI(SKILLS))

    result = await r2_backup_skills(skills_input())

    assert result.backed_up == ["update-github-log"]
    assert result.failed == []
    assert len(fake_r2.put_objects) == 1


async def test_skill_destbucket_and_root_override(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_r2 = FakeR2()
    env = json.dumps(
        {"skill": {**SKILL_SECTION, "destbucket": "other", "destfolder": "backups"}}
    )
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    install_fake_skills(monkeypatch, FakeSkillsAPI(SKILLS))

    result = await r2_backup_skills(skills_input())

    assert result.failed == []
    puts = {p["Key"]: p for p in fake_r2.put_objects}
    assert f"backups/{NOW_TS}/skill/update-github-log.md" in puts
    for put in puts.values():
        assert put["Bucket"] == "other"


async def test_skill_defaults_root_bk_and_subfolder_skills(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2()
    env = json.dumps(
        {
            "skill": {
                "origin": "aiskill",
                "list": ["update-github-log"],
                "destbucket": "docs",
            }
        }
    )
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    install_fake_skills(monkeypatch, FakeSkillsAPI(SKILLS))

    result = await r2_backup_skills(skills_input())

    assert result.backed_up == ["update-github-log"]
    assert fake_r2.put_objects[0]["Key"] == f"{PREFIX}/skills/update-github-log.md"


async def test_missing_skill_destbucket_is_non_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = json.dumps({"skill": {"origin": "aiskill", "list": ["update-github-log"]}})
    install_fake_r2(monkeypatch, FakeR2(), R2_ADDITIONAL=env)

    with pytest.raises(
        WorkflowError, match="r2_backup_destbucket_not_configured:skill"
    ) as exc_info:
        await r2_backup_skills(skills_input())

    assert exc_info.value.non_retryable is True


async def test_unsupported_origin_is_non_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    env = json.dumps({"skill": {**SKILL_SECTION, "origin": "github"}})
    install_fake_r2(monkeypatch, FakeR2(), R2_ADDITIONAL=env)

    with pytest.raises(WorkflowError, match="r2_backup_origin_unsupported:github") as exc_info:
        await r2_backup_skills(skills_input())

    assert exc_info.value.non_retryable is True


async def test_invalid_skill_list_is_non_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    env = json.dumps({"skill": {**SKILL_SECTION, "list": "update-github-log"}})
    install_fake_r2(monkeypatch, FakeR2(), R2_ADDITIONAL=env)

    with pytest.raises(WorkflowError, match="r2_backup_skill_list_invalid") as exc_info:
        await r2_backup_skills(skills_input())

    assert exc_info.value.non_retryable is True


async def test_unknown_skill_is_recorded_as_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_r2 = FakeR2()
    env = json.dumps(
        {"skill": {**SKILL_SECTION, "list": ["update-github-log", "no-such-skill"]}}
    )
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    install_fake_skills(monkeypatch, FakeSkillsAPI(SKILLS))

    result = await r2_backup_skills(skills_input())

    assert result.backed_up == ["update-github-log"]
    assert result.failed == ["no-such-skill:not_found"]
    assert [p["Key"] for p in fake_r2.put_objects] == [f"{PREFIX}/skill/update-github-log.md"]


async def test_skill_fetch_failure_is_recorded_not_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_r2(monkeypatch, FakeR2(), R2_ADDITIONAL=SKILL_BACKUP_ENV)
    install_fake_skills(monkeypatch, FakeSkillsAPI(SKILLS, fail={"sync-testlog-to-r2"}))

    result = await r2_backup_skills(skills_input())

    assert result.backed_up == ["update-github-log"]
    assert result.failed == ["sync-testlog-to-r2:RuntimeError"]


async def test_skill_without_definition_is_recorded_not_crashing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2()
    env = json.dumps(
        {
            "skill": {
                "origin": "aiskill",
                "list": ["update-github-log"],
                "destbucket": "docs",
            }
        }
    )
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    install_fake_skills(
        monkeypatch,
        FakeSkillsAPI({"update-github-log": {"no_definition": True, "version": 38}}),
    )

    result = await r2_backup_skills(skills_input())

    assert result.backed_up == []
    assert result.failed == ["update-github-log:no_definition"]
    assert fake_r2.put_objects == []


def seed_backup_folders(
    fake: FakeR2, folders: list[str], bucket: str = "docs", root: str = ROOT
) -> None:
    """Seed two objects per ``<root>/<ts>/`` folder into the fake bucket."""
    for ts in folders:
        fake.objects[(bucket, f"{root}/{ts}/{WORKBOOK_PATH}")] = b"old-xlsx"
        fake.objects[(bucket, f"{root}/{ts}/skill/some-skill.md")] = b"old-md"


async def test_prune_deletes_over_one_year_and_keeps_monthly_snapshots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeR2()
    install_fake_r2(monkeypatch, fake)
    folders = [
        "20251201120000",  # > 1 year old -> deleted
        "20251212221500",  # exactly 1 year old -> monthly rule (only one in 202512) -> kept
        "20261101120000",  # > 1 week, older snapshot of 202611 -> deleted
        "20261120120000",  # > 1 week, newest of 202611 -> kept
        "20261201120000",  # > 1 week, not newest of 202612 -> deleted
        "20261208221500",  # exactly 1 week old -> kept
        "20261209000000",  # < 1 week -> kept
        NOW_TS,  # the current run -> kept
    ]
    fake.objects[("docs", "bk/not-a-timestamp/file.txt")] = b"keep-me"
    seed_backup_folders(fake, folders)

    result = await r2_prune_backups(PruneBackupsInput(now_ts=NOW_TS))

    assert sorted(result.deleted_folders) == [
        "bk/20251201120000",
        "bk/20261101120000",
        "bk/20261201120000",
    ]
    assert result.deleted_objects == 3 * 2
    assert result.errors == []
    remaining = sorted(key for (_, key) in fake.objects)
    assert remaining == [
        "bk/20251212221500/Response Repository Matrix.xlsx",
        "bk/20251212221500/skill/some-skill.md",
        "bk/20261120120000/Response Repository Matrix.xlsx",
        "bk/20261120120000/skill/some-skill.md",
        "bk/20261208221500/Response Repository Matrix.xlsx",
        "bk/20261208221500/skill/some-skill.md",
        "bk/20261209000000/Response Repository Matrix.xlsx",
        "bk/20261209000000/skill/some-skill.md",
        f"bk/{NOW_TS}/Response Repository Matrix.xlsx",
        f"bk/{NOW_TS}/skill/some-skill.md",
        "bk/not-a-timestamp/file.txt",
    ]


async def test_prune_keeps_newest_folder_of_each_previous_month_within_one_year(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeR2()
    install_fake_r2(monkeypatch, fake)
    seed_backup_folders(fake, ["20261005120000", "20261015120000", "20261025120000"])

    result = await r2_prune_backups(PruneBackupsInput(now_ts=NOW_TS))

    assert result.deleted_folders == ["bk/20261005120000", "bk/20261015120000"]
    assert fake.objects == {
        ("docs", f"bk/20261025120000/{WORKBOOK_PATH}"): b"old-xlsx",
        ("docs", "bk/20261025120000/skill/some-skill.md"): b"old-md",
    }


async def test_prune_covers_distinct_roots_and_buckets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeR2()
    env = json.dumps(
        {
            "file": {"origin": "gitrepo", "list": [], "destbucket": "docs", "destfolder": "bk"},
            "skill": {
                "origin": "aiskill",
                "list": [],
                "destbucket": "other",
                "destfolder": "backups",
            },
        }
    )
    install_fake_r2(monkeypatch, fake, R2_ADDITIONAL=env)
    fake.objects[("docs", "bk/20200101000000/a.txt")] = b"a"
    fake.objects[("other", "backups/20200101000000/b.txt")] = b"b"

    result = await r2_prune_backups(PruneBackupsInput(now_ts=NOW_TS))

    assert sorted(result.deleted_folders) == ["backups/20200101000000", "bk/20200101000000"]
    assert result.deleted_objects == 2
    assert result.errors == []
    assert fake.objects == {}


async def test_prune_paginates_without_passing_none_continuation_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeR2()
    install_fake_r2(monkeypatch, fake)
    seed_backup_folders(fake, ["20200101000000", "20261209000000", NOW_TS])

    result = await r2_prune_backups(PruneBackupsInput(now_ts=NOW_TS))

    assert result.errors == []
    assert result.deleted_folders == ["bk/20200101000000"]
    assert result.deleted_objects == 2
    assert len(fake.list_tokens) > 1
    assert fake.list_tokens[0] is None
    assert all(token is not None for token in fake.list_tokens[1:])


async def test_prune_list_failure_is_reported_not_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeR2()
    install_fake_r2(monkeypatch, fake)
    fake.list_error = client_error("AccessDenied", 403)
    seed_backup_folders(fake, ["20200101000000"])

    result = await r2_prune_backups(PruneBackupsInput(now_ts=NOW_TS))

    assert result.deleted_folders == []
    assert result.deleted_objects == 0
    assert len(result.errors) == 1
    assert result.errors[0].startswith("list:bk:AccessDenied(403)")
    assert fake.deleted == []


async def test_prune_delete_failure_is_reported_not_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeR2()
    install_fake_r2(monkeypatch, fake)
    fake.delete_error = client_error("ServiceUnavailable", 503)
    seed_backup_folders(fake, ["20200101000000"])

    result = await r2_prune_backups(PruneBackupsInput(now_ts=NOW_TS))

    assert result.deleted_folders == []
    assert result.deleted_objects == 0
    assert len(result.errors) == 1
    assert result.errors[0].startswith("delete:bk/20200101000000:ServiceUnavailable(503)")
    assert len(fake.deleted) == 0


async def test_prune_missing_config_is_non_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_r2(monkeypatch, FakeR2())
    monkeypatch.delenv("R2_ACCESS_KEY_ID")

    with pytest.raises(WorkflowError, match="r2_not_configured") as exc_info:
        await r2_prune_backups(PruneBackupsInput(now_ts=NOW_TS))

    assert exc_info.value.non_retryable is True


async def start_and_run(temporal_env, input: dict) -> dict:
    async with create_test_worker(
        temporal_env,
        workflows=[SyncQaRecordsToR2],
        activities=[
            r2_backup_timestamp,
            r2_prune_backups,
            r2_backup_files,
            r2_backup_envvars,
            r2_backup_skills,
        ],
    ):
        handle = await temporal_env.client.start_workflow(
            "sync-testlog-to-r2",
            input,
            id="test-sync-testlog-to-r2",
            task_queue="test-task-queue",
            execution_timeout=WORKFLOW_EXECUTION_TIMEOUT,
        )
        return await asyncio.wait_for(handle.result(), timeout=CLIENT_TIMEOUT)


async def test_sync_backs_up_configured_files_and_skills(
    temporal_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=BACKUP_ENV)
    install_fake_github_files(monkeypatch, FakeGitHubFiles(GITHUB_FILES))
    install_fake_skills(monkeypatch, FakeSkillsAPI(SKILLS))

    result = await start_and_run(temporal_env, {})

    assert result["backup_ts"] == NOW_TS
    assert [f["path"] for f in result["files_backed_up"]] == [WORKBOOK_PATH, README_PATH]
    assert result["files_backed_up"][0]["key"] == f"{PREFIX}/files/{WORKBOOK_PATH}"
    assert result["files_backed_up"][0]["bucket"] == "docs"
    assert result["files_backed_up"][0]["blob_sha"] == "blob-workbook"
    assert result["files_failed"] == []
    assert result["skills_backed_up"] == ["update-github-log", "sync-testlog-to-r2"]
    assert result["skills_failed"] == []
    assert result["pruned_folders"] == 0
    assert result["pruned_objects"] == 0
    assert result["prune_errors"] == []
    keys = {p["Key"] for p in fake_r2.put_objects}
    assert f"{PREFIX}/files/{WORKBOOK_PATH}" in keys
    assert f"{PREFIX}/files/{README_PATH}" in keys
    assert f"{PREFIX}/skill/update-github-log.md" in keys
    assert all(key.startswith(f"{PREFIX}/") for key in keys)
    assert "r2-secret-key" not in str(result)
    assert "test-token" not in str(result)


async def test_sync_reports_file_failures(temporal_env, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2)
    install_fake_github_files(
        monkeypatch, FakeGitHubFiles({WORKBOOK_PATH: GITHUB_FILES[WORKBOOK_PATH]})
    )

    result = await start_and_run(temporal_env, {})

    assert [f["path"] for f in result["files_backed_up"]] == [WORKBOOK_PATH]
    assert result["files_failed"] == [f"{README_PATH}:not_found"]
    assert result["skills_backed_up"] == []


async def test_sync_r2_failure_is_recorded_not_raised(
    temporal_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_r2 = FakeR2(error=client_error("AccessDenied", 403))
    install_fake_r2(monkeypatch, fake_r2)
    install_fake_github_files(monkeypatch, FakeGitHubFiles(GITHUB_FILES))

    result = await start_and_run(temporal_env, {})

    assert result["files_backed_up"] == []
    assert result["files_failed"] == [
        f"{WORKBOOK_PATH}:r2_upload_failed:AccessDenied(403)",
        f"{README_PATH}:r2_upload_failed:AccessDenied(403)",
    ]


async def test_sync_backs_up_envvars_and_ignores_unknown_sections(
    temporal_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_r2 = FakeR2()
    env = json.dumps(
        {
            "envvar": {
                "origin": "mistral workflows",
                "list": ["SYNC_TEST_WORKFLOW_VALUE", "SYNC_TEST_MISSING_VALUE"],
                "destbucket": "docs",
                "destfolder": "bk",
                "destsubfolder": "env",
            },
            "envvarnodisplay": {
                "origin": "mistral workflows",
                "list": ["SYNC_TEST_WORKFLOW_SECRET"],
                "destbucket": "docs",
                "destfolder": "bk",
                "destsubfolder": "env",
            },
            "file": FILE_SECTION,
            "skill": SKILL_SECTION,
            "cfudatabase": {"origin": "storage_bucket", "destbucket": "cfu"},
        }
    )
    install_fake_r2(monkeypatch, fake_r2, R2_ADDITIONAL=env)
    install_fake_github_files(monkeypatch, FakeGitHubFiles(GITHUB_FILES))
    install_fake_skills(monkeypatch, FakeSkillsAPI(SKILLS))
    monkeypatch.setenv("SYNC_TEST_WORKFLOW_VALUE", "workflow-value")
    monkeypatch.setenv("SYNC_TEST_WORKFLOW_SECRET", "workflow-secret-token")

    result = await start_and_run(temporal_env, {})

    assert [v["name"] for v in result["envvars_backed_up"]] == [
        "SYNC_TEST_WORKFLOW_VALUE",
        "SYNC_TEST_MISSING_VALUE",
        "SYNC_TEST_WORKFLOW_SECRET",
    ]
    notes = {v["name"]: v["note"] for v in result["envvars_backed_up"]}
    assert notes["SYNC_TEST_MISSING_VALUE"] == "Not found"
    assert result["envvars_failed"] == []
    puts = {p["Key"]: p for p in fake_r2.put_objects}
    assert puts[f"{PREFIX}/env/SYNC_TEST_WORKFLOW_VALUE"]["Body"] == b"workflow-value"
    assert puts[f"{PREFIX}/env/SYNC_TEST_WORKFLOW_SECRET"]["Body"] == b"ken"
    assert all(p["Bucket"] == "docs" for p in fake_r2.put_objects)
    assert "workflow-secret-token" not in str(result)
    assert [f["path"] for f in result["files_backed_up"]] == [WORKBOOK_PATH, README_PATH]
    assert result["skills_backed_up"] == ["update-github-log", "sync-testlog-to-r2"]


async def test_sync_prunes_old_backups_before_uploading(
    temporal_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2)
    install_fake_github_files(monkeypatch, FakeGitHubFiles(GITHUB_FILES))
    fake_r2.objects[("docs", f"bk/20200101000000/{WORKBOOK_PATH}")] = b"ancient"
    fake_r2.objects[("docs", f"bk/{NOW_TS}/keep.txt")] = b"current-run"

    result = await start_and_run(temporal_env, {})

    assert result["pruned_folders"] == 1
    assert result["pruned_objects"] == 1
    assert result["prune_errors"] == []
    assert fake_r2.deleted == [f"bk/20200101000000/{WORKBOOK_PATH}"]
    assert ("docs", f"bk/{NOW_TS}/keep.txt") in fake_r2.objects
    assert [f["path"] for f in result["files_backed_up"]] == [WORKBOOK_PATH, README_PATH]

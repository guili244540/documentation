"""Tests for the ``sync-testlog-to-r2`` workflow and its ``r2-upload-testlog`` activity.

The GitHub REST API is replaced through the ``_github_async_client`` seam (reused from
``test_update_github_log``) and the S3 client through the ``_r2_client`` seam, so no test
reaches the network. Activity tests call ``r2_upload_testlog`` directly; workflow tests run
the full workflow in Temporal's time-skipping test environment.
"""

import asyncio
import base64
import json
import re
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from mistralai.workflows import WorkflowError
from mistralai.workflows.testing import create_test_worker

from test_update_github_log import (
    CLIENT_TIMEOUT,
    WORKFLOW_EXECUTION_TIMEOUT,
    FakeFilesAPI,
    FakeGitHub,
    error_text,
    install_fake_files,
    install_fake_github,
    make_workbook_b64,
)
from worker.workflows import sync_testlog_to_r2
from worker.workflows.sync_testlog_to_r2 import (
    R2UploadInput,
    SyncTestLogToR2,
    r2_backup_prefix,
    r2_backup_skills,
    r2_prune_backups,
    r2_upload_testlog,
)
from worker.workflows.update_github_log import XLSX_MEDIA_TYPE, read_testlog

CONTENT = b"fake-xlsx-bytes"
FILE_NAME = "Response Repository Matrix.xlsx"
PREFIX = "bk/20261212221500"
NOW_TS = "20261212221500"

R2_ENV = {
    "R2_ACCESS_KEY_ID": "r2-access-key",
    "R2_SECRET_ACCESS_KEY": "r2-secret-key",
    "R2_ENDPOINT_URL": "https://accountid.r2.cloudflarestorage.com",
    "R2_BUCKET_NAME": "docs",
}


class FakeR2:
    """Serves the S3 ``put_object``/``list_objects_v2``/``delete_objects`` calls from memory."""

    def __init__(self, error: Exception | None = None) -> None:
        self.put_objects: list[dict] = []
        self.error = error
        self.objects: dict[str, bytes] = {}
        self.deleted: list[str] = []
        self.list_error: Exception | None = None
        self.delete_error: Exception | None = None

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str) -> dict:
        if self.error is not None:
            raise self.error
        self.put_objects.append(
            {"Bucket": Bucket, "Key": Key, "Body": Body, "ContentType": ContentType}
        )
        self.objects[Key] = Body
        return {"ETag": '"fake-etag"'}

    def list_objects_v2(self, *, Bucket: str, Prefix: str = "", ContinuationToken=None, **kwargs) -> dict:
        if self.list_error is not None:
            raise self.list_error
        keys = sorted(key for key in self.objects if key.startswith(Prefix))
        start = int(ContinuationToken) if ContinuationToken else 0
        page = keys[start : start + 2]
        truncated = start + 2 < len(keys)
        return {
            "IsTruncated": truncated,
            "Contents": [{"Key": key} for key in page],
            "NextContinuationToken": str(start + 2) if truncated else None,
        }

    def delete_objects(self, *, Bucket: str, Delete: dict) -> dict:
        if self.delete_error is not None:
            raise self.delete_error
        keys = [obj["Key"] for obj in Delete["Objects"]]
        self.deleted.extend(keys)
        for key in keys:
            self.objects.pop(key, None)
        return {"Deleted": [{"Key": key} for key in keys]}

    def delete_object(self, *, Bucket: str, Key: str) -> dict:
        if self.delete_error is not None:
            raise self.delete_error
        self.deleted.append(Key)
        self.objects.pop(Key, None)
        return {}


def client_error(code: str, status: int) -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": "fake"}, "ResponseMetadata": {"HTTPStatusCode": status}},
        "PutObject",
    )


def install_fake_r2(monkeypatch: pytest.MonkeyPatch, fake: FakeR2, **env_overrides: str) -> None:
    env = {**R2_ENV, **env_overrides}
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sync_testlog_to_r2, "_r2_client", lambda cfg: fake)
    monkeypatch.setattr(sync_testlog_to_r2, "_backup_prefix_now", lambda: PREFIX)


def make_input() -> R2UploadInput:
    return R2UploadInput(
        base64_content=base64.b64encode(CONTENT).decode("ascii"),
        file_name=FILE_NAME,
        backup_prefix=PREFIX,
    )


async def test_upload_puts_workbook_under_timestamp_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeR2()
    install_fake_r2(monkeypatch, fake)

    result = await r2_upload_testlog(make_input())

    assert result.synced is True
    assert result.bucket == "docs"
    assert result.key == f"{PREFIX}/{FILE_NAME}"
    assert "r2-access-key" not in str(result)
    assert "r2-secret-key" not in str(result)
    assert len(fake.put_objects) == 1
    put = fake.put_objects[0]
    assert put["Bucket"] == "docs"
    assert put["Key"] == f"{PREFIX}/{FILE_NAME}"
    assert put["Body"] == CONTENT
    assert put["ContentType"] == XLSX_MEDIA_TYPE


async def test_backup_prefix_matches_bk_timestamp_format() -> None:
    result = await r2_backup_prefix(sync_testlog_to_r2.BackupPrefixInput())

    assert re.fullmatch(r"bk/\d{14}", result.prefix)


async def test_custom_object_key_is_used_verbatim_without_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeR2()
    install_fake_r2(monkeypatch, fake, R2_OBJECT_KEY="matrix/latest.xlsx")

    result = await r2_upload_testlog(make_input())

    assert result.key == "matrix/latest.xlsx"
    assert fake.put_objects[0]["Key"] == "matrix/latest.xlsx"


async def test_missing_config_fails_non_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeR2()
    install_fake_r2(monkeypatch, fake)
    monkeypatch.delenv("R2_SECRET_ACCESS_KEY")

    with pytest.raises(WorkflowError, match="r2_not_configured") as exc_info:
        await r2_upload_testlog(make_input())

    assert exc_info.value.non_retryable is True
    assert fake.put_objects == []


async def test_non_https_endpoint_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_r2(monkeypatch, FakeR2(), R2_ENDPOINT_URL="http://insecure.example")

    with pytest.raises(WorkflowError, match="r2_endpoint_url_not_https") as exc_info:
        await r2_upload_testlog(make_input())

    assert exc_info.value.non_retryable is True


async def test_client_error_4xx_is_non_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeR2(error=client_error("AccessDenied", 403))
    install_fake_r2(monkeypatch, fake)

    with pytest.raises(WorkflowError, match="r2_upload_failed:AccessDenied\\(403\\)") as exc_info:
        await r2_upload_testlog(make_input())

    assert exc_info.value.non_retryable is True


async def test_server_error_is_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeR2(error=client_error("ServiceUnavailable", 503))
    install_fake_r2(monkeypatch, fake)

    with pytest.raises(WorkflowError, match="r2_upload_failed") as exc_info:
        await r2_upload_testlog(make_input())

    assert exc_info.value.non_retryable is False


async def test_network_error_is_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeR2(error=OSError("connection reset"))
    install_fake_r2(monkeypatch, fake)

    with pytest.raises(WorkflowError, match="r2_upload_failed:OSError") as exc_info:
        await r2_upload_testlog(make_input())

    assert exc_info.value.non_retryable is False


async def start_and_run(temporal_env, input: dict) -> dict:
    async with create_test_worker(
        temporal_env,
        workflows=[SyncTestLogToR2],
        activities=[
            read_testlog,
            r2_backup_prefix,
            r2_prune_backups,
            r2_upload_testlog,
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


async def test_sync_copies_served_workbook_to_r2(
    temporal_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    served_b64 = make_workbook_b64([[1, None, "old", None, None, 5]])
    fake_github = FakeGitHub(served_b64)
    install_fake_github(monkeypatch, fake_github)
    install_fake_files(monkeypatch, FakeFilesAPI())
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2)
    monkeypatch.delenv("R2_ADDITIONAL", raising=False)

    result = await start_and_run(temporal_env, {})

    assert result["file_name"] == FILE_NAME
    assert result["blob_sha"] == "blob-1"
    assert result["size_bytes"] == len(base64.b64decode(served_b64))
    assert result["r2_bucket"] == "docs"
    assert result["r2_key"] == f"{PREFIX}/{FILE_NAME}"
    assert result["r2_backup_prefix"] == PREFIX
    assert result["skills_backed_up"] == []
    assert result["skills_failed"] == []
    assert result["pruned_folders"] == 0
    assert result["pruned_objects"] == 0
    assert result["prune_errors"] == []
    assert "r2-secret-key" not in str(result)
    assert len(fake_r2.put_objects) == 1
    assert fake_r2.put_objects[0]["Body"] == base64.b64decode(served_b64)
    assert fake_github.put_payloads == []  # read-only on GitHub


async def test_sync_fails_when_r2_upload_fails(
    temporal_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_github = FakeGitHub(make_workbook_b64([[1, None, "old", None, None, 5]]))
    install_fake_github(monkeypatch, fake_github)
    install_fake_files(monkeypatch, FakeFilesAPI())
    install_fake_r2(monkeypatch, FakeR2(error=client_error("AccessDenied", 403)))
    monkeypatch.delenv("R2_ADDITIONAL", raising=False)

    with pytest.raises(Exception) as exc_info:
        await start_and_run(temporal_env, {})

    assert "r2_upload_failed:AccessDenied(403)" in error_text(exc_info.value)
    assert fake_github.put_payloads == []


BACKUP_ENV = json.dumps(
    {
        "skill": {
            "origin": "aiskill",
            "list": ["update-github-log", "sync-testlog-to-r2"],
            "destbucket": "docs",
            "destfolder": "bk",
            "destsubfolder": "skill",
        }
    }
)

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
                # Mimic the SDK's pagination wrapper: SkillsListResponse(result=<page>, next=<callable>)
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
    monkeypatch.setattr(sync_testlog_to_r2, "_skills_client", lambda: fake.client())
    monkeypatch.setenv("FILES_API_KEY", "files-key")


async def test_no_backup_config_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_r2(monkeypatch, FakeR2())
    monkeypatch.delenv("R2_ADDITIONAL", raising=False)

    result = await r2_backup_skills(sync_testlog_to_r2.BackupSkillsInput(backup_prefix=PREFIX))

    assert result.backed_up == []
    assert result.failed == []


async def test_backs_up_configured_skills(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2)
    install_fake_skills(monkeypatch, FakeSkillsAPI(SKILLS))
    monkeypatch.setenv("R2_ADDITIONAL", BACKUP_ENV)

    result = await r2_backup_skills(sync_testlog_to_r2.BackupSkillsInput(backup_prefix=PREFIX))

    assert result.backed_up == ["update-github-log", "sync-testlog-to-r2"]
    assert result.failed == []
    puts = {p["Key"]: p for p in fake_r2.put_objects}
    assert set(puts) == {
        f"{PREFIX}/skill/update-github-log.md",
        f"{PREFIX}/skill/sync-testlog-to-r2.md",
        f"{PREFIX}/skill/sync-testlog-to-r2/assets/scripts/run.sh",
    }
    for put in puts.values():
        assert put["Bucket"] == "docs"  # destbucket from R2_ADDITIONAL
    md = puts[f"{PREFIX}/skill/update-github-log.md"]
    assert md["ContentType"] == "text/markdown"
    body = md["Body"].decode("utf-8")
    assert body.startswith("---\nname: update-github-log\n")
    assert "version: 38" in body
    assert "# Skill: update-github-log" in body
    asset = puts[f"{PREFIX}/skill/sync-testlog-to-r2/assets/scripts/run.sh"]
    assert asset["Body"].decode("utf-8") == "#!/bin/sh\necho hi\n"
    assert "files-key" not in str(result)


async def test_destbucket_falls_back_to_r2_bucket(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2)
    install_fake_skills(monkeypatch, FakeSkillsAPI(SKILLS))
    monkeypatch.setenv(
        "R2_ADDITIONAL",
        json.dumps({"skill": {"origin": "aiskill", "list": ["update-github-log"]}}),
    )

    result = await r2_backup_skills(sync_testlog_to_r2.BackupSkillsInput(backup_prefix=PREFIX))

    assert result.backed_up == ["update-github-log"]
    assert fake_r2.put_objects[0]["Bucket"] == "docs"  # R2_BUCKET_NAME fallback
    assert fake_r2.put_objects[0]["Key"] == f"{PREFIX}/skills/update-github-log.md"  # default folder


async def test_legacy_destfolder_used_when_no_destsubfolder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2)
    install_fake_skills(monkeypatch, FakeSkillsAPI(SKILLS))
    monkeypatch.setenv(
        "R2_ADDITIONAL",
        json.dumps(
            {
                "skill": {
                    "origin": "aiskill",
                    "list": ["update-github-log"],
                    "destbucket": "docs",
                    "destfolder": "skill",
                }
            }
        ),
    )

    result = await r2_backup_skills(sync_testlog_to_r2.BackupSkillsInput(backup_prefix=PREFIX))

    assert result.backed_up == ["update-github-log"]
    assert result.failed == []
    assert [p["Key"] for p in fake_r2.put_objects] == [f"{PREFIX}/skill/update-github-log.md"]


async def test_invalid_backup_json_is_non_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_r2(monkeypatch, FakeR2())
    monkeypatch.setenv("R2_ADDITIONAL", "{skill:{origin:aiskill}}")

    with pytest.raises(WorkflowError, match="r2_additional_not_json") as exc_info:
        await r2_backup_skills(sync_testlog_to_r2.BackupSkillsInput(backup_prefix=PREFIX))

    assert exc_info.value.non_retryable is True


async def test_unsupported_origin_is_non_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_r2(monkeypatch, FakeR2())
    monkeypatch.setenv(
        "R2_ADDITIONAL",
        json.dumps({"skill": {"origin": "github", "list": ["update-github-log"]}}),
    )

    with pytest.raises(WorkflowError, match="r2_backup_origin_unsupported:github") as exc_info:
        await r2_backup_skills(sync_testlog_to_r2.BackupSkillsInput(backup_prefix=PREFIX))

    assert exc_info.value.non_retryable is True


async def test_invalid_skill_list_is_non_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_r2(monkeypatch, FakeR2())
    monkeypatch.setenv(
        "R2_ADDITIONAL",
        json.dumps({"skill": {"origin": "aiskill", "list": "update-github-log"}}),
    )

    with pytest.raises(WorkflowError, match="r2_backup_skill_list_invalid") as exc_info:
        await r2_backup_skills(sync_testlog_to_r2.BackupSkillsInput(backup_prefix=PREFIX))

    assert exc_info.value.non_retryable is True


async def test_unknown_skill_is_recorded_as_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2)
    install_fake_skills(monkeypatch, FakeSkillsAPI(SKILLS))
    monkeypatch.setenv(
        "R2_ADDITIONAL",
        json.dumps(
            {
                "skill": {
                    "origin": "aiskill",
                    "list": ["update-github-log", "no-such-skill"],
                    "destbucket": "docs",
                    "destfolder": "bk",
                    "destsubfolder": "skill",
                }
            }
        ),
    )

    result = await r2_backup_skills(sync_testlog_to_r2.BackupSkillsInput(backup_prefix=PREFIX))

    assert result.backed_up == ["update-github-log"]
    assert result.failed == ["no-such-skill:not_found"]
    assert [p["Key"] for p in fake_r2.put_objects] == [f"{PREFIX}/skill/update-github-log.md"]


async def test_skill_fetch_failure_is_recorded_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_r2(monkeypatch, FakeR2())
    install_fake_skills(monkeypatch, FakeSkillsAPI(SKILLS, fail={"sync-testlog-to-r2"}))
    monkeypatch.setenv("R2_ADDITIONAL", BACKUP_ENV)

    result = await r2_backup_skills(sync_testlog_to_r2.BackupSkillsInput(backup_prefix=PREFIX))

    assert result.backed_up == ["update-github-log"]
    assert result.failed == ["sync-testlog-to-r2:RuntimeError"]


async def test_skill_without_definition_is_recorded_not_crashing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2)
    install_fake_skills(
        monkeypatch,
        FakeSkillsAPI({"update-github-log": {"no_definition": True, "version": 38}}),
    )
    monkeypatch.setenv(
        "R2_ADDITIONAL",
        json.dumps({"skill": {"origin": "aiskill", "list": ["update-github-log"]}}),
    )

    result = await r2_backup_skills(sync_testlog_to_r2.BackupSkillsInput(backup_prefix=PREFIX))

    assert result.backed_up == []
    assert result.failed == ["update-github-log:no_definition"]  # no AttributeError
    assert fake_r2.put_objects == []


async def test_sync_result_includes_skills_backup(
    temporal_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    served_b64 = make_workbook_b64([[1, None, "old", None, None, 5]])
    fake_github = FakeGitHub(served_b64)
    install_fake_github(monkeypatch, fake_github)
    install_fake_files(monkeypatch, FakeFilesAPI())
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2)
    install_fake_skills(monkeypatch, FakeSkillsAPI(SKILLS))
    monkeypatch.setenv("R2_ADDITIONAL", BACKUP_ENV)

    result = await start_and_run(temporal_env, {})

    assert result["r2_key"] == f"{PREFIX}/{FILE_NAME}"
    assert result["r2_backup_prefix"] == PREFIX
    assert result["skills_backed_up"] == ["update-github-log", "sync-testlog-to-r2"]
    assert result["skills_failed"] == []
    keys = {p["Key"] for p in fake_r2.put_objects}
    assert f"{PREFIX}/{FILE_NAME}" in keys
    assert f"{PREFIX}/skill/update-github-log.md" in keys
    assert all(key.startswith(f"{PREFIX}/") for key in keys)  # one prefix per run


def seed_backup_folders(fake: FakeR2, folders: list[str]) -> None:
    """Seed two objects per ``bk/<ts>/`` folder into the fake bucket."""
    for ts in folders:
        fake.objects[f"bk/{ts}/Response Repository Matrix.xlsx"] = b"old-xlsx"
        fake.objects[f"bk/{ts}/skill/some-skill.md"] = b"old-md"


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
    fake.objects["bk/not-a-timestamp/file.txt"] = b"keep-me"  # non-ts segment untouched
    seed_backup_folders(fake, folders)

    result = await r2_prune_backups(
        sync_testlog_to_r2.PruneBackupsInput(now_ts=NOW_TS)
    )

    assert sorted(result.deleted_folders) == ["20251201120000", "20261101120000", "20261201120000"]
    assert result.deleted_objects == 3 * 2
    assert result.errors == []
    remaining = sorted(fake.objects)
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
    # three folders in month 202610, all between 1 week and 1 year old
    seed_backup_folders(fake, ["20261005120000", "20261015120000", "20261025120000"])

    result = await r2_prune_backups(
        sync_testlog_to_r2.PruneBackupsInput(now_ts=NOW_TS)
    )

    assert result.deleted_folders == ["20261005120000", "20261015120000"]
    assert fake.objects == {
        "bk/20261025120000/Response Repository Matrix.xlsx": b"old-xlsx",
        "bk/20261025120000/skill/some-skill.md": b"old-md",
    }


async def test_prune_list_failure_is_reported_not_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeR2()
    install_fake_r2(monkeypatch, fake)
    fake.list_error = client_error("AccessDenied", 403)
    seed_backup_folders(fake, ["20200101000000"])

    result = await r2_prune_backups(
        sync_testlog_to_r2.PruneBackupsInput(now_ts=NOW_TS)
    )

    assert result.deleted_folders == []
    assert result.deleted_objects == 0
    assert len(result.errors) == 1
    assert result.errors[0].startswith("list:AccessDenied(403)")
    assert fake.deleted == []


async def test_prune_delete_failure_is_reported_not_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeR2()
    install_fake_r2(monkeypatch, fake)
    fake.delete_error = client_error("ServiceUnavailable", 503)
    seed_backup_folders(fake, ["20200101000000"])

    result = await r2_prune_backups(
        sync_testlog_to_r2.PruneBackupsInput(now_ts=NOW_TS)
    )

    assert result.deleted_folders == []
    assert result.deleted_objects == 0
    assert len(result.errors) == 1
    assert result.errors[0].startswith("delete:20200101000000:ServiceUnavailable(503)")
    assert len(fake.deleted) == 0  # nothing actually deleted


async def test_prune_missing_config_is_non_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_r2(monkeypatch, FakeR2())
    monkeypatch.delenv("R2_BUCKET_NAME")

    with pytest.raises(WorkflowError, match="r2_not_configured") as exc_info:
        await r2_prune_backups(sync_testlog_to_r2.PruneBackupsInput(now_ts=NOW_TS))

    assert exc_info.value.non_retryable is True


async def test_sync_prunes_old_backups_before_uploading(
    temporal_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    served_b64 = make_workbook_b64([[1, None, "old", None, None, 5]])
    fake_github = FakeGitHub(served_b64)
    install_fake_github(monkeypatch, fake_github)
    install_fake_files(monkeypatch, FakeFilesAPI())
    fake_r2 = FakeR2()
    install_fake_r2(monkeypatch, fake_r2)
    monkeypatch.delenv("R2_ADDITIONAL", raising=False)
    fake_r2.objects["bk/20200101000000/Response Repository Matrix.xlsx"] = b"ancient"
    fake_r2.objects[f"bk/{NOW_TS}/keep.txt"] = b"current-run"

    result = await start_and_run(temporal_env, {})

    assert result["pruned_folders"] == 1
    assert result["pruned_objects"] == 1
    assert result["prune_errors"] == []
    assert fake_r2.deleted == ["bk/20200101000000/Response Repository Matrix.xlsx"]
    assert f"bk/{NOW_TS}/keep.txt" in fake_r2.objects  # current run folder never pruned
    assert result["r2_key"] == f"{PREFIX}/{FILE_NAME}"

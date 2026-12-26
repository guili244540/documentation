"""Append a QA record to (or update an existing record of) the QA records workbook in GitHub.

``download-testlog`` is in ``download_qa_records.py``; the Mistral Files API
publish/retention operations are in ``qr_mistral_files.py``. The full behavior
reference (configuration, sheets, run shape) is in the repository README. The
storage port and its GitHub implementation are in ``qa_records_client.py``; the
pure workbook functions are in ``qa_records_workbook.py`` — the activities here
only orchestrate storage reads, workbook transforms and storage writes. Every
GitHub call happens inside an activity, so the token never crosses the workflow
boundary.
"""

from __future__ import annotations

import os
from datetime import timedelta

import mistralai.workflows as workflows
from pydantic import BaseModel, ConfigDict, Field

from worker.workflows.qa_records_client import (
    # Re-exported for ``sync_qa_records_to_r2`` and the tests, which reach these
    # seams through this module's namespace.
    _auth_headers,
    _github_async_client,
    _github_config,
    _qa_records_store,
)
from worker.workflows.qr_mistral_files import (
    PublishQaRecordsFileInput,
    publish_qa_records_file,
)
from worker.workflows.qa_records_workbook import (
    # Re-exported for the tests, which import it from this module.
    EXPECTED_HEADERS,
    _apply_entry,
    _find_entry,
    _inspect_log,
)

GITHUB_API_RATE_LIMIT = workflows.RateLimit(
    time_window_in_sec=1, max_execution=30, key="github-api"
)


class NewTestEntry(BaseModel):
    """One row to append to the log.

    ``question`` and ``quality`` are required; every other column is optional and
    left empty when omitted. Categorical fields are checked against the allowed
    values of the workbook's ``Lists`` sheet during the commit.
    """

    model_config = ConfigDict(hide_input_in_errors=True)
    question: str = Field(min_length=1, max_length=2000, description="Question received")
    quality: int = Field(ge=1, le=5, description="Quality rating of the original answer")
    service_team: str | None = Field(default=None, max_length=200)
    prompt_used: str | None = Field(default=None, max_length=10000, description="Original prompt")
    mistral_answer: str | None = Field(default=None, max_length=10000, description="Original Mistral answer")
    error_category: str | None = Field(default=None, max_length=200)
    correction_level: str | None = Field(default=None, max_length=200)
    human_edited_answer: str | None = Field(default=None, max_length=10000)
    outcome: str | None = Field(default=None, max_length=200)
    validated_for_reuse: bool | None = Field(default=None)
    prompt_review_count: int | None = Field(
        default=None, ge=1, le=999, description="Prompts needed to obtain the final result"
    )
    test_id: int | None = Field(
        default=None, ge=1, description="Explicit Test ID; next free ID when omitted"
    )


class UpdateQaRecordsInput(BaseModel):
    """Input of the ``update-github-log`` workflow.

    With ``update_existing`` the workflow updates the row of the explicit
    ``entry.test_id`` in place instead of appending a new row; fields left
    ``None`` keep the values already stored in that row.
    """

    entry: NewTestEntry
    commit_message: str | None = Field(default=None, max_length=500)
    dry_run: bool = Field(
        default=False, description="Plan the change without committing anything"
    )
    update_existing: bool = Field(
        default=False,
        description="Update the existing Test ID row in place instead of appending",
    )


class UpdateQaRecordsOutput(BaseModel):
    dry_run: bool
    test_id: int
    message: str
    commit_sha: str | None = None
    commit_url: str | None = None
    file_url: str | None = None
    verified: bool | None = None
    file_id: str = ""
    signed_url: str = ""


class ReadQaRecordsInput(BaseModel):
    """``read_qa_records`` takes no business input; its configuration is worker env."""


class SheetState(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    base64_content: str
    blob_sha: str
    next_test_id: int
    existing_test_ids: list[int]
    headers: list[str]
    file_name: str
    file_id: str = ""
    signed_url: str = ""


class CommitQaRecordsInput(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    base64_content: str
    blob_sha: str
    entry: NewTestEntry
    test_id: int = Field(ge=1)
    commit_message: str
    update_existing: bool = False


class CommitResult(BaseModel):
    commit_sha: str
    commit_url: str
    file_url: str
    new_blob_sha: str


class VerifyQaRecordsInput(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    expected_blob_sha: str
    test_id: int
    question: str


class VerifyResult(BaseModel):
    verified: bool
    detail: str
    file_id: str = ""
    signed_url: str = ""


@workflows.activity(
    name="github-read-testlog",
    start_to_close_timeout=timedelta(seconds=30),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
    rate_limit=GITHUB_API_RATE_LIMIT,
)
async def read_qa_records(_: ReadQaRecordsInput) -> SheetState:
    """GET the workbook: base64 bytes, blob sha and the existing Test IDs."""
    cfg = _github_config()
    content_b64, blob_sha = await _qa_records_store().read()
    inspection = _inspect_log(content_b64, cfg["sheet"], cfg["header_row"])
    published = await publish_qa_records_file(
        PublishQaRecordsFileInput(
            base64_content=content_b64,
            file_name=os.path.basename(cfg["path"]),
        )
    )
    return SheetState(
        base64_content=content_b64,
        blob_sha=blob_sha,
        next_test_id=inspection.next_test_id,
        existing_test_ids=inspection.existing_test_ids,
        headers=inspection.headers,
        file_name=os.path.basename(cfg["path"]),
        file_id=published.file_id,
        signed_url=published.signed_url,
    )


@workflows.activity(
    name="github-commit-testlog",
    # A repeat of a partially applied write must not run twice: the blob sha makes
    # a second PUT fail with 409, so one attempt keeps the failure honest.
    start_to_close_timeout=timedelta(seconds=30),
    retry_policy_max_attempts=1,
    rate_limit=GITHUB_API_RATE_LIMIT,
)
async def commit_qa_records(params: CommitQaRecordsInput) -> CommitResult:
    """Write the entry to the log sheet (append, or update in place) and PUT the workbook."""
    cfg = _github_config()
    new_b64 = _apply_entry(
        params.base64_content,
        params.entry,
        params.test_id,
        params.update_existing,
        cfg["sheet"],
        cfg["lists_sheet"],
        cfg["header_row"],
        cfg["last_row"],
    )
    result = await _qa_records_store().write(
        new_b64, params.blob_sha, params.commit_message
    )
    return CommitResult(
        commit_sha=result.commit_sha,
        commit_url=result.commit_url,
        file_url=result.file_url,
        new_blob_sha=result.new_version,
    )


@workflows.activity(
    name="github-verify-testlog",
    start_to_close_timeout=timedelta(seconds=30),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
    rate_limit=GITHUB_API_RATE_LIMIT,
)
async def verify_qa_records(params: VerifyQaRecordsInput) -> VerifyResult:
    """GET the file back and confirm the committed row is really in it."""
    cfg = _github_config()
    content_b64, version = await _qa_records_store().read()
    if version != params.expected_blob_sha:
        return VerifyResult(verified=False, detail="blob sha changed after commit")
    match = _find_entry(
        content_b64, params.test_id, params.question, cfg["sheet"], cfg["header_row"]
    )
    # Publish the post-commit blob, so an update's output points at the workbook as committed.
    published = await publish_qa_records_file(
        PublishQaRecordsFileInput(
            base64_content=content_b64,
            file_name=os.path.basename(cfg["path"]),
        )
    )
    return VerifyResult(
        verified=match.verified,
        detail=match.detail,
        file_id=published.file_id,
        signed_url=published.signed_url,
    )


@workflows.workflow.define(name="update-github-log")
class UpdateQaRecords:
    @workflows.workflow.entrypoint
    async def run(self, data: UpdateQaRecordsInput) -> UpdateQaRecordsOutput:
        state = await read_qa_records(ReadQaRecordsInput())
        entry = data.entry
        question = entry.question.strip()
        test_id = entry.test_id if entry.test_id is not None else state.next_test_id
        if data.update_existing:
            if entry.test_id is None:
                raise workflows.WorkflowError(
                    "Updating requires an explicit test_id in the entry", non_retryable=True
                )
            if test_id not in state.existing_test_ids:
                raise workflows.WorkflowError(
                    f"Test ID {test_id} not found in the log", non_retryable=True
                )
        elif test_id in state.existing_test_ids:
            raise workflows.WorkflowError(
                f"Test ID {test_id} already exists in the log", non_retryable=True
            )
        message = data.commit_message or (
            f"Add test {test_id}: '{question[:80]}' (quality {entry.quality})"
        )
        if data.dry_run:
            return UpdateQaRecordsOutput(
                dry_run=True,
                test_id=test_id,
                message=f"DRY RUN — would commit: {message}",
                file_id=state.file_id,
                signed_url=state.signed_url,
            )
        commit = await commit_qa_records(
            CommitQaRecordsInput(
                base64_content=state.base64_content,
                blob_sha=state.blob_sha,
                entry=entry.model_copy(update={"question": question}),
                test_id=test_id,
                commit_message=message,
                update_existing=data.update_existing,
            )
        )
        verify = await verify_qa_records(
            VerifyQaRecordsInput(
                expected_blob_sha=commit.new_blob_sha,
                test_id=test_id,
                question=question,
            )
        )
        if not verify.verified:
            raise workflows.WorkflowError(
                f"Commit verification failed: {verify.detail}", non_retryable=True
            )
        return UpdateQaRecordsOutput(
            dry_run=False,
            test_id=test_id,
            message=message,
            commit_sha=commit.commit_sha,
            commit_url=commit.commit_url,
            file_url=commit.file_url,
            verified=True,
            file_id=verify.file_id or state.file_id,
            signed_url=verify.signed_url or state.signed_url,
        )

"""Read-only sibling of ``update-github-log``: return the QA records workbook's metadata
plus the Mistral Files API ``file_id`` and ``signed_url`` so the chat can offer the
workbook as a download. Goes through the same ``read_qa_records`` activity; the workbook
bytes are not returned inline.
"""

from __future__ import annotations

import base64

import mistralai.workflows as workflows
from pydantic import BaseModel

from worker.workflows.update_qa_records import ReadQaRecordsInput, read_qa_records


class DownloadQaRecordsInput(BaseModel):
    """``download-testlog`` takes no business input; its configuration is worker env."""


class DownloadQaRecordsOutput(BaseModel):
    file_name: str
    blob_sha: str
    size_bytes: int
    next_test_id: int
    existing_test_ids: list[int]
    file_id: str = ""
    signed_url: str = ""


@workflows.workflow.define(name="download-testlog")
class DownloadQaRecords:
    @workflows.workflow.entrypoint
    async def run(self, data: DownloadQaRecordsInput) -> DownloadQaRecordsOutput:
        state = await read_qa_records(ReadQaRecordsInput())
        content = base64.b64decode(state.base64_content)
        return DownloadQaRecordsOutput(
            file_name=state.file_name,
            blob_sha=state.blob_sha,
            size_bytes=len(content),
            next_test_id=state.next_test_id,
            existing_test_ids=state.existing_test_ids,
            file_id=state.file_id,
            signed_url=state.signed_url,
        )

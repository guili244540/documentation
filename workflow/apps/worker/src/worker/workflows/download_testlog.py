"""Return the current ``Response Repository Matrix.xlsx`` as a Files API download.

Read-only sibling of ``update-github-log``: it GETs the workbook through the same
``read_testlog`` activity (same workspace credential, same rate limit, same structure
checks) and returns the file name, blob sha, size and the existing/next Test IDs
together with the upload's ``file_id`` and a short-lived ``signed_url``. The workbook
bytes are not returned inline: anyone who can execute the deployment retrieves the
workbook through the Mistral Files API, which keeps working when the repository is
private — the token lives in the workspace secret ``githubtoken`` bound as
``GITHUB_TOKEN``, never in the conversation.

The chat agent that starts the execution shows the ``signed_url`` as a clickable link,
and a caller with a workspace token can download the file directly via
``/v1/files/{file_id}/content`` without the chat; reusing ``read_testlog`` guarantees
the published file is a workbook the log updater would accept. The link dies with the
file: the purge cron deletes the upload after 30 min + the purge cron delay of a few
min. The file name comes from the activity too: deterministic workflow code must not
read the environment.
"""

from __future__ import annotations

import base64

import mistralai.workflows as workflows
from pydantic import BaseModel

from worker.workflows.update_github_log import ReadTestLogInput, read_testlog


class DownloadTestLogInput(BaseModel):
    """``download-testlog`` takes no business input; its configuration is worker env."""


class DownloadTestLogOutput(BaseModel):
    file_name: str
    blob_sha: str
    size_bytes: int
    next_test_id: int
    existing_test_ids: list[int]
    file_id: str = ""
    signed_url: str = ""


@workflows.workflow.define(name="download-testlog")
class DownloadTestLog:
    @workflows.workflow.entrypoint
    async def run(self, data: DownloadTestLogInput) -> DownloadTestLogOutput:
        state = await read_testlog(ReadTestLogInput())
        content = base64.b64decode(state.base64_content)
        return DownloadTestLogOutput(
            file_name=state.file_name,
            blob_sha=state.blob_sha,
            size_bytes=len(content),
            next_test_id=state.next_test_id,
            existing_test_ids=state.existing_test_ids,
            file_id=state.file_id,
            signed_url=state.signed_url,
        )

"""Fixtures for workflow tests: the SDK's test-environment plumbing."""

import pytest

from mistralai.workflows.testing.fixtures import (  # noqa: F401
    clear_dependency_cache,
    event_loop,
    mock_upsert_search_attributes,
    setup_test_config,
    temporal_env,
)


@pytest.fixture(autouse=True)
def schedule_activities_on_the_base_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    """Schedule rate-limited activities on the base task queue in tests.

    The SDK routes an activity with ``rate_limit=`` onto a suffixed queue
    (``<queue>-rate-limited-<uuid>``) that no test worker polls, so the activity never
    starts and the workflow hits its execution timeout. Rate limiting is platform
    behavior (the production worker polls those queues), not what these tests exercise,
    so schedule everything on the base queue.
    """
    import mistralai.workflows.core.activity as activity_module

    monkeypatch.setattr(activity_module, "get_rate_limit", lambda func: None)

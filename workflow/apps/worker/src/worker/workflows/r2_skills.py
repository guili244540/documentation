"""Vibe skill helpers for the R2 backup: API client, fetch, SKILL.md serialisation."""

from __future__ import annotations

import os


def _skills_client() -> object:
    """The Mistral client for the skills API. Tests monkeypatch this seam.

    Uses ``FILES_API_KEY`` — the same workspace API key as the Files API calls — and
    falls back to the app's own credential. The worker's service-account token is
    scoped to the Workflows control plane.
    """
    from utils.mistral import mistral_client, mistral_client_with_api_key

    api_key = os.environ.get("FILES_API_KEY", "").strip()
    if api_key:
        return mistral_client_with_api_key(api_key)
    return mistral_client()


async def _fetch_skill(client: object, name: str) -> object | None:
    """Resolve a skill by name and fetch its full definition (latest version).

    ``list_async`` returns a pagination wrapper (``SkillsListResponse``): the current page
    is ``wrapper.result`` (with ``data``/``next_page_token``) and ``await wrapper.next()``
    yields the next wrapper or ``None``. The list endpoint only projects
    ``definition.description``; body and assets are read one skill at a time with GetSkill
    at a concrete version, so the version is taken from the list entry (``latest_version``,
    falling back to its own ``version``). Returns ``None`` when the skill is absent.
    """
    page = await client.beta.skills.list_async(page_size=100)
    while page is not None:
        for skill in page.result.data or []:
            if skill.name == name:
                version = getattr(skill, "latest_version", None) or skill.version
                return await client.beta.skills.get_async(skill_id=skill.id, version=version)
        page = await page.next()
    return None


def _skill_to_markdown(skill: object) -> str:
    """Serialise a skill as SKILL.md (frontmatter + body) — the form ``write_skill`` accepts.

    Tolerates a missing definition (the SDK models it as optional): the caller guards
    against it, and every field access here is defensive so a partial response can never
    raise ``AttributeError``.
    """
    import json

    definition = getattr(skill, "definition", None)
    description = getattr(definition, "description", None) if definition else None
    body = getattr(definition, "body", None) if definition else None
    lines = ["---", f"name: {skill.name}"]
    if description:
        lines.append(f"description: {json.dumps(description)}")
    lines.append(f"version: {skill.version}")
    if skill.sharing_scope:
        lines.append(f"sharing: {skill.sharing_scope}")
    if skill.aliases:
        lines.append("aliases:")
        lines.extend(f"- {alias}" for alias in skill.aliases)
    if skill.notes:
        lines.append(f"notes: {json.dumps(skill.notes)}")
    lines.extend(["---", "", body or "", ""])
    return "\n".join(lines)


def _skill_assets(skill: object) -> dict[str, str]:
    """Asset path -> text content of a skill's definition."""
    assets = getattr(skill.definition, "assets", None) or {}
    out: dict[str, str] = {}
    for path, asset in assets.items():
        text = getattr(asset, "text_content", None) or getattr(asset, "raw_content", None)
        if isinstance(text, str):
            out[path] = text
    return out

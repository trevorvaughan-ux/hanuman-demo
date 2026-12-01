"""Shared URL rules for media/board-media.json. The player uses the same join."""

from __future__ import annotations


def join_url(base: str, prefix: str, filename: str) -> str:
    parts = [base.rstrip("/")]
    if prefix:
        parts.append(prefix.strip("/"))
    parts.append(filename.lstrip("/"))
    return "/".join(parts)


def candidate_urls(lang: dict, bases: list[str], kind: str) -> list[str]:
    """kind is 'file' or 'vtt'. Local path, when present, is the last resort."""
    filename = lang.get(kind)
    if not filename:
        return []
    urls: list[str] = []
    for base in bases:
        for prefix in lang.get("paths") or [""]:
            urls.append(join_url(base, str(prefix), str(filename)))
    local_key = "local" if kind == "file" else "vttLocal"
    local = lang.get(local_key)
    if local:
        urls.append(str(local))
    return urls

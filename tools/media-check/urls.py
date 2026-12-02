"""Shared URL rules for media/board-media.json. The player uses the same join."""

from __future__ import annotations


def join_url(base: str, prefix: str, filename: str) -> str:
    parts = [base.rstrip("/")]
    if prefix:
        parts.append(prefix.strip("/"))
    parts.append(filename.lstrip("/"))
    return "/".join(parts)


def candidate_urls(lang: dict, bases: list[str], kind: str) -> list[str]:
    """kind is 'file' or 'vtt'.

    Order: each base × each path prefix for the primary filename, then each
    base × fileFallbacks/vttFallbacks (paths relative to the base), then a
    local file if one is named. The local file is the last resort.
    """
    filename = lang.get(kind)
    if not filename:
        return []
    extra_key = "fileFallbacks" if kind == "file" else "vttFallbacks"
    urls: list[str] = []
    for base in bases:
        for prefix in lang.get("paths") or [""]:
            urls.append(join_url(base, str(prefix), str(filename)))
        for relative in lang.get(extra_key) or []:
            urls.append(join_url(base, "", str(relative)))
    local_key = "local" if kind == "file" else "vttLocal"
    local = lang.get(local_key)
    if local:
        urls.append(str(local))
    return urls

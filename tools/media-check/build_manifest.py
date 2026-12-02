#!/usr/bin/env python3
"""Build media/board-media.json from the board's current video fields.

One config owns every playback URL. `bases` is an ordered mirror list.
Each language lists path prefixes in the order to try. A repoint is a
change to `bases` or to those prefixes, not a hunt through the page.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BOARD = ROOT / "whiteboard.html"
OUT = ROOT / "media" / "board-media.json"
VERSION = "2026-12-02.3"
CDN = "https://pebhikfbpgntedvbxqph.supabase.co/storage/v1/object/public/hani-board-test"

# Gani is the bow-wearing elephant. These stems are her videos.
# Hani is the monkey. This list is a label for checks, not a quality verdict.
GANI_STEMS = {
    "animal-safari", "bee-breath", "big-feeling-detective", "body-scan",
    "bullying-bystander-power-moves", "bunny-breaths", "candle-breath",
    "cloud-watching", "community-helper-gratitude", "confidence-builder",
    "cozy-place", "different-not-less", "digital-drain-reflection",
    "disappointment-reset", "emotion-weather-report", "facial-feelings-detective",
    "focus-fuel-gauge", "garden-growing", "goal-setting-ladder", "grounding-54321",
    "growth-mindset-the-word-yet", "hot-cocoa-breath", "include-someone-new",
    "kind-wishes", "lions-breath", "long-breath-out", "meet-your-brain",
    "my-trigger-tracker", "my-values-compass", "ocean-breath",
    "our-classroom-charter", "peaceful-place", "peer-pressure-pause-button",
    "rainbow-visualization", "rules-have-reasons", "saying-sorry-and-meaning-it",
    "size-of-the-problem", "snake-breath", "star-breath", "starfish-breath",
    "stop-and-go-brain-builder", "strengths-spotlight", "superhero-strength",
    "team-player-toolkit", "test-day-calm-down", "the-beautiful-oops",
    "the-big-change-map", "the-fairness-check", "the-forest-walk",
    "the-friendly-no", "the-group-chat-pause", "the-i-statement-builder",
    "the-independence-spark", "the-invisible-string", "the-morning-bridge",
    "the-need-namer", "the-personal-bubble", "the-plan-b-switch",
    "the-room-reader", "the-sensory-overload-reset", "the-strategy-matchmaker",
    "the-task-starter", "turn-taking-trainer", "volcano-breath", "worry-vs-real",
}


def stem_of(filename: str) -> str:
    name = filename.rsplit("/", 1)[-1]
    return re.sub(r"-(EN|ES)\.(mp4|vtt)$", "", name, flags=re.I)


def describe(url: str) -> dict[str, object] | None:
    if not url:
        return None
    local = None
    if url.startswith("assets/"):
        filename = url.rsplit("/", 1)[-1]
        local = url
        paths = ["z12026/padded", ""]
    elif url.startswith(CDN + "/"):
        rest = url[len(CDN) + 1:]
        filename = rest.rsplit("/", 1)[-1]
        if rest.startswith("z12026/masters/"):
            paths = ["z12026/masters"]
        else:
            paths = ["z12026/padded", ""]
    else:
        return None
    out: dict[str, object] = {"file": filename, "paths": paths}
    if local:
        out["local"] = local
    return out


def apply_bee(entry: dict[str, object]) -> None:
    """Bee Breath's corrected picture is the v2 file. The older padded cut is fallback."""
    if entry.get("id") != "beebreath":
        return
    for lang, code in (("en", "EN"), ("es", "ES")):
        block = entry.get(lang)
        if not isinstance(block, dict):
            continue
        old_file = str(block.get("file") or "")
        old_vtt = str(block.get("vtt") or "")
        block["file"] = f"bee-breath-{code}-v2.mp4"
        block["paths"] = ["z12026/padded"]
        if old_file:
            block["fileFallbacks"] = [f"z12026/padded/{old_file}", old_file]
        if old_vtt:
            block["vtt"] = f"bee-breath-{code}-v2.vtt"
            block["vttFallbacks"] = [f"z12026/padded/{old_vtt}", old_vtt]


def apply_hidden(entry: dict[str, object]) -> None:
    """Clips too weak to ship. Data and media stay; the board, download, and check skip them."""
    reasons = {
        "eaglearms": "Clip is too weak. Hidden until a reshoot.",
        "seatedtwist": "Clip is too weak. Hidden until a reshoot.",
        "seatedfigure4": "Clip is too weak. Hidden until a reshoot.",
    }
    reason = reasons.get(str(entry.get("id")))
    if not reason:
        return
    entry["hidden"] = True
    entry["hiddenReason"] = reason


def main() -> None:
    text = BOARD.read_text(encoding="utf-8")
    positions = [(m.start(), m.group(1)) for m in re.finditer(r'\{\s*id:"([^"]+)"', text)]
    seen: set[str] = set()
    ordered = []
    for start, ident in positions:
        if ident in seen:
            continue
        seen.add(ident)
        ordered.append((start, ident))
    tools = []
    for index, (start, ident) in enumerate(ordered):
        end = ordered[index + 1][0] if index + 1 < len(ordered) else start + 40000
        chunk = text[start:end]

        def grab(key: str) -> str:
            match = re.search(r"\b" + key + r':"((?:\\.|[^"\\])*)"', chunk)
            return match.group(1) if match else ""

        video = describe(grab("video"))
        video_es = describe(grab("videoEs"))
        if video is None and video_es is None:
            continue
        vtt = describe(grab("vtt"))
        vtt_es = describe(grab("vttEs"))
        if video and vtt:
            video["vtt"] = vtt["file"]
            if vtt.get("local"):
                video["vttLocal"] = vtt["local"]
        if video_es and vtt_es:
            video_es["vtt"] = vtt_es["file"]
            if vtt_es.get("local"):
                video_es["vttLocal"] = vtt_es["local"]
        filename = (video or video_es or {}).get("file", "")
        character = "Gani" if stem_of(str(filename)) in GANI_STEMS else "Hani"
        entry: dict[str, object] = {
            "id": ident,
            "name": grab("name"),
            "character": character,
        }
        if video:
            entry["en"] = video
        if video_es:
            entry["es"] = video_es
        apply_bee(entry)
        apply_hidden(entry)
        tools.append(entry)
    doc = {
        "version": VERSION,
        "bases": [CDN],
        "characters": {
            "Hani": "Pixar-style 3D monkey, brown fur, cream belly, large round ears.",
            "Gani": "Gray plush elephant, teal bow, cream sweater with teal trim. Approved character. SEL, breathing, and meditation videos are split between Hani and Gani.",
        },
        "tools": tools,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT} tools={len(tools)}")


if __name__ == "__main__":
    main()

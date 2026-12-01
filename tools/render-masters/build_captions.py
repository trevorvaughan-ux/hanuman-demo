#!/usr/bin/env python3
"""Build EN/ES WebVTT captions from local faster-whisper JSON, then mux them.

Whisper JSON is produced separately (see the module docstring in
render_masters.py). This step groups words into readable cues, applies a
correction list for names the model mishears, and writes:

  <slug>-EN.vtt / <slug>-ES.vtt
  and, when the master MP4 is present, a mov_text track inside that MP4.

Narration timing is not shifted. Audio in the masters starts at t=0.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

# Mishears seen on these calm ElevenLabs reads. Order matters.
EN_FIXES = (
    (r"\b[Hh]igh friends\b", "Hi friends"),
    (r"\b[Hh]i, friends\b", "Hi friends"),
    (r"\b[Hh]oney here\b", "I'm Hani"),
    (r"\bI am [Hh]oney\b", "I'm Hani"),
    (r"\bI'm [Hh]oney\b", "I'm Hani"),
    (r"\b[Hh]oney\b", "Hani"),
    (r"\b[Ss]lo-?neck\b", "Slow Neck"),
    (r"\bfigure four\b", "figure-4"),
    (r"\bFigure four\b", "Figure-4"),
    (r"\s+,", ","),
    (r"\s{2,}", " "),
)
ES_FIXES = (
    (r"\b[Hh]oney\b", "Hani"),
    (r"\b[Jj]ani\b", "Hani"),
    (r"\bpara te derecho\b", "párate derecho"),
    (r"\bde [Cc]uellos\b", "del cuello"),
    (r"\bgato o vaca\b", "gato-vaca"),
    (r"\s+,", ","),
    (r"\s{2,}", " "),
)


def clean(text: str, lang: str) -> str:
    fixes = EN_FIXES if lang == "en" else ES_FIXES
    for pattern, repl in fixes:
        text = re.sub(pattern, repl, text)
    return text.strip()


def stamp(seconds: float) -> str:
    if seconds < 0:
        seconds = 0.0
    millis = int(round(seconds * 1000))
    hours, millis = divmod(millis, 3_600_000)
    minutes, millis = divmod(millis, 60_000)
    secs, millis = divmod(millis, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def cues_from_transcript(data: dict, lang: str) -> list[tuple[float, float, str]]:
    words = []
    for segment in data.get("segments", []):
        if segment.get("words"):
            words.extend(segment["words"])
        elif segment.get("t"):
            words.append({"w": " " + segment["t"], "s": segment["s"], "e": segment["e"]})
    cues: list[tuple[float, float, str]] = []
    buf: list[dict] = []
    start = None
    for word in words:
        token = word.get("w") or ""
        if not token.strip():
            continue
        if start is None:
            start = float(word["s"])
        buf.append(word)
        text = clean("".join(item["w"] for item in buf), lang)
        end = float(word["e"])
        cut = (
            text.endswith((".", "?", "!", "…"))
            or len(text) >= 42
            or (end - start) >= 4.2
        )
        if cut and text:
            if end <= start:
                end = start + 0.4
            cues.append((start, end, text))
            buf = []
            start = None
    if buf and start is not None:
        text = clean("".join(item["w"] for item in buf), lang)
        end = float(buf[-1]["e"])
        if text:
            cues.append((start, max(end, start + 0.4), text))
    # Keep cues from overlapping by a frame.
    fixed = []
    for i, (start, end, text) in enumerate(cues):
        if i + 1 < len(cues) and end > cues[i + 1][0]:
            end = max(start + 0.2, cues[i + 1][0] - 0.05)
        fixed.append((start, end, text))
    return fixed


def write_vtt(cues: list[tuple[float, float, str]], dest: Path) -> None:
    lines = ["WEBVTT", ""]
    for index, (start, end, text) in enumerate(cues, 1):
        lines.append(str(index))
        lines.append(f"{stamp(start)} --> {stamp(end)}")
        lines.append(text)
        lines.append("")
    dest.write_text("\n".join(lines), encoding="utf-8")


def mux_vtt(master: Path, vtt: Path, language: str) -> None:
    tmp = master.with_suffix(".captioned.mp4")
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", str(master), "-i", str(vtt),
            "-map", "0:v:0", "-map", "0:a:0", "-map", "1:0",
            "-c:v", "copy", "-c:a", "copy", "-c:s", "mov_text",
            "-metadata:s:s:0", f"language={language}",
            "-movflags", "+faststart",
            str(tmp),
        ],
        check=True,
    )
    tmp.replace(master)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transcripts", type=Path, required=True)
    parser.add_argument("--masters", type=Path, required=True)
    parser.add_argument("--only", action="append", default=[])
    args = parser.parse_args(argv)
    files = sorted(args.transcripts.glob("*.json"))
    if args.only:
        files = [path for path in files if any(slug in path.name for slug in args.only)]
    if not files:
        print("no transcripts", file=sys.stderr)
        return 1
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        lang = data.get("language") or ("es" if path.stem.endswith("-es") else "en")
        cues = cues_from_transcript(data, lang)
        # Masters are named <slug>-EN.mp4; transcripts are <slug>-en.json.
        stem = path.stem
        if stem.endswith("-en"):
            out_stem = stem[:-3] + "-EN"
            mov_lang = "eng"
        elif stem.endswith("-es"):
            out_stem = stem[:-3] + "-ES"
            mov_lang = "spa"
        else:
            raise SystemExit(f"unexpected transcript name {path.name}")
        vtt = args.masters / f"{out_stem}.vtt"
        write_vtt(cues, vtt)
        master = args.masters / f"{out_stem}.mp4"
        if master.is_file():
            mux_vtt(master, vtt, mov_lang)
        print(f"{vtt.name} cues={len(cues)} muxed={master.is_file()}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""Nightly media check for the Hani board.

GET every video and caption with Range: bytes=0-0. Supabase answers HEAD
with cache-control: private and can 400 a live object. GET answers
public, max-age=31536000, immutable. 200 and 206 both count as present.
The first URL of each list is the one the board plays first. A non-200
there fails the run. On a rotating sample of those primaries, also require
a real duration and about 5 seconds of stillness at both ends.

Writes a JSON report to the path in --report (default ./media-check-report.json).
Exits 1 when anything that should play fails.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from urls import candidate_urls  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "media" / "board-media.json"
STILL_SECONDS = 4.6
SAMPLE_SIZE = 6


def fetch_status(url: str, timeout: float = 25.0) -> dict:
    """One-byte GET. 200 and 206 both mean the object is there."""
    if not url.startswith("http"):
        path = ROOT / url
        return {"url": url, "status": 200 if path.is_file() else 404, "local": True}
    request = urllib.request.Request(url, method="GET", headers={"Range": "bytes=0-0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read(1)
            status = response.status
            ok = status in (200, 206)
            return {
                "url": url,
                "status": 200 if ok else status,
                "http_status": status,
                "length": response.headers.get("Content-Length") or response.headers.get("Content-Range"),
                "type": response.headers.get("Content-Type"),
                "cache": response.headers.get("Cache-Control"),
                "cf": response.headers.get("CF-Cache-Status"),
            }
    except urllib.error.HTTPError as exc:
        return {"url": url, "status": exc.code}
    except Exception as exc:  # network, timeout
        return {"url": url, "status": 0, "error": str(exc)[:180]}


def probe_duration(url: str) -> float | None:
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=nw=1:nk=1", url,
            ],
            text=True,
            timeout=60,
        )
        return float(out.strip())
    except Exception:
        return None


def _frames(url: str, start: float, span: float) -> list[tuple[float, float]]:
    """(time, delta from previous frame) at 2 fps. Empty on failure."""
    cmd = [
        "ffmpeg", "-v", "error", "-ss", f"{max(0.0, start):.3f}", "-t", f"{span:.3f}",
        "-i", url, "-vf", "fps=2,scale=64:36,format=gray", "-f", "rawvideo", "-",
    ]
    try:
        raw = subprocess.check_output(cmd, timeout=90)
    except Exception:
        return []
    frame = 64 * 36
    prev = None
    time = max(0.0, start)
    points: list[tuple[float, float]] = []
    for index in range(0, len(raw) - frame + 1, frame):
        buf = raw[index:index + frame]
        if prev is not None:
            delta = sum(abs(buf[j] - prev[j]) for j in range(0, frame, 4)) / (frame / 4)
            points.append((time, delta))
        prev = buf
        time += 0.5
    return points


def still_open(url: str) -> float:
    """Seconds until the first frame change. The timestamp is the change itself,
    so a hold that ends on the 5.0s sample counts as 5.0, not 4.5."""
    points = _frames(url, 0.0, 7.0)
    for time, delta in points:
        if delta > 1.5:
            return time
    if not points:
        return 0.0
    return points[-1][0] + 0.5


def still_close(url: str, duration: float) -> float:
    span = 7.0
    start = max(0.0, duration - span)
    last_motion = start
    for time, delta in _frames(url, start, span):
        if delta > 1.5:
            last_motion = time
    return max(0.0, duration - last_motion)


def rotating_sample(items: list[dict], count: int) -> list[dict]:
    if not items:
        return []
    start = date.today().toordinal() % len(items)
    return [items[(start + offset) % len(items)] for offset in range(min(count, len(items)))]


def collect_assets(doc: dict) -> list[dict]:
    assets = []
    bases = list(doc.get("bases") or [])
    for tool in doc.get("tools") or []:
        if tool.get("hidden"):
            continue
        for lang in ("en", "es"):
            block = tool.get(lang)
            if not block:
                continue
            for kind in ("file", "vtt"):
                urls = candidate_urls(block, bases, kind)
                if not urls:
                    continue
                assets.append({
                    "id": tool.get("id"),
                    "name": tool.get("name"),
                    "character": tool.get("character"),
                    "lang": lang,
                    "kind": "video" if kind == "file" else "vtt",
                    "urls": urls,
                })
    return assets


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--report", type=Path, default=ROOT / "media-check-report.json")
    parser.add_argument("--sample", type=int, default=SAMPLE_SIZE)
    parser.add_argument("--skip-shape", action="store_true")
    args = parser.parse_args()
    doc = json.loads(args.manifest.read_text(encoding="utf-8"))
    hidden = [
        {"id": tool.get("id"), "name": tool.get("name"), "reason": tool.get("hiddenReason")}
        for tool in doc.get("tools") or []
        if tool.get("hidden")
    ]
    assets = collect_assets(doc)
    failures: list[dict] = []
    checked = []
    for asset in assets:
        primary = fetch_status(asset["urls"][0])
        row = {
            "id": asset["id"],
            "name": asset["name"],
            "character": asset["character"],
            "lang": asset["lang"],
            "kind": asset["kind"],
            "primary": primary,
        }
        if primary.get("status") != 200:
            # Fallbacks are recorded so a red run still shows what would play.
            row["fallbacks"] = [fetch_status(url) for url in asset["urls"][1:]]
            failures.append({
                "id": asset["id"],
                "file": asset["urls"][0],
                "status": primary.get("status"),
                "why": "primary URL did not return 200",
            })
        checked.append(row)

    videos = [asset for asset in assets if asset["kind"] == "video"]
    shape = []
    if not args.skip_shape:
        for asset in rotating_sample(videos, args.sample):
            url = asset["urls"][0]
            duration = probe_duration(url)
            open_still = still_open(url) if duration else 0.0
            close_still = still_close(url, duration) if duration and duration > 8 else 0.0
            item = {
                "id": asset["id"],
                "url": url,
                "duration": duration,
                "still_open": round(open_still, 2),
                "still_close": round(close_still, 2),
            }
            reasons = []
            if duration is None or duration < 8:
                reasons.append("duration missing or under 8s")
            if open_still < STILL_SECONDS:
                reasons.append(f"open still {open_still:.2f}s")
            if close_still < STILL_SECONDS:
                reasons.append(f"close still {close_still:.2f}s")
            if reasons:
                item["fail"] = reasons
                failures.append({"id": asset["id"], "file": url, "why": "; ".join(reasons)})
            shape.append(item)

    report = {
        "version": doc.get("version"),
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "assets": len(checked),
        "hidden": hidden,
        "failures": failures,
        "shape_sample": shape,
    }
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"assets {len(checked)} failures {len(failures)} report {args.report}")
    for failure in failures[:40]:
        print(f"  {failure['id']} {failure['why']} {failure['file']}")
    if len(failures) > 40:
        print(f"  … {len(failures) - 40} more")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

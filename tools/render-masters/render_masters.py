#!/usr/bin/env python3
"""Cut muxed Hani masters, and pad existing masters to 5s of stillness.

The 13 partial tools ship as one MP4 per language: H.264 1280x720 + AAC
narration, faststart, plus a sidecar VTT from tools/render-masters/build_captions.py.

Rules baked in:
- Narration is never sped up, trimmed, or time-compressed. The picture fits the voice.
- Veo ambient audio is dropped. No extra sound effects.
- Each master is visually still for 5s at the open and 5s at the close.
- A fading on-screen name sits in the first 3s. The MP3s already say the name
  in that window, so audio starts at t=0 (a silent preroll would push the name
  past 3s). Five seconds of silence is appended after the narration so the
  close is quiet.
- Fold law: a forward fold plays once (the descent is the one already in the
  still) and then holds. It is never looped and never ping-ponged.
- Ping-pong is only for cyclical motion (cat-cow, neck circles, shoulder rolls,
  wrist and finger stretches).
- Standing Side Stretch is one side in the clip. Side 2 is a mirror of that clip.
- Balloon Breath keeps the existing 720p picture, mutes its old soundtrack,
  drops the burned-in English title card, and lays the new shorter narration
  under the original picture pace. The extra tail of the old 156.8s cut is
  trimmed. The breath picture is not sped up.

Existing-master padding (``--pad-existing``) adds freeze frames and matching
silence so both ends reach 5s, and does not alter the narration samples.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

WIDTH = 1280
HEIGHT = 720
FPS = 24
OPEN_STILL = 5.0
CLOSE_STILL = 5.0
CLOSE_SILENCE = 5.0
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
CDN_BASE = (
    "https://pebhikfbpgntedvbxqph.supabase.co/storage/v1/object/public/"
    "hani-board-test/z12026/masters"
)


@dataclass(frozen=True)
class Tool:
    slug: str
    board_id: str
    title_en: str
    title_es: str
    strategy: str  # pingpong | once | fold | mirror | balloon
    clip_name: str
    # Balloon only: skip the burned-in English title card.
    clip_start: float = 0.0


CATALOG: tuple[Tool, ...] = (
    Tool("seated-cat-cow", "catcow", "Seated Cat-Cow", "Gato-vaca sentado", "pingpong", "seated-cat-cow.mp4"),
    Tool("gentle-seated-twist", "seatedtwist", "Gentle Seated Twist", "Giro sentado suave", "once", "gentle-seated-twist.mp4"),
    Tool("eagle-arms", "eaglearms", "Eagle Arms", "Brazos de águila", "once", "eagle-arms.mp4"),
    Tool("slow-neck-circles", "neckrolls", "Slow Neck Circles", "Círculos lentos del cuello", "pingpong", "slow-neck-circles.mp4"),
    Tool("wrist-and-finger-stretches", "wristfingerstretch", "Wrist and Finger Stretches", "Muñecas y dedos", "pingpong", "wrist-and-finger-stretches.mp4"),
    Tool("seated-side-bend", "seatedsidebend", "Seated Side Bend", "Inclinación lateral sentado", "once", "seated-side-bend.mp4"),
    Tool("seated-figure-4", "seatedfigure4", "Seated Figure-4", "Figura de cuatro sentado", "once", "seated-figure-4.mp4"),
    Tool("shoulder-rolls", "shoulderrolls", "Shoulder Rolls", "Círculos de hombros", "pingpong", "shoulder-rolls.mp4"),
    Tool("standing-side-stretch", "standingsidestretch", "Standing Side Stretch", "Estiramiento lateral de pie", "mirror", "standing-side-stretch.mp4"),
    Tool("standing-cat-cow", "standingcatcow", "Standing Cat-Cow", "Gato-vaca de pie", "pingpong", "standing-cat-cow.mp4"),
    Tool("seated-forward-fold", "seatedfold", "Seated Forward Fold", "Flexión hacia adelante sentado", "fold", "seated-forward-fold.mp4"),
    Tool("standing-forward-fold", "standingfold", "Standing Forward Fold", "Flexión hacia adelante de pie", "fold", "standing-forward-fold.mp4"),
    Tool("balloon-breath", "balloon", "Balloon Breath", "Respiración del globo", "balloon", "balloon-breath-existing.mp4", clip_start=4.25),
)


def ffmpeg_env() -> dict[str, str]:
    """Drop the tmux portal libncurses path, which breaks ffprobe's libcaca."""
    env = os.environ.copy()
    parts = [p for p in env.get("LD_LIBRARY_PATH", "").split(":") if p and "tmux-root" not in p]
    if parts:
        env["LD_LIBRARY_PATH"] = ":".join(parts)
    else:
        env.pop("LD_LIBRARY_PATH", None)
    return env


def run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=ffmpeg_env())
    if proc.returncode != 0:
        tail = (proc.stderr or "")[-2000:]
        raise RuntimeError(f"command failed ({proc.returncode}): {' '.join(cmd[:8])}\n{tail}")


def probe_duration(path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=nw=1:nk=1", str(path),
        ],
        text=True,
        env=ffmpeg_env(),
    )
    return float(out.strip())


def encode_video(src_args: list[str], vf: str, dest: Path, duration: float | None = None) -> None:
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        *src_args,
        "-vf", vf,
        "-an",
        "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "3.1",
    ]
    if duration is not None:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += [str(dest)]
    run(cmd)


def still_clip(image: Path, dest: Path, seconds: float) -> None:
    encode_video(
        ["-loop", "1", "-i", str(image)],
        f"scale={WIDTH}:{HEIGHT}:flags=bicubic,setsar=1,fps={FPS},format=yuv420p",
        dest,
        duration=seconds,
    )


def grab_frame(src: Path, dest: Path, at: float) -> None:
    run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{at:.3f}", "-i", str(src),
        "-frames:v", "1", str(dest),
    ])


def conform_clip(src: Path, dest: Path, start: float = 0.0) -> None:
    """Mute, 1280x720, 24fps. Optional start trims a burned-in title."""
    encode_video(
        ["-ss", f"{start:.3f}", "-i", str(src)],
        f"scale={WIDTH}:{HEIGHT}:flags=bicubic,setsar=1,fps={FPS},format=yuv420p",
        dest,
        duration=None,
    )


def hflip(src: Path, dest: Path) -> None:
    encode_video(
        ["-i", str(src)],
        f"hflip,scale={WIDTH}:{HEIGHT}:flags=bicubic,setsar=1,fps={FPS},format=yuv420p",
        dest,
    )


def pingpong(src: Path, dest: Path) -> float:
    """Forward then reverse, dropping the duplicated seam frame. Returns duration."""
    filt = (
        f"[0:v]fps={FPS},setpts=PTS-STARTPTS,split[f][b];"
        "[b]reverse,trim=start_frame=1,setpts=PTS-STARTPTS[r];"
        "[f][r]concat=n=2:v=1:a=0,format=yuv420p[v]"
    )
    run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src),
        "-filter_complex", filt, "-map", "[v]", "-an",
        "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p",
        str(dest),
    ])
    return probe_duration(dest)


def loop_clip(src: Path, dest: Path, seconds: float) -> None:
    if seconds <= 0.05:
        # A one-frame hold is produced by the caller instead.
        raise ValueError("loop length must be positive")
    run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-stream_loop", "-1", "-i", str(src),
        "-t", f"{seconds:.3f}", "-an",
        "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p",
        str(dest),
    ])


def concat_videos(parts: list[Path], dest: Path) -> None:
    lst = dest.with_suffix(".txt")
    lines = []
    for part in parts:
        escaped = str(part).replace("'", r"'\''")
        lines.append(f"file '{escaped}'")
    lst.write_text("\n".join(lines) + "\n", encoding="utf-8")
    run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", str(lst),
        "-c", "copy", str(dest),
    ])


def narration_audio(src: Path, dest: Path) -> float:
    """Copy narration samples through AAC and append silence. No atempo."""
    run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src),
        "-af", f"apad=pad_dur={CLOSE_SILENCE:.3f},aresample=44100,aformat=channel_layouts=mono",
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "1",
        str(dest),
    ])
    return probe_duration(dest)


def header_filter(textfile: Path) -> str:
    # Fade in over 0.4s, hold, fade out by 3.0s. Never sits past the first 3s.
    alpha = "if(lt(t\\,0.35)\\,t/0.35\\,if(lt(t\\,2.15)\\,1\\,if(lt(t\\,3.0)\\,(3.0-t)/0.85\\,0)))"
    return (
        f"drawtext=fontfile={FONT}:textfile={textfile}:reload=0"
        f":fontsize=46:fontcolor=white:borderw=4:bordercolor=black@0.55"
        f":x=(w-text_w)/2:y=42:alpha='{alpha}'"
    )


def mux(video: Path, audio: Path, header_text: str, dest: Path, work: Path) -> None:
    textfile = work / "header.txt"
    textfile.write_text(header_text + "\n", encoding="utf-8")
    dest.parent.mkdir(parents=True, exist_ok=True)
    run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video), "-i", str(audio),
        "-vf", header_filter(textfile),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
        "-maxrate", "2500k", "-bufsize", "5000k",
        "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "3.1",
        "-r", str(FPS),
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "1",
        "-movflags", "+faststart",
        "-shortest",
        str(dest),
    ])


def build_picture(tool: Tool, clip: Path, total: float, work: Path) -> Path:
    """Picture timeline of `total` seconds. Audio is attached later."""
    conformed = work / "clip.mp4"
    conform_clip(clip, conformed, start=tool.clip_start)
    clip_dur = probe_duration(conformed)
    frame0 = work / "frame0.png"
    frame_end = work / "frame_end.png"
    grab_frame(conformed, frame0, 0.05)
    grab_frame(conformed, frame_end, max(0.0, clip_dur - 0.08))

    parts: list[Path] = []

    if tool.strategy == "pingpong":
        cycle = work / "cycle.mp4"
        cycle_dur = pingpong(conformed, cycle)
        middle_budget = total - OPEN_STILL - CLOSE_STILL
        loops = int(middle_budget // cycle_dur)
        played = loops * cycle_dur
        rest = middle_budget - played
        parts.append(work / "open.mp4")
        still_clip(frame0, parts[-1], OPEN_STILL)
        if played > 0.2:
            looped = work / "looped.mp4"
            loop_clip(cycle, looped, played)
            parts.append(looped)
        if rest > 0.05:
            hold = work / "midhold.mp4"
            still_clip(frame0, hold, rest)
            parts.append(hold)
        close = work / "close.mp4"
        still_clip(frame0, close, CLOSE_STILL)
        parts.append(close)
    elif tool.strategy == "fold":
        # One descent, born in the still: hold the opening shape, play the
        # single rise once, rest on the tall final frame. Never loop.
        hold_len = total - clip_dur - CLOSE_STILL
        if hold_len < OPEN_STILL:
            raise RuntimeError(f"{tool.slug}: narration too short for a 5s open still")
        parts.append(work / "open.mp4")
        still_clip(frame0, parts[-1], hold_len)
        parts.append(conformed)
        close = work / "close.mp4"
        still_clip(frame_end, close, CLOSE_STILL)
        parts.append(close)
    elif tool.strategy == "mirror":
        flipped = work / "flipped.mp4"
        hflip(conformed, flipped)
        flip_end = work / "flip_end.png"
        grab_frame(flipped, flip_end, max(0.0, probe_duration(flipped) - 0.08))
        between = 1.5
        used = OPEN_STILL + clip_dur + between + probe_duration(flipped)
        tail = total - used
        if tail < CLOSE_STILL:
            raise RuntimeError(f"{tool.slug}: narration too short to show both sides and a 5s close")
        parts.append(work / "open.mp4")
        still_clip(frame0, parts[-1], OPEN_STILL)
        parts.append(conformed)
        bridge = work / "bridge.mp4"
        still_clip(frame_end, bridge, between)
        parts.append(bridge)
        parts.append(flipped)
        close = work / "close.mp4"
        still_clip(flip_end, close, tail)
        parts.append(close)
    elif tool.strategy in ("once", "balloon"):
        # Play the (already paced) clip once, then hold its last frame.
        # Balloon's clip_start has already dropped the English title card,
        # and conform_clip did not speed the picture. The tail past `total`
        # is the old longer script, so it is not played.
        play_for = min(clip_dur, total - OPEN_STILL - CLOSE_STILL)
        if play_for < 1:
            raise RuntimeError(f"{tool.slug}: no room to play the picture")
        played = work / "played.mp4"
        encode_video(
            ["-i", str(conformed)],
            f"scale={WIDTH}:{HEIGHT}:flags=bicubic,setsar=1,fps={FPS},format=yuv420p",
            played,
            duration=play_for,
        )
        end_at = max(0.0, play_for - 0.08)
        grab_frame(played, frame_end, end_at)
        tail = total - OPEN_STILL - play_for
        parts.append(work / "open.mp4")
        still_clip(frame0, parts[-1], OPEN_STILL)
        parts.append(played)
        close = work / "close.mp4"
        still_clip(frame_end, close, tail)
        parts.append(close)
    else:
        raise RuntimeError(f"unknown strategy {tool.strategy}")

    picture = work / "picture.mp4"
    concat_videos(parts, picture)
    return picture


def render_one(tool: Tool, lang: str, src_root: Path, out_dir: Path, work_root: Path) -> Path:
    title = tool.title_en if lang == "EN" else tool.title_es
    narr = src_root / "narration" / f"{tool.slug}-{lang.lower()}.mp3"
    clip = src_root / "clips" / tool.clip_name
    if not narr.is_file():
        raise FileNotFoundError(narr)
    if not clip.is_file():
        raise FileNotFoundError(clip)
    work = work_root / f"{tool.slug}-{lang}"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    audio = work / "audio.m4a"
    audio_dur = narration_audio(narr, audio)
    # Picture matches the padded audio. shortest on mux guards a frame of drift.
    picture = build_picture(tool, clip, audio_dur, work)
    dest = out_dir / f"{tool.slug}-{lang}.mp4"
    mux(picture, audio, title, dest, work)
    return dest


def _silence_log(path: Path, start: float, span: float) -> tuple[list[float], list[float]]:
    proc = subprocess.run(
        [
            "ffmpeg", "-ss", f"{start:.3f}", "-t", f"{span:.3f}", "-i", str(path),
            "-af", "silencedetect=noise=-40dB:d=0.15", "-f", "null", "-",
        ],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=ffmpeg_env(),
    )
    starts: list[float] = []
    ends: list[float] = []
    for line in proc.stderr.splitlines():
        if "silence_start:" in line:
            starts.append(start + float(line.split("silence_start:")[1].strip()))
        elif "silence_end:" in line:
            ends.append(start + float(line.split("silence_end:")[1].split("|")[0].strip()))
    return starts, ends


def silence_edges(path: Path) -> tuple[float, float]:
    """Leading and trailing silence, noise floor -40 dB. Only the ends are decoded."""
    dur = probe_duration(path)
    span = min(8.0, dur)
    starts, ends = _silence_log(path, 0.0, span)
    lead = ends[0] if starts and starts[0] <= 0.08 and ends else (span if starts and not ends else 0.0)
    tail_starts, tail_ends = _silence_log(path, max(0.0, dur - span), span)
    trail = 0.0
    if tail_starts:
        last = tail_starts[-1]
        closed = [end for end in tail_ends if end > last + 0.05]
        if not closed:
            trail = dur - last
    return lead, trail


def visual_still_edges(path: Path, sample_seconds: float = 8.0) -> tuple[float, float]:
    """How long the opening and closing pictures stay effectively frozen."""
    dur = probe_duration(path)

    def diffs(start: float, span: float) -> list[tuple[float, float]]:
        cmd = [
            "ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{span:.3f}",
            "-i", str(path),
            "-vf", "fps=4,scale=64:36,format=gray",
            "-f", "rawvideo", "-",
        ]
        raw = subprocess.check_output(cmd, env=ffmpeg_env())
        frame = 64 * 36
        out: list[tuple[float, float]] = []
        prev = None
        t = start
        for i in range(0, len(raw) - frame + 1, frame):
            buf = raw[i:i + frame]
            if prev is not None:
                delta = sum(abs(buf[j] - prev[j]) for j in range(0, frame, 4)) / (frame / 4)
                out.append((t, delta))
            prev = buf
            t += 0.25
        return out

    open_diffs = diffs(0.0, min(sample_seconds, dur))
    lead = 0.0
    for t, delta in open_diffs:
        if delta < 1.5:
            lead = t
        else:
            break
    close_diffs = diffs(max(0.0, dur - sample_seconds), min(sample_seconds, dur))
    trail = 0.0
    for t, delta in reversed(close_diffs):
        if delta < 1.5:
            trail = dur - t
        else:
            break
    return lead, trail


def inspect_master(path: Path) -> dict[str, float | str | bool]:
    v_lead, v_trail = visual_still_edges(path)
    a_lead, a_trail = silence_edges(path)
    return {
        "file": path.name,
        "duration": round(probe_duration(path), 2),
        "visual_still_open": round(v_lead, 2),
        "visual_still_close": round(v_trail, 2),
        "audio_silence_open": round(a_lead, 2),
        "audio_silence_close": round(a_trail, 2),
        "fails_5s_open": v_lead < 4.6 or a_lead < 4.6,
        "fails_5s_close": v_trail < 4.6 or a_trail < 4.6,
        # Spoken name cannot be in the first 3s when the open is silent.
        "fails_spoken_label_in_3s": a_lead >= 2.6,
    }


def pad_existing(src: Path, dest: Path) -> dict[str, float | str | bool]:
    """Add freeze + silence so both ends reach 5s. Narration samples stay intact."""
    info = inspect_master(src)
    add_open = max(0.0, OPEN_STILL - float(info["visual_still_open"]), OPEN_STILL - float(info["audio_silence_open"]))
    add_close = max(0.0, CLOSE_STILL - float(info["visual_still_close"]), CLOSE_STILL - float(info["audio_silence_close"]))
    # Snap tiny float noise.
    if add_open < 0.08:
        add_open = 0.0
    if add_close < 0.08:
        add_close = 0.0
    dest.parent.mkdir(parents=True, exist_ok=True)
    if add_open == 0.0 and add_close == 0.0:
        shutil.copy2(src, dest)
        info["padded"] = False
        return info
    # Delay audio by the same amount the picture is frozen, so the narration
    # stays locked to the picture. apad extends the close. No atempo.
    delay_ms = int(round(add_open * 1000))
    audio_filter = f"adelay={delay_ms}:all=1,apad=pad_dur={add_close:.3f},aresample=44100"
    video_filter = (
        f"tpad=start_mode=clone:start_duration={add_open:.3f}:"
        f"stop_mode=clone:stop_duration={add_close:.3f},fps={FPS},format=yuv420p"
    )
    run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src),
        "-vf", video_filter,
        "-af", audio_filter,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
        "-maxrate", "3500k", "-bufsize", "7000k",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ac", "1",
        "-movflags", "+faststart",
        str(dest),
    ])
    info["padded"] = True
    info["added_open"] = round(add_open, 3)
    info["added_close"] = round(add_close, 3)
    return info


def write_url_manifest(out_dir: Path) -> None:
    rows = []
    for tool in CATALOG:
        for lang in ("EN", "ES"):
            name = f"{tool.slug}-{lang}.mp4"
            rows.append({
                "board_id": tool.board_id,
                "slug": tool.slug,
                "lang": lang,
                "strategy": tool.strategy,
                "file": name,
                "vtt": f"{tool.slug}-{lang}.vtt",
                "url": f"{CDN_BASE}/{name}",
                "vtt_url": f"{CDN_BASE}/{tool.slug}-{lang}.vtt",
            })
    (out_dir / "manifest.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    repo_copy = Path(__file__).resolve().parent / "manifest.json"
    repo_copy.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", type=Path, help="Directory with clips/ and narration/")
    parser.add_argument("--out", type=Path, help="Where <slug>-EN.mp4 and <slug>-ES.mp4 are written")
    parser.add_argument("--only", action="append", default=[], help="Slug to render (repeatable)")
    parser.add_argument("--lang", choices=("EN", "ES", "both"), default="both")
    parser.add_argument("--work", type=Path, default=Path("/tmp/hani-master-work"))
    parser.add_argument("--pad-existing", type=Path, help="Directory of existing *-EN.mp4 / *-ES.mp4 masters")
    parser.add_argument("--pad-out", type=Path, help="Where padded masters are written")
    parser.add_argument("--pad-list", type=Path, help="Write the 5s / self-label failure list as JSON")
    parser.add_argument("--list-only", action="store_true", help="With --pad-existing, inspect and do not encode")
    args = parser.parse_args(argv)

    if args.pad_existing:
        files = sorted(args.pad_existing.glob("*-EN.mp4")) + sorted(args.pad_existing.glob("*-ES.mp4"))
        # Skip the new partials' ingredients and the triangle placeholder.
        files = [p for p in files if "Triangle" not in p.name and "triangle" not in p.name.lower()]
        report = []
        for path in files:
            if args.list_only or not args.pad_out:
                report.append(inspect_master(path))
                print(path.name, report[-1]["fails_5s_open"], report[-1]["fails_5s_close"], flush=True)
            else:
                dest = args.pad_out / path.name
                print("pad", path.name, flush=True)
                report.append(pad_existing(path, dest))
        if args.pad_list:
            args.pad_list.parent.mkdir(parents=True, exist_ok=True)
            args.pad_list.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        fails = [r for r in report if r.get("fails_5s_open") or r.get("fails_5s_close") or r.get("fails_spoken_label_in_3s")]
        print(f"inspected {len(report)} failed_shape_or_label {len(fails)}")
        return 0

    if not args.src or not args.out:
        parser.error("--src and --out are required unless --pad-existing is set")
    langs = ("EN", "ES") if args.lang == "both" else (args.lang,)
    tools = [t for t in CATALOG if not args.only or t.slug in args.only]
    if args.only and len(tools) != len(args.only):
        known = {t.slug for t in CATALOG}
        missing = [s for s in args.only if s not in known]
        parser.error(f"unknown slug: {missing}")
    args.out.mkdir(parents=True, exist_ok=True)
    args.work.mkdir(parents=True, exist_ok=True)
    for tool in tools:
        for lang in langs:
            print(f"render {tool.slug} {lang} ({tool.strategy})", flush=True)
            dest = render_one(tool, lang, args.src, args.out, args.work)
            print(f"  {dest.name} {probe_duration(dest):.2f}s", flush=True)
    write_url_manifest(args.out)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)

#!/usr/bin/env python3
"""Linux replacement for hard_subtitle_ocr.swift.

Same CLI and same JSONL output as the Swift scanner, so
hard_subtitle_tracks.py / hard_subtitles.py can consume it unchanged:
  first line: {"duration": .., "fps": .., "languages": [...], "mode": "full"|"probe",
               "windows": [{"start": .., "end": ..}, ...]}
  then one line per sampled frame:
  {"time": .., "actualTime": .., "detections": [{"text": .., "confidence": ..,
    "x": .., "y": .., "width": .., "height": ..}, ...]}
Coordinates are normalised 0-1 with y measured from the top of the frame
(the Swift/Vision output uses y from the top as well, after its flip).

OCR engine: RapidOCR (rapidocr-onnxruntime, Chinese + English, local,
no cloud). If RapidOCR is unavailable, fall back to Tesseract if it is
installed (tesseract-ocr + chi-sim / chi-tra / eng language data).
Frames are extracted with ffmpeg, which must be on PATH.

Usage:
  python3 hard_subtitle_ocr_linux.py VIDEO [--probe [--probe-at SECONDS]...]
      [--fps 3] [--languages zh-Hans,zh-Hant,en-US]
"""

import argparse
import json
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def probe_duration(video):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(video)],
        capture_output=True, text=True, check=True)
    duration = float(result.stdout.strip())
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("could not read a positive video duration")
    return duration


def scan_windows(start, end, probe, probe_centers):
    count, length = 8, 6.0
    duration = end - start
    if probe_centers:
        width = min(duration, length)
        windows = []
        for center in sorted(probe_centers):
            if not start <= center <= end:
                raise ValueError(f"--probe-at {center} is outside the video range {start}-{end} seconds")
            lower = max(start, min(center - width / 2, end - width))
            upper = min(end, lower + width)
            if windows and lower <= windows[-1][1]:
                windows[-1] = (windows[-1][0], max(windows[-1][1], upper))
            else:
                windows.append((lower, upper))
        return windows
    if not probe or duration <= count * length:
        return [(start, end)]
    bin_width = duration / count
    windows = []
    for index in range(count):
        midpoint = start + (index + 0.5) * bin_width
        lower = max(midpoint - length / 2, windows[-1][1] if windows else start)
        windows.append((lower, min(end, lower + length)))
    return windows


def extract_frames(video, window, fps, out_dir):
    """Extract frames in [start, end) at fps; return [(time, path), ...]."""
    start, end = window
    count = max(1, int(round((end - start) * fps)))
    out_dir.mkdir(parents=True, exist_ok=True)
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
               "-ss", str(start), "-to", str(end), "-i", str(video),
               "-vf", f"fps={fps}", "-q:v", "2",
               str(out_dir / "frame-%04d.jpg")]
    subprocess.run(command, check=True)
    frames = sorted(out_dir.glob("frame-*.jpg"))
    result = []
    for index, path in enumerate(frames[:count]):
        time = start + (index + 0.5) / fps
        time = min(time, end - 1e-3)
        result.append((time, path))
    return result


class RapidOcrEngine:
    def __init__(self):
        from rapidocr_onnxruntime import RapidOCR
        self.engine = RapidOCR()

    def detect(self, path):
        from PIL import Image
        width, height = Image.open(path).size
        result, _ = self.engine(str(path))
        detections = []
        if not result:
            return detections
        for box, text, score in result:
            text = (text or "").strip()
            if not text:
                continue
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            x0, x1 = min(xs) / width, max(xs) / width
            y0, y1 = min(ys) / height, max(ys) / height
            detections.append({"text": text, "confidence": float(score),
                               "x": round(x0, 4), "y": round(y0, 4),
                               "width": round(x1 - x0, 4), "height": round(y1 - y0, 4)})
        return detections


class TesseractEngine:
    def __init__(self, languages):
        self.langs = "+".join({"zh-Hans": "chi_sim", "zh-Hant": "chi_tra",
                               "en-US": "eng", "en": "eng"}.get(lang, "eng")
                              for lang in languages)

    def detect(self, path):
        result = subprocess.run(
            ["tesseract", str(path), "stdout", "--psm", "6", "-l", self.langs, "tsv"],
            capture_output=True, text=True, check=True)
        lines = result.stdout.splitlines()
        if not lines:
            return []
        header = lines[0].split("\t")
        idx = {name: i for i, name in enumerate(header)}
        detections = []
        for row in lines[1:]:
            parts = row.split("\t")
            if len(parts) < len(header):
                continue
            try:
                level = int(parts[idx["level"]])
                conf = float(parts[idx["conf"]])
                text = parts[idx["text"]].strip()
                left, top = int(parts[idx["left"]]), int(parts[idx["top"]])
                w, h = int(parts[idx["width"]]), int(parts[idx["height"]])
            except (ValueError, KeyError):
                continue
            if level != 5 or not text or conf < 0:
                continue
            from PIL import Image
            width, height = Image.open(path).size
            detections.append({"text": text, "confidence": round(conf / 100, 4),
                               "x": round(left / width, 4), "y": round(top / height, 4),
                               "width": round(w / width, 4), "height": round(h / height, 4)})
        return detections


def make_engine(languages):
    try:
        return RapidOcrEngine()
    except Exception as error:
        print(f"RapidOCR unavailable ({error}), falling back to Tesseract.", file=sys.stderr)
        if not shutil.which("tesseract"):
            raise ValueError("no OCR engine available on Linux: install rapidocr-onnxruntime "
                             "or tesseract-ocr with chi-sim / chi-tra / eng data")
        return TesseractEngine(languages)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--probe-at", action="append", type=float, default=[], metavar="SECONDS")
    parser.add_argument("--fps", type=float, default=3)
    parser.add_argument("--languages", default="zh-Hans,zh-Hant,en-US")
    args = parser.parse_args()
    if not args.video.is_file():
        parser.error("supply a local video file")
    if args.probe_at and (not args.probe or len(args.probe_at) > 4
                          or any(not math.isfinite(c) or c < 0 for c in args.probe_at)):
        parser.error("--probe-at requires --probe and up to four nonnegative times")
    if not 0 < args.fps <= 60:
        parser.error("--fps must be greater than 0 and at most 60")
    if not shutil.which("ffmpeg"):
        parser.error("ffmpeg is required on Linux")

    languages = [part.strip() for part in args.languages.split(",") if part.strip()]
    duration = probe_duration(args.video)
    windows = scan_windows(0, duration, args.probe, args.probe_at)
    mode = "probe" if args.probe else "full"
    metadata = {"duration": duration, "fps": args.fps, "languages": languages,
                "mode": mode,
                "windows": [{"start": s, "end": e} for s, e in windows]}
    print(json.dumps(metadata, ensure_ascii=False), flush=True)

    engine = make_engine(languages)
    with tempfile.TemporaryDirectory(prefix="ytdlp-linux-ocr-") as temp:
        for window_index, window in enumerate(windows):
            frame_dir = Path(temp) / f"w{window_index}"
            for time, path in extract_frames(args.video, window, args.fps, frame_dir):
                detections = engine.detect(path)
                print(json.dumps({"time": round(time, 3), "actualTime": round(time, 3),
                                  "detections": detections}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()

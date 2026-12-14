#!/usr/bin/env python3
"""Group Vision OCR line detections into timed SRT and reviewable JSON cues."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
from statistics import median
import sys
import unicodedata


def text_key(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


@dataclass(frozen=True)
class Detection:
    text: str
    key: str
    confidence: float
    bounds: tuple

    @classmethod
    def from_record(cls, record):
        text = record["text"].strip()
        confidence = float(record["confidence"])
        bounds = tuple(float(record[axis]) for axis in ("x", "y", "width", "height"))
        if not all(math.isfinite(value) for value in (confidence, *bounds)):
            raise ValueError("OCR confidence and bounds must be finite")
        return cls(text, text_key(text), confidence, bounds)


@dataclass
class Track:
    hits: list = field(default_factory=list)

    @property
    def last(self):
        return self.hits[-1]

    def append(self, frame_index, detection):
        self.hits.append((frame_index, detection))


def load_frames(path):
    frames = []
    metadata = {}
    with Path(path).open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"line {line_number}: {error.msg}") from error
            if not isinstance(record, dict):
                raise ValueError(f"line {line_number}: expected an OCR record")
            if "time" in record:
                frames.append(record)
            elif not frames:
                metadata.update(record)
            else:
                raise ValueError(f"line {line_number}: OCR frame lacks a time")
    return frames, metadata


def position_distance(first, second):
    x1, y1, w1, h1 = first
    x2, y2, w2, h2 = second
    return math.hypot(x1 + w1 / 2 - x2 - w2 / 2, y1 + h1 / 2 - y2 - h2 / 2)


def near_position(first, second):
    x1, y1, w1, h1 = first
    x2, y2, w2, h2 = second
    return (
        abs(x1 + w1 / 2 - x2 - w2 / 2) <= max(0.035, min(w1, w2) / 2)
        and abs(y1 + h1 / 2 - y2 - h2 / 2) <= max(0.012, min(h1, h2) * 0.7)
    )


def connect_detections(times, observations, interval):
    tracks = []
    active = defaultdict(list)
    for frame_index, detections in enumerate(observations):
        current = defaultdict(list)
        for detection in detections:
            current[detection.key].append(detection)

        next_active = defaultdict(list)
        for key in active.keys() | current.keys():
            candidates = active.get(key, [])
            current_lines = current.get(key, [])
            edges = []
            for track_index, track in enumerate(candidates):
                previous_index, previous = track.last
                gap = frame_index - previous_index
                elapsed = times[frame_index] - times[previous_index]
                if gap > 2 or elapsed > (gap + 0.35) * interval:
                    continue
                for line_index, line in enumerate(current_lines):
                    if gap == 2 and any(
                        near_position(other.bounds, previous.bounds)
                        or near_position(other.bounds, line.bounds)
                        for other in observations[frame_index - 1]
                    ):
                        continue
                    edges.append((gap, position_distance(previous.bounds, line.bounds), track_index, line_index))

            used_tracks = set()
            used_lines = set()
            for _, _, track_index, line_index in sorted(edges):
                if track_index in used_tracks or line_index in used_lines:
                    continue
                candidates[track_index].append(frame_index, current_lines[line_index])
                used_tracks.add(track_index)
                used_lines.add(line_index)

            for track in candidates:
                if frame_index - track.last[0] <= 1:
                    next_active[key].append(track)
            for line_index, line in enumerate(current_lines):
                if line_index in used_lines:
                    continue
                track = Track()
                track.append(frame_index, line)
                tracks.append(track)
                next_active[key].append(track)
        active = next_active
    return tracks


def time_boundary(times, index, direction, interval, duration):
    step = interval
    adjacent = index + direction
    if 0 <= adjacent < len(times):
        step = min(step, abs(times[index] - times[adjacent]))
    estimated = max(0, times[index] + direction * step / 2)
    return min(estimated, duration) if duration is not None else estimated


def track_result(track, times, actual_times, interval, duration):
    occurrences = Counter(line.text for _, line in track.hits)
    confidence_totals = defaultdict(float)
    for _, line in track.hits:
        confidence_totals[line.text] += line.confidence
    text = max(occurrences, key=lambda option: (occurrences[option], confidence_totals[option], len(option)))
    first_index, first = track.hits[0]
    last_index, last = track.last
    fields = ("x", "y", "width", "height")
    return {
        "start": time_boundary(times, first_index, -1, interval, duration),
        "end": time_boundary(times, last_index, 1, interval, duration),
        "text": text,
        "confidence": round(sum(confidence_totals.values()) / len(track.hits), 4),
        "samples": len({actual_times[index] for index, _ in track.hits}),
        "bounds": dict(zip(fields, first.bounds)),
        "last_bounds": dict(zip(fields, last.bounds)),
    }


def find_static_text(tracks, times, interval, duration):
    stable_tracks = defaultdict(list)
    shorter_lines_by_frame = defaultdict(set)
    for index, track in enumerate(tracks):
        _, first = track.hits[0]
        if all(position_distance(first.bounds, line.bounds) <= 0.025 for _, line in track.hits):
            stable_tracks[first.key].append((index, track))
        if len(track.hits) > 1 and times[track.last[0]] - times[track.hits[0][0]] + interval < 3:
            for frame_index, line in track.hits:
                shorter_lines_by_frame[frame_index].add(line.key)

    static = set()
    coverage_threshold = max(6, duration * 0.65) if duration is not None else math.inf
    short_video_threshold = max(3, duration * 0.85) if duration is not None else math.inf
    for key, same_text in stable_tracks.items():
        locations = []
        for index, track in same_text:
            first_index, first = track.hits[0]
            if times[track.last[0]] - times[first_index] + interval >= 12.0:
                static.add(index)
            for bounds, members, frame_indexes in locations:
                if position_distance(bounds, first.bounds) <= 0.025:
                    break
            else:
                members, frame_indexes = [], set()
                locations.append((first.bounds, members, frame_indexes))
            members.append(index)
            frame_indexes.update(frame_index for frame_index, _ in track.hits)

        for _, members, frame_indexes in locations:
            coverage = len(frame_indexes) * interval
            if coverage >= coverage_threshold:
                static.update(members)
            elif coverage >= short_video_threshold:
                changing_lines = set().union(*(shorter_lines_by_frame[index] for index in frame_indexes))
                if len(changing_lines - {key}) >= 2:
                    static.update(members)
    return static


def build_tracks(frames, *, interval=None, duration=None, coverage_duration=None, min_hits=2, min_confidence=0.45):
    if min_hits < 1 or not 0 <= min_confidence <= 1:
        raise ValueError("minimum hits must be positive and confidence must be between 0 and 1")
    times = [float(frame["time"]) for frame in frames]
    if any(not math.isfinite(time) or time < 0 for time in times) or any(
        current <= previous for previous, current in zip(times, times[1:])
    ):
        raise ValueError("OCR frame times must be finite, nonnegative, and strictly increasing")
    if interval is None:
        interval = median(current - previous for previous, current in zip(times, times[1:])) if len(times) > 1 else 0.5
    if not math.isfinite(interval) or interval <= 0:
        raise ValueError("sample interval must be finite and positive")
    if duration is not None and (not math.isfinite(duration) or duration <= 0):
        raise ValueError("video duration must be finite and positive")

    actual_times = [float(frame.get("actualTime", time)) for frame, time in zip(frames, times)]
    if not all(math.isfinite(time) for time in actual_times):
        raise ValueError("decoded video frame times must be finite")
    observations = []
    for frame in frames:
        detected = [Detection.from_record(record) for record in frame["detections"]]
        observations.append([line for line in detected if line.key])
    tracks = connect_detections(times, observations, interval)
    static = find_static_text(tracks, times, interval, coverage_duration if coverage_duration is not None else duration)
    result = {"sample_interval": interval, "frames": len(frames), "cues": [], "review": []}
    if duration is not None:
        result["duration"] = duration
    for index, track in enumerate(tracks):
        cue = track_result(track, times, actual_times, interval, duration)
        if cue["end"] <= cue["start"]:
            continue
        if index in static:
            cue["reason"] = "possible_static_overlay"
        elif cue["samples"] < min_hits:
            cue["reason"] = "insufficient_samples"
        elif cue["confidence"] < min_confidence:
            cue["reason"] = "low_ocr_confidence"
        destination = "review" if "reason" in cue else "cues"
        result[destination].append(cue)
    for name in ("cues", "review"):
        result[name].sort(key=lambda cue: (cue["start"], cue["bounds"]["y"], cue["bounds"]["x"], cue["text"]))
    return result


def srt_time(milliseconds):
    seconds, remainder = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{remainder:03}"


def reading_order(cue):
    bounds = cue.get("bounds", {})
    return bounds.get("y", 0), bounds.get("x", 0)


def write_srt(cues, path):
    starts = defaultdict(list)
    ends = defaultdict(list)
    for index, cue in enumerate(cues):
        start, end = round(cue["start"] * 1000), round(cue["end"] * 1000)
        if end <= start:
            continue
        starts[start].append((index, cue))
        ends[end].append(index)

    # SRT players vary in how they handle overlap. Put simultaneously visible lines in the same block.
    active = {}
    blocks = []
    previous = None
    for time in sorted(starts.keys() | ends.keys()):
        if active:
            ordered = sorted(active.values(), key=reading_order)
            text = "\n".join(dict.fromkeys(cue["text"] for cue in ordered))
            if blocks and blocks[-1][1] == previous and blocks[-1][2] == text:
                blocks[-1] = (blocks[-1][0], time, text)
            else:
                blocks.append((previous, time, text))
        for index in ends.get(time, ()):
            del active[index]
        active.update(starts.get(time, ()))
        previous = time

    with Path(path).open("w", encoding="utf-8") as output:
        for number, (start, end, text) in enumerate(blocks, start=1):
            output.write(f"{number}\n{srt_time(start)} --> {srt_time(end)}\n{text}\n\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scan", type=Path, help="OCR scanner JSONL output")
    parser.add_argument("--srt", type=Path, required=True, help="write timed SRT")
    parser.add_argument("--json", type=Path, required=True, help="write cue evidence and review JSON")
    parser.add_argument("--min-hits", type=int, default=2, help="minimum OCR samples per cue (default: 2)")
    parser.add_argument("--min-confidence", type=float, default=0.45, help="minimum average OCR confidence (default: 0.45)")
    args = parser.parse_args()
    if len({path.resolve() for path in (args.scan, args.srt, args.json)}) != 3:
        parser.error("scan, SRT, and JSON must use distinct paths")
    try:
        frames, metadata = load_frames(args.scan)
        if not frames:
            raise ValueError("no sampled frames in the OCR scan")
        result = build_tracks(
            frames,
            interval=1 / float(metadata["fps"]) if "fps" in metadata else None,
            duration=float(metadata["duration"]) if "duration" in metadata else None,
            min_hits=args.min_hits,
            min_confidence=args.min_confidence,
        )
        write_srt(result["cues"], args.srt)
        args.json.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError) as error:
        print(f"hard_subtitle_tracks: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

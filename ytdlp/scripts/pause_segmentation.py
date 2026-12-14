#!/usr/bin/env python3
"""Pause-aware segmentation for transcripts (ytdlp skill, Linux copy).

Why this exists (2026-12-01, user rule): subtitle/transcript segmentation must
follow pauses in the speech. Two utterances separated by a pause must NOT be
merged into one segment, and the time gap must survive in the output (SRT cue
ends at the last spoken word, not at the next cue's start; transcript text keeps
the break). The old "<2 s gap = same segment" merge rule is wrong and is
superseded by this script.

How pauses are detected -- in order of preference, no new installs needed:

1. ASR word timestamps (primary). faster-whisper already runs with
   word_timestamps=True (see hard_subtitle_audio.py: _transcribe_faster_whisper
   returns segments[].words[] with start/end/text). The gap between consecutive
   words is a direct measurement of speech silence: it is immune to background
   music/noise that fools energy thresholds.
   - gap >= 0.8 s  -> hard break: new segment / new SRT cue, new sentence.
   - 0.3 s <= gap < 0.8 s -> short pause: keep in the same segment, but record
     it (pauses list) and do NOT extend the SRT cue end across it; in readable
     text it becomes a comma / line break, never a merge.
   - gap < 0.3 s -> normal word spacing, ignore.
2. faster-whisper VAD (already on: vad_filter=True in the same call).
   Non-speech intervals reported by the VAD are a second source of pause
   boundaries; use them to cross-check word-gap breaks, not to override them.
3. ffmpeg silencedetect (fallback, no word timestamps available, e.g. a
   transcript imported from elsewhere). Needs only ffmpeg, which is already
   required by the skill:
   ffmpeg -i audio-16k.wav -af silencedetect=noise=-40dB:d=0.5 -f null -
   Silence >= 0.5 s at -40 dB is treated like a word gap of the same length.
   Tune noise to -35 dB in noisy outdoor audio, -45 dB in quiet rooms.
   This method can be fooled by music / wind, so it is a fallback only.
4. Hard-subtitle cue gaps (auxiliary only). The gap between OCR cues confirms
   a pause in the dialogue, but it cannot prove one on its own (a caption can
   linger or lag the speech).

Thresholds are defaults; pass --hard / --short to override. A pause is a
boundary, never a reason to invent text: if words on either side are
uncertain, mark them instead of bridging the gap.

Usage:
  python3 pause_segmentation.py review.json [--wav audio-16k.wav]
      --out pauses.json [--hard 0.8] [--short 0.3]
IMPORTANT: run on the RAW ASR transcript (review.json, with word timestamps)
BEFORE cues are merged into segments. The merged transcript.json has already
lost word timestamps, so no pauses can be found from it.
Input transcript.json: {"segments": [{"start","end","speaker","mode","text",
"cues":[{"start","end","text","words":[{"start","end","text"}]}]}]}
or the raw faster-whisper shape {"transcript":[{"start","end","text","words":[...]}]}.
Output pauses.json: {"pauses": [...], "segments": [re-segmented segments]}.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HARD_DEFAULT = 0.8
SHORT_DEFAULT = 0.3


def flatten_words(data):
    """Return a time-ordered list of words: start/end/text/seg."""
    words = []
    segments = data.get("segments") or data.get("transcript") or []
    for i, seg in enumerate(segments):
        seg_words = seg.get("words")
        if not seg_words:
            for cue in seg.get("cues", []):
                seg_words = (seg_words or []) + cue.get("words", [])
        for w in seg_words or []:
            words.append({"start": float(w["start"]), "end": float(w["end"]),
                          "text": w.get("text", w.get("word", "")).strip(),
                          "seg": i})
    words.sort(key=lambda w: w["start"])
    return words


def find_pauses(words, hard=HARD_DEFAULT, short=SHORT_DEFAULT):
    """Inter-word gaps -> pause list."""
    pauses = []
    for prev, cur in zip(words, words[1:]):
        gap = cur["start"] - prev["end"]
        if gap >= hard:
            kind = "hard"
        elif gap >= short:
            kind = "short"
        else:
            continue
        pauses.append({"start": round(prev["end"], 3), "end": round(cur["start"], 3),
                       "duration": round(gap, 3), "kind": kind,
                       "before": prev["text"], "after": cur["text"]})
    return pauses


def silencedetect_pauses(wav, noise=-40, min_dur=0.5):
    """ffmpeg silencedetect fallback. Returns pause dicts."""
    cmd = ["ffmpeg", "-i", str(wav), "-af",
           "silencedetect=noise=%ddB:d=%s" % (noise, min_dur), "-f", "null", "-"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    text = proc.stderr
    starts = [float(m) for m in re.findall(r"silence_start: ([\d.]+)", text)]
    ends = [float(m) for m in re.findall(r"silence_end: ([\d.]+)", text)]
    pauses = []
    for s, e in zip(starts, ends):
        dur = e - s
        if dur < min_dur:
            continue
        pauses.append({"start": round(s, 3), "end": round(e, 3),
                       "duration": round(dur, 3),
                       "kind": "hard" if dur >= HARD_DEFAULT else "short",
                       "before": "", "after": "", "source": "silencedetect"})
    return pauses


def resegment(data, pauses, hard=HARD_DEFAULT):
    """Split segments at hard pauses; attach short pauses to their segment.

    A hard pause always starts a new segment, even if speaker and mode are
    unchanged. A segment's end is the last word's end, never the next
    segment's start -- the time gap is preserved, not padded over.
    """
    segments = data.get("segments") or data.get("transcript") or []
    hard_times = sorted(p["start"] for p in pauses if p["kind"] == "hard")
    out = []
    for seg in segments:
        seg_words = seg.get("words") or [
            w for cue in seg.get("cues", []) for w in cue.get("words", [])]
        if not seg_words:
            out.append(dict(seg))
            continue
        chunks, cur = [], []
        for w in sorted(seg_words, key=lambda x: x["start"]):
            if cur and any(cur[-1]["end"] <= t <= float(w["start"])
                           for t in hard_times):
                chunks.append(cur)
                cur = []
            cur.append(w)
        if cur:
            chunks.append(cur)
        for j, chunk in enumerate(chunks):
            row = dict(seg)
            row["start"] = float(chunk[0]["start"])
            row["end"] = float(chunk[-1]["end"])
            row["text"] = "".join(w.get("text", w.get("word", "")) for w in chunk).strip()
            row["words"] = [{"start": float(w["start"]), "end": float(w["end"]),
                             "text": w.get("text", w.get("word", ""))}
                            for w in chunk]
            row["pauses"] = [p for p in pauses
                             if row["start"] <= p["start"] < row["end"]]
            if j:
                row["split_by_pause"] = True
            out.append(row)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Pause-aware segmentation")
    ap.add_argument("transcript", help="transcript.json (segments with words)")
    ap.add_argument("--wav", help="16 kHz mono WAV, for silencedetect fallback")
    ap.add_argument("--out", default="pauses.json")
    ap.add_argument("--hard", type=float, default=HARD_DEFAULT)
    ap.add_argument("--short", type=float, default=SHORT_DEFAULT)
    args = ap.parse_args(argv)
    data = json.loads(Path(args.transcript).read_text(encoding="utf-8"))
    words = flatten_words(data)
    pauses = find_pauses(words, hard=args.hard, short=args.short)
    source = "word_timestamps"
    if not words and args.wav:
        pauses = silencedetect_pauses(args.wav)
        source = "silencedetect"
    segments = resegment(data, pauses, hard=args.hard) if words else None
    result = {"pause_source": source, "hard_threshold": args.hard,
              "short_threshold": args.short,
              "pause_count": len(pauses),
              "hard_count": sum(1 for p in pauses if p["kind"] == "hard"),
              "short_count": sum(1 for p in pauses if p["kind"] == "short"),
              "pauses": pauses, "segments": segments}
    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2),
                              encoding="utf-8")
    print("%d pauses (%d hard, %d short) from %s; %d segments -> %s"
          % (len(pauses), result["hard_count"], result["short_count"], source,
             len(segments) if segments is not None else 0, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())

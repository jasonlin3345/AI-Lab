# Hard subtitle and audio workflow

> **Linux 适配（本机 VM 副本，2026-12-01；Mac 原版未改动）**
> - OCR：`hard_subtitles.py` 在有 Swift 时用 `hard_subtitle_ocr.swift`（Vision），无 Swift 时自动用
>   `scripts/hard_subtitle_ocr_linux.py`，同一 CLI、同一 JSONL 输出。引擎为 RapidOCR（中英，本地），
>   若 RapidOCR 不可用则兜底 Tesseract（需 `tesseract-ocr` + `chi-sim` / `chi-tra` / `eng`）。
>   帧提取用 ffmpeg。调用时用 venv 的 Python：`~/workspace/.venv-ytdlp/bin/python "$SKILL_DIR/scripts/hard_subtitles.py" …`
> - 转写：无 OpenWhispr 时 `hard_subtitle_audio.py` 改用 faster-whisper（CPU，`int8`），
>   模型大小由 `YTDLP_WHISPER_MODEL_SIZE` 控制（默认 `base`），首次运行下载模型到 `~/.cache/huggingface`。
> - 说话人分离：Linux 版已装好（2026-12-01，sherpa-onnx v2.0.3，`~/workspace/.sherpa-onnx`），
>   声纹模型是中文 `3dspeaker_speech_eres2net_base_sv_zh-cn`。一劳永逸：代码默认就认该路径，
>   不设 `YTDLP_SHERPA_BIN_DIR` 也行；`~/.bashrc` / `~/.profile` 里也写了；或直接用
>   `run-hard-subtitles.sh` 一键跑。代码兼容 v1/v2 二进制名，声纹模型优先中文。
>   若未设该变量，`review.json` 里 `diarization_status` 为 `unavailable`，
>   `speakers.srt` / `audio-speakers.srt` 不生成，不要把缺失当成“只有一个人说话”。
> - apt 装 Tesseract 曾卡在 `apt-get update`（2026-12-01），已放弃该路线；RapidOCR 已够用。
> - 验证（2026-12-01 16:19，用户确认后重跑通过）：14.31 秒小猫毯子视频全流程通过，
>   OCR 的 `hard.srt` 6 条全对，faster-whisper（base）`asr_status: ok`；修过 PyAV 19
>   `metadata_errors` 报错（改 wave 读数组）和词级键 `word`→`text` 两个坑。
>   已知降级：说话人分离不可用；base 模型在卖萌配音上会听错 3 处，以 OCR 为准，
>   `review.json` 按规则标 mismatch / near_match。

Set `SKILL_DIR` to the absolute directory containing `SKILL.md`. This workflow runs on a local video. If the source is a URL and no video is present, use yt-dlp to get the requested item with audio. Prefer a native-resolution copy. For a local file, `ffprobe -v error -select_streams s -show_streams "$VIDEO"` checks for embedded subtitle tracks. A bitmap subtitle track can be rendered for OCR when needed.

## Logic-first correction (mark suspicious words, OCR last) — 2026-12-01

When no usable subtitle file exists (even with hard subtitles), use the audio-first process: transcribe the full audio first, then correct in this order. **Do not run full-duration OCR first**; full OCR is a last resort.

1. **Establish dialogue logic first, segment by segment**: what is being talked about (topic), who is speaking to whom, what the speaker is trying to do (intent) — including commentary vs dialogue switches. Commentary is always the host; its boundaries are topic jumps (e.g. an explicit break-out phrase like “我们分析一下那个情况”).
2. **Then mark suspicious words**: a sentence that makes no sense in context is suspicious. Checks: verbs/nouns/adjectives that don't fit the topic, contradictions with the previous/next turn, numbers/names clashing with context, speaker assignments that break question/answer turn-taking. The most common cause is homophone mishearing. Example: at 01:04 ASR “阿布 我博士我不是半卡的” is meaningless as an answer to the woman's suspicion, while the homophone “啊不 我不是我不是办卡的” fits the 办卡/推销 topic and the denial intent — so mark 阿布/博士/半卡 suspicious and correct by logic.
3. **Suspicious-word check — phonetics first, semantics second (optimized 2026-12-01)**: a transcription error is first a **pronunciation** problem; a replacement candidate must pass the phonetic test before semantics is considered.
   - **Phonetics first**: compare the pinyin initials (声母) and finals (韵母), and tones, of the original and the candidate. Only homophone or near-homophone confusion (same/close initials/finals, e.g. “阿布，我博士” vs “啊不，我不是”) may be corrected as a mishearing. If the pronunciations clearly mismatch, the candidate **must not** be substituted as a near-homophone correction — e.g. “建模” (jiàn mó) vs “颜值” (yán zhí) share neither initial nor final and must never be swapped on semantic similarity alone.
   - **Verify semantic / hot-word / slang candidates online first**: if a candidate is proposed on semantic, hot-word, or流行-usage grounds rather than phonetics, verify via web search that the usage really exists and what context it applies to, then decide whether to keep the original or replace. Example: in Chinese internet usage “建模” can mean a 3D model or teasingly refer to someone's looks (“这么厉害的建模” usually means high颜值) and ordinary users understand it — once verified, keep the original “建模” at 01:48.44 instead of changing it to “颜值”. No verified basis, no replacement.
   - **Correct by logic until the context reads coherently — that counts as done**: review word by word (verbs, nouns, adjectives, numbers, names), record the reasoning and confidence (高/中/低) for each correction; low-confidence guesses go on the review list too.
4. **Second verification pass for already-applied corrections**: re-check every replacement already made, stating three grounds for each — phonetic similarity (高/中/低, with pinyin), context semantics, and web-usage evidence (required for semantic/slang candidates). Revert any replacement that fails, and mark it “恢复原文” with the reason in the correction table.
5. **OCR only for what logic cannot decide**: put only those points on an OCR review list and probe just those timestamps (`--probe-at`); do not re-run full OCR for them. If neither logic nor OCR can decide, keep the 【待OCR】/【待确认】 marker — never invent wording.
5. **Speaker attribution by the same logic**: resolve unconfirmed speakers from question/answer pairing, turn-taking, and mode (commentary = host); keep 【未确认】 only where logic genuinely cannot decide, with the reasoning recorded.

Validated 2026-12-01 on a 31-minute Douyin video: 221 segments, 112 with suspicious words, 212 entries, 188 word-level replacements by logic; 35 of 36 unconfirmed speakers resolved by logic; 20 points left for OCR.

## Pause-aware segmentation — 2026-12-01

Segmentation follows **pauses in the speech**. Never merge utterances across a pause into one segment, and preserve the time gap: an SRT cue ends at its last spoken word, never at the next cue's start; readable text keeps the break. The old “merge cues with <2 s gap” rule is superseded and must not be used.

**How to detect pauses (in reliability order, no new installs):**

1. **ASR word timestamps (primary)**. faster-whisper already runs with `word_timestamps=True`; `hard_subtitle_audio.py` returns `words[]` (start/end/text) per segment. The gap between consecutive words directly measures silence and is immune to music/wind. Thresholds: gap ≥ 0.8 s = **hard pause** (split segment, new SRT cue, new sentence); 0.3–0.8 s = **short pause** (may stay in the same segment, but record it, never extend the SRT end across it, show it as a comma/line break in text); < 0.3 s = normal word spacing.
2. **faster-whisper VAD (`vad_filter=True`, already on)** as a cross-check; it does not override word timestamps.
3. **ffmpeg silencedetect (fallback only)**, when word timestamps are unavailable: `ffmpeg -i audio-16k.wav -af silencedetect=noise=-40dB:d=0.5 -f null -`; silence ≥ 0.5 s counts like a word gap of the same length; use -35 dB outdoors, -45 dB in quiet rooms. Music/wind can fool it.
4. **Hard-subtitle cue gaps (auxiliary only)** — they corroborate a pause but cannot prove one (captions linger or lag).

**Implementation**: `scripts/pause_segmentation.py`. Run it on the raw ASR transcript (`review.json`, which keeps word timestamps) **before merging cues into segments** — the merged `transcript.json` has already lost word timestamps and cannot yield pauses. Usage: `python3 scripts/pause_segmentation.py review.json --out pauses.json`. It outputs the pause list and segments split at hard pauses, each segment ending at its last word's end. Validated 2026-12-01 on the 31-minute Douyin video's raw transcript: 122 pauses found (48 hard, 74 short), longest 4.08 s.

## Probe for hard captions

```bash
python3 "$SKILL_DIR/scripts/hard_subtitles.py" "$VIDEO" --probe --out-dir "$OUTPUT_DIR"
```

1. Use 3 fps and the whole image per frame. Divide the video timeline into eight equal parts and check the six seconds centered on each midpoint. At 48 seconds or less, sample the whole clip. A one-hour video gives 48 seconds and 144 planned frames. `probe.json` records the exact sampled windows, frame count, and OCR candidates. The probe skips audio transcription and produces no SRT.
2. Inspect source frames and listen to short excerpts at the sampled times where needed. Look for changing dialogue text that follows the speech, including captions that move between cuts. Treat a logo, title card, name tag, sign, or unrelated graphics as separate evidence. For a presence check, stop once one clear, time-stamped example establishes that at least some dialogue has hard captions. Leave uncertain candidates open for review.
3. If presence is unresolved, run at most one targeted follow-up when fewer than three sampled windows contain clear dialogue or when the text could be dialogue or overlays. Keep the follow-up to four six-second windows. Prioritize user-specified sections, chapter timestamps with dialogue, or passages with audible speech. Include gaps between the original windows where practical. Use `--probe-at SECONDS` once per center along with `--probe`. For example, `--probe --probe-at 480 --probe-at 1720` checks around 08:00 and 28:40, replacing the distributed windows for that run. Keep both probe reports. For brief or hard-to-read captions, `--fps 6` increases sampling within the selected windows.
4. Stop after the first pass and, if needed, the targeted pass. Report hard captions observed with example timestamps if confirmed. For a long video, report no hard captions observed in sampled dialogue only after inspecting at least three distinct windows containing clear dialogue and resolving questionable text. Otherwise report insufficient evidence. For a short clip scanned across its duration, inspect its available dialogue. Report the sampled windows in each case. Continue with full-duration OCR when the requested output is a complete hard-subtitle track or full audio–caption comparison. For a transcript when the samples show no usable captions, use `--audio-only` and note that the visual check was sampled.

## Extract and cross-check subtitles

```bash
python3 "$SKILL_DIR/scripts/hard_subtitles.py" "$VIDEO" --out-dir "$OUTPUT_DIR"
```

The Python 3.10+ command writes to a fresh subdirectory and prints its path. OCR uses macOS Swift and Apple Vision. Audio uses ffmpeg and the locally installed Apple Silicon OpenWhispr binaries and cached model, when available. It uses independent Whisper transcription and Sherpa speaker separation. Processing stays on this computer, with no model installation or cloud fallback triggered by the script. `YTDLP_OPENWHISPR_BIN_DIR` and `YTDLP_WHISPER_MODEL` can point to existing local dependencies.

- The scan starts at 3 fps over the whole image, using simplified Chinese, traditional Chinese, and English. Use `--fps 6` if short captions are being missed, `--ocr-languages zh-Hans` or another supported locale list to narrow the OCR languages, and `--ocr-only` for picture evidence alone. Higher sampling costs more time, and SRT boundaries remain approximate. If the source cannot be decoded by AVFoundation, use an ffmpeg H.264/AAC MP4 copy and run on that copy for both picture and sound.
- Audio defaults to the first audio stream. For sources with multiple dubs or commentary, list audio streams with `ffprobe -v error -select_streams a -show_streams "$VIDEO"`. Use `--audio-stream N` with the selected stream's zero-based position among audio streams and `--asr-language zh` or another spoken language where known.
- `hard.srt` contains the selected OCR cues. Verify that they represent dialogue. If OCR finds only overlays or signage, fall back to `audio.srt`. With usable diarization, `speakers.srt` adds speaker IDs to OCR cues with sufficient text and audio-turn evidence, and `audio-speakers.srt` labels the separate audio transcript using turn coverage. Both mark uncertain cues `【未确认】`. `review.json` keeps the grouped OCR cues, independent ASR, source times, OCR coordinates, possible overlays and single-frame hits, speaker candidates, and per-speaker review timestamps.
- With a usable separate subtitle track and a request for speaker attribution, use `--audio-only` to obtain independent ASR and speaker turns. Preserve the selected track's text. Map its timed cues to `turns` in `review.json` while checking against the independent audio transcript. If two voices cover substantial parts of the cue or the text and timing disagree, mark it for source review.
- In `review.json`, `match` means the normalized text matched. `near_match`, `short_match`, `partial_match`, `mismatch`, and `no_audio_match` describe weaker or conflicting evidence. Text similarity is not a guarantee of accuracy. Check in particular numbers, names, negation, and traditional/simplified variants. Recheck where subtitle timing drifts, caption text paraphrases speech, music interferes, people overlap, or a caption seems to come from another shot. Use the raw cues and review candidates to recover missed dialogue or remove overlays only after inspecting the source.
- `estimated_clusters` is the number of speaker IDs the model produced. It can split one person or merge several. Read or listen to multiple source intervals from `review_samples`, preferring those with no detected overlap. Use visual context, explicit name labels, or reviewed voice evidence to confirm attribution. Use `--expected-speakers N` only with independent evidence. Supplying the count does not verify assignments.
- To apply reviewed labels for this video, use `--speaker-labels labels.json`, for example `{"SPEAKER_01":{"label":"男声 A","voice":"male"},"SPEAKER_02":{"label":"女声 A","voice":"female"}}`. The report counts reviewed voice types by cluster and keeps unreviewed ones as `unknown`. These labels describe perceived voices. The count of actual people needs additional source evidence, including a check that each cluster corresponds to one distinct person. IDs are local to the analysis run, so recheck them if the source or speaker settings change.

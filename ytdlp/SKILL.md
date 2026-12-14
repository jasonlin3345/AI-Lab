---
name: ytdlp
description: >
  Download, search, extract transcripts, and manage media with yt-dlp.
  Use when the user asks to download video/audio, get subtitles/transcripts,
  search YouTube, extract metadata, or work with media from supported sites.
  Also handles burned-in captions (硬字幕), audio cross-checks, and speaker labels.
triggers:
  - yt-dlp
  - youtube-dl
  - download video
  - download audio
  - video transcript
  - extract audio
  - search youtube
  - youtube search
  - get subtitles
  - get captions
  - download from youtube
  - video metadata
  - 硬字幕
  - 字幕与音频核对
requires:
  bins:
    - yt-dlp
---

# yt-dlp

> **Linux 适配（本机 VM 副本，2026-12-01）**：Mac 原版 `/Users/miki/.agents/skills/ytdlp` 未改动，
> 改的是这台 Linux 机器上的副本。macOS 依赖的替换：Swift + Vision OCR → `scripts/hard_subtitle_ocr_linux.py`
>（RapidOCR，Tesseract 兜底）；OpenWhispr 转写 → faster-whisper（`YTDLP_WHISPER_MODEL_SIZE`，默认 `base`）；
> Sherpa 说话人分离 → Linux 版已装好（2026-12-01，v2.0.3，中文模型）：`~/workspace/.sherpa-onnx`，
> 声纹模型是中文 `3dspeaker_speech_eres2net_base_sv_zh-cn`，不是英文版。一劳永逸：
> 代码默认就认该路径，不设 `YTDLP_SHERPA_BIN_DIR` 也能找到；`~/.bashrc` / `~/.profile`
> 里也写了该变量和 `~/.local/bin` 的 PATH；另有 `run-hard-subtitles.sh` 一键脚本，
> 直接拿它跑，不用记 venv 路径。代码已兼容 v1/v2 两个二进制名，
> 声纹模型优先中文，找不到再退回英文。
> 要求：`ffmpeg`、`~/workspace/.venv-ytdlp/bin/yt-dlp`（2026.11.23，已链到 `~/.local/bin/yt-dlp`）、
> venv 里的 `rapidocr-onnxruntime` 和 `faster-whisper`；硬字幕流程用 venv 的 Python 跑
> `scripts/hard_subtitles.py`。apt 装 Tesseract 曾卡在 `apt-get update`，已放弃，RapidOCR 已够用。
> 验证状态（2026-12-01 16:19，用户说“继续”后重跑通过）：在小猫毯子视频（14.31 秒）上跑完
> `hard_subtitles.py` 全流程，OCR 的 `hard.srt` 6 条全对（含“不准录啦！”），faster-whisper（base）
> 的 `audio.srt` 也生成了，`asr_status: ok`。修过两个 Linux 坑：PyAV 19 去掉了 `metadata_errors`
> 参数，faster-whisper 传路径会报 TypeError，现改成 wave 读成 float32 数组再传；faster-whisper 的
> 词级时间戳键是 `word`，下游要的是 `text`，已归一化。说话人分离已补上（2026-12-01 16:25）：
> 同一视频重跑，`diarization_status: ok`，`estimated_clusters: 1`（这条视频只有一个配音，正确），
> `speakers.srt` 已生成；其中 2 条标为 SPEAKER_01，4 条因音频时间对不上标为【未确认】，是 skill
> 原有的保守规则，不是故障。base 模型在卖萌配音上会听错 3 处（“别藏着啦给我嘛”→
> “别弄着了”、“杰作”→“节奏”、“尿出了个猫猫头”→“要出个妈妈头”），`review.json` 已按 skill
> 规则标为 mismatch / near_match，以 OCR 为准。

yt-dlp is a command-line audio/video downloader supporting thousands of sites. On this Linux machine it is installed in `~/workspace/.venv-ytdlp` (2026.11.23), linked at `~/.local/bin/yt-dlp`; on the Mac it was pre-installed.

## Search

yt-dlp supports search prefixes as URLs. The number after the prefix controls result count:

```bash
yt-dlp "ytsearch5:rust programming"
yt-dlp "ytsearch1:exact title here"
yt-dlp "ytsearch10:cooking tutorial"
```

Available search prefixes (site-specific):
- `ytsearchN:` — YouTube
- `ytsearchdateN:` — YouTube sorted by date
- `ytkesN:` — YouTube Kids
- `gvsearchN:` — Google Video

Replace `N` with result count. Omit `N` for a single result.

List search results without downloading:

```bash
yt-dlp --flat-playlist --print "%(id)s %(title)s" "ytsearch10:query"
```

Set a default search prefix for bare queries:

```bash
yt-dlp --default-search "ytsearch5:" "rust programming"
```

Limitations: Search prefixes only work for sites that implement search extractors. Most sites require direct URLs. For advanced URL-based filtering, see `--match-filters` in `yt-dlp --help`.

## Transcripts / Subtitles

yt-dlp treats transcripts as subtitles. Auto-generated captions are available for many videos.

**List available subtitles:**

```bash
yt-dlp --list-subs URL
```

**Download manual subtitles (SRT):**

```bash
yt-dlp --write-subs --sub-langs en --convert-subs srt --skip-download URL
```

**Download auto-generated subtitles (SRT):**

```bash
yt-dlp --write-auto-subs --sub-langs en --convert-subs srt --skip-download URL
```

**Download subtitles with video:**

```bash
yt-dlp --write-subs --write-auto-subs --sub-langs "en,en.*" --convert-subs srt URL
```

**Common `--sub-langs` patterns:**

| Pattern | Meaning |
|---------|---------|
| `en` | English only |
| `en.*` | English and all variants (en-US, en-GB, etc.) |
| `"en,ja"` | English and Japanese |
| `"all"` | All available |
| `"all,-live_chat"` | All except live chat |
| `"en.*,-live_chat"` | English variants, excluding live chat |

`--convert-subs` supports: `srt`, `vtt`, `ass`, `lrc`. By default yt-dlp downloads in the native format (often vtt); always specify `--convert-subs srt` for plain text transcripts.

To embed subtitles in the video file: `--embed-subs` (works with mp4, webm, mkv).

### No usable caption track

- If the user asks for subtitles or a transcript, try a usable subtitle track in the requested language first. If no usable track is available, keep or download the **video**, then check for burned-in captions with full-frame OCR. An empty `--list-subs` result only describes the subtitle tracks yt-dlp can see. It says nothing about text rendered into the picture. If the user explicitly asks for burned-in captions, inspect the picture even when a separate track exists.
- Hard captions can appear anywhere and move between shots. Scan the full image in every sampled frame. For a presence check, or before choosing how to transcribe a long video, run the distributed probe in the linked workflow. Start with eight six-second windows centered in eight equal portions of the timeline. Check at most four additional dialogue windows if initial samples miss speech or leave the text unclear. Report the sampled times and say “no hard captions observed in the sampled dialogue” when that is the evidence. Use full-duration OCR when the deliverable requires complete hard subtitles or a full audio–caption comparison.
- When producing a transcript or verifying captions, transcribe the relevant audio independently and separate speakers. Compare the audio and OCR by timestamp, cue by cue. Preserve both readings on disagreement and mark the cue for review. When the samples show no usable visual captions and the user wants a transcript, use the audio-only transcript as a labeled fallback and describe the limits of the visual check. If a speaker-attributed transcript is requested, run speaker separation even when a separate caption track is available.
- Give distinct voices stable IDs. Report the estimated number of voice clusters and check uncertain turns against the source before claiming how many people spoke. For male/female voice counts or names, review multiple clear turns per speaker and use explicit source context where available. Mark uncertain labels and overlapping voices. Pitch, caption position, or a single sample alone is insufficient evidence.

For the macOS OCR, speaker separation, and audio comparison commands, read [Hard subtitle and audio workflow](references/hard-subtitles.md). On this Linux machine, `hard_subtitles.py` automatically uses `scripts/hard_subtitle_ocr_linux.py` (RapidOCR) when Swift is absent, and `hard_subtitle_audio.py` falls back to faster-whisper when OpenWhispr is absent; see the Linux section in that workflow doc.

### 逻辑优先校对（先标可疑词，后 OCR）——2026-12-01 用户定下的流程

> **完整手册必读**：校对的全部判据、八步流程、质检门与案例库在 [字幕清洗与可疑词校对手册](references/subtitle-proofreading.md)，做任何成稿校对前先读它并按它执行、按它的质检门交付。下面是摘要，手册与摘要冲突时以手册为准。
> **红线（2026-12-04 鲁大魔 v1 教训）**：只跑预设同音规则批量替换不叫校对完成——v1 237 条规则命中 235 条仍漏掉“爆苍→爆仓”等不成词组合，被用户指出后全量重校。宣称已校对的前提是逐段通读 + 过手册 §8 质检门。

无可用字幕文件时（即使有硬字幕），默认走**音频优先**流程：先整段音频转写，再按下面顺序校对。**不要先跑全程 OCR**，全程 OCR 只作为最后手段。

1. **先明确对话逻辑**：逐段弄清在聊什么（话题）、谁对谁说（说话人）、说话人想干什么（意图），包括点评与对话的切换——点评必为博主本人，边界是话题突变（例如“我们分析一下那个情况”这种明确跳出对话的标志）。
2. **再标可疑词**：一句话在上下文里没有逻辑，就是可疑。识别方法：动词/名词/形容词与话题不符、与前后句矛盾、数字/人名与上下文冲突、说话人归属破坏问答轮换；最常见的是同音误听。例：01:04 “阿布 我博士我不是半卡的”作为对女生质疑的回答毫无意义，同音的“啊不 我不是我不是办卡的”正好回应“办卡/推销”话题与否认意图，所以标“阿布/博士/半卡”为可疑并按逻辑修正。**（2026-12-04 补充信号）字词组合本身不成词、不成词组也是强可疑信号**，如“爆苍”“炒骨”根本不是中文词，结合语境与同音即可判“爆仓”“炒股”；完整可疑信号清单见手册 §2。
3. **可疑词校核——先读音，后语义（2026-12-01 优化）**：转写误判首先是**读音**问题，修正候选必须先过读音关，再谈语义。
   - **读音优先**：比较原文与候选词的拼音声母、韵母（及声调）。只有同音或近音混淆（声母/韵母相同或相近，如“阿布，我博士”与“啊不，我不是”）才可作为误听替换。读音明显不匹配的，**不许**当作近音误判替换——例：“建模”（jiàn mó）与“颜值”（yán zhí）声母韵母全不相同，绝不能因语义相近就把“建模”改成“颜值”。**（2026-12-04 语境例外，边界见手册 §3）**：读音关是硬门的前提是原文本身成词且用法成立；若原文不成词、且同段语境证据决定性地锁定唯一候选（如“对付协议”同段有保底/业绩达标/解约，锁定“对赌协议”），可改，但必须降为中-低置信并标注「语境决定、读音不完全对应」；语境也不决定的一律不改、进残留清单。
   - **语义/热词/流行语境候选先联网核验**：若候选替换是基于语义、热词或流行用法提出的（而不是读音），必须先联网核验该用法是否真实存在、适用语境是什么，再决定保留原文还是替换。例：中文互联网语境里“建模”可指 3D 建设模型，也可调侃颜值（如“这么厉害的建模”通常表示颜值高），普通用户能理解——核验属实后，01:48.44 的“建模”应**保留原文**，不要改成“颜值”。核验不到依据的，不许替换。
   - **先用逻辑纠正到上下文通顺即算达标**：按对话逻辑逐词修正（动词、名词、形容词、数字、名字都要审），修正时写清依据与置信度（高/中/低），低置信度的猜测也要进复核清单。
4. **已修改的可疑词要二次校验**：对所有已做的替换再复核一遍，每项都要说明三点判断依据——读音相似度（高/中/低，附拼音）、上下文语义、网络用法依据（语义/热词类候选必须有）。复核不通过的恢复原文，并在修正清单里标注“恢复原文”及原因。
5. **实在不行再选 OCR**：只有逻辑无法判定的点才列入 OCR 复核清单，抽帧复核那些时间点（`--probe-at`），不要为此重跑全程 OCR。逻辑定不了、OCR 也定不了的，保留【待OCR】/【待确认】标记，不要编造。
6. **说话人归属同样按逻辑推**：按问答成对、轮换、模式（点评必为博主）推理确认；推不出的才留【未确认】，并写清推理依据。
7. **交付前过质检门**：按手册 §8 逐项检查（段数/时间戳/说话人一致、改动原文逐字比对、已改词残留扫描为 0、不成词抽查），并按手册 §9 的交付物规范出文件、按 §7 给改动与残留的数字。粗口与口误不净化、不替说话人改（手册 §0、§5）。

### 停顿分段——2026-12-01 用户要求

字幕/转写分段**按停顿来**：注意说话中的停顿和文字间隔，不要把停顿两边的内容并成一段，时间间隔和断句要保留。旧的“间隔 <2 秒就并成一段”合并规则已作废。

**怎么识别停顿（按可靠程度排序，不用装新东西）：**

1. **ASR 词级时间戳（首选）**：faster-whisper 已开 `word_timestamps=True`，`hard_subtitle_audio.py` 返回的每段都有 `words[]`（start/end/text）。相邻词的间隔就是停顿的直接测量，不受背景音乐/风声干扰。阈值：间隔 ≥0.8 秒为**硬停顿**（必须断段、断句、换一条 SRT）；0.3–0.8 秒为**短停顿**（可留在同一段内，但要记录，SRT 结束时间不许跨过它，正文里用逗号/换行体现）；<0.3 秒为正常词间间隔。
2. **faster-whisper VAD（已开 `vad_filter=True`）**：非语音区间作为交叉验证，不单独推翻词级时间戳的结论。
3. **ffmpeg silencedetect（兜底）**：词级时间戳不可用时（例如外来转写）才用，`ffmpeg -i audio-16k.wav -af silencedetect=noise=-40dB:d=0.5 -f null -`，≥0.5 秒的静音按同等长度处理；户外嘈杂调到 -35dB，安静室内 -45dB。音乐/风声会骗过它，所以只是兜底。
4. **硬字幕 cue 间隔（仅辅助）**：OCR 字幕条之间的间隔能佐证停顿，但不能单独证明（字幕会滞留或滞后）。

**实现**：`scripts/pause_segmentation.py`，在原始 ASR 转写（含词级时间戳的 `review.json`）上跑，**必须在把 cue 合并成段之前跑**，合并后的 `transcript.json` 已丢掉词级时间戳，跑不出停顿。用法：`python3 scripts/pause_segmentation.py review.json --out pauses.json`，输出停顿清单与按硬停顿切分后的段；段的结束时间取最后一个词的结束时间，绝不延长到下一段开始。实测（2026-12-01，31 分钟旭哥视频原始转写）：检出 122 个停顿（48 硬、74 短），最长 4.08 秒。

## Download Patterns

**Best quality (default):**

```bash
yt-dlp URL
```

**Audio only (MP3):**

```bash
yt-dlp -x --audio-format mp3 URL
```

**Audio only (best quality, no conversion):**

```bash
yt-dlp -x URL
```

**Specific resolution cap:**

```bash
yt-dlp -S "+res:480" URL
```

**Format selection with `-f`:**

```bash
yt-dlp -f "bv*[height<=720]+ba/b[height<=720]" URL   # max 720p
yt-dlp -f "bv+ba/b" URL                                # best video+audio merged
yt-dlp -f "ba" URL                                      # best audio only
yt-dlp -f "22" URL                                      # specific format code (use -F to list)
```

**List available formats before choosing:**

```bash
yt-dlp -F URL
```

**Preset aliases (`-t`):**

```bash
yt-dlp -t mp3 URL     # download and convert to mp3
yt-dlp -t aac URL     # download and convert to aac
yt-dlp -t mp4 URL     # download best mp4
yt-dlp -t mkv URL     # download best mkv
```

## Info / Metadata Extraction

**Dump full JSON metadata:**

```bash
yt-dlp -j URL                  # one JSON object per video
yt-dlp -J URL                  # single JSON for playlist URL
```

**Print specific fields:**

```bash
yt-dlp -O "title" URL                                    # video title
yt-dlp -O "%(id)s %(title)s %(duration)s" URL        # multiple fields on one line
yt-dlp -O "%(title)s [%(id)s] %(duration)ss" URL      # formatted template
```

**Simulate (no download):**

```bash
yt-dlp --simulate URL
```

**Extract JSON without downloading (combine with -j):**

```bash
yt-dlp -j --no-simulate URL     # download + dump JSON
yt-dlp -j --simulate URL        # dump JSON only, no download
```

Common output template fields: `id`, `title`, `duration`, `description`, `uploader`, `upload_date`, `view_count`, `like_count`, `channel`, `categories`, `tags`, `ext`, `format_id`, `height`, `width`, `fps`, `vcodec`, `acodec`, `abr`, `vbr`.

## Playlist Control

```bash
yt-dlp --no-playlist URL        # skip playlist, download video only
yt-dlp --yes-playlist URL       # download playlist, even if video URL given
yt-dlp -I 1:5 URL               # download items 1-5 from playlist
yt-dlp -I 2,5,8 URL             # download items 2, 5, 8
yt-dlp --flat-playlist URL      # list playlist entries without downloading
yt-dlp --max-downloads 3 URL    # stop after 3 downloads
```

## Quick Flag Reference

| Flag | Purpose |
|------|---------|
| `-o TEMPLATE` | Output filename template, e.g. `-o "%(title)s.%(ext)s"` |
| `-P PATH` | Output directory path |
| `--cookies FILE` | Use Netscape cookie file for auth |
| `--cookies-from-browser BROWSER` | Extract cookies from browser |
| `--proxy URL` | HTTP/HTTPS/SOCKS proxy |
| `--restrict-filenames` | ASCII-only filenames |
| `-i` | Ignore errors, continue with next video |
| `-N N` | Concurrent fragment downloads (default: 1) |
| `-r RATE` | Limit download rate, e.g. `50K`, `4.2M` |
| `--dateafter DATE` | Only videos after date, e.g. `20240101` |
| `--datebefore DATE` | Only videos before date |
| `--match-filters FILTER` | Filter videos by metadata |
| `--download-archive FILE` | Skip already-downloaded videos |
| `--embed-thumbnail` | Embed thumbnail as cover art |
| `--embed-metadata` | Embed metadata tags |
| `--add-chapters` | Embed chapter markers |
| `--split-chapters` | Split video into files per chapter |
| `--download-sections REGEX` | Download specific time range or chapter |
| `--exec CMD` | Run command after download |
| `-w` | No overwrites |
| `-c` | Resume partially downloaded files (default) |

## Other Capabilities

yt-dlp supports many more features. For full reference, run `yt-dlp --help` or `man yt-dlp`.

- **Chapter-based download:** `--download-sections "*10:30-inf"`, `--download-sections "intro"`
- **Split by chapters:** `--split-chapters`
- **Post-processing:** `--embed-subs`, `--embed-thumbnail`, `--embed-metadata`, `--add-chapters`
- **Cookies from browser:** `--cookies-from-browser chrome`
- **Batch download:** `-a urls.txt`
- **Live streams:** `--live-from-start` (YouTube, Twitch)
- **Output templates:** See `man yt-dlp` OUTPUT TEMPLATE section for `%(field)s` syntax
- **Format sort:** `-S` for preference-based format selection (see `man yt-dlp` SORTING FORMATS)
- **Match filters:** `--match-filters` for metadata-based filtering
- **External downloaders:** `--downloader aria2c`
- **Authentication:** `--username`, `--password`, `--netrc`
- **Geo restriction:** `--geo-verification-proxy`, `--xff`

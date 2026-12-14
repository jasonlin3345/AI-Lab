# yt-dlp Skill

A skill for [yt-dlp](https://github.com/yt-dlp/yt-dlp) — command-line audio/video downloader.

Covers search, transcripts/subtitles, download patterns, metadata extraction, playlist control, and key flags.

## Installation

### For opencode / agents that read from `~/.agents/skills/`

```bash
ln -s "$(pwd)" ~/.agents/skills/ytdlp
```

### For Claude Code / agents that read from `~/.claude/skills/`

```bash
ln -s "$(pwd)" ~/.claude/skills/ytdlp
```

## Uninstall

Remove the symlink:

```bash
rm ~/.agents/skills/ytdlp    # or ~/.claude/skills/ytdlp
```

## Structure

- `SKILL.md` — The skill definition. Single file, no external references needed.

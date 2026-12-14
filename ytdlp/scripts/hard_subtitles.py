"""Extract local hard captions and compare each cue with independent audio evidence."""

import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict
from difflib import SequenceMatcher
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import wave

from hard_subtitle_audio import analyze_audio
from hard_subtitle_tracks import build_tracks, load_frames, write_srt


def text_key(text):
    return ''.join(char for char in unicodedata.normalize('NFKC', text).casefold()
                   if char.isalnum() or unicodedata.category(char).startswith('M'))


def overlap(start, end, other_start, other_end):
    return max(0, min(end, other_end) - max(start, other_start))


def merged_duration(intervals):
    total = 0
    previous_end = -math.inf
    for start, end in sorted(intervals):
        total += max(0, end - max(start, previous_end))
        previous_end = max(previous_end, end)
    return total


class Transcript:
    def __init__(self, segments):
        self.segments = self.index(segments)
        self.words = self.index(word for segment in segments for word in segment.get('words', []))

    @staticmethod
    def index(entries):
        rows = sorted(entries, key=lambda row: row['start'])
        starts = [row['start'] for row in rows]
        max_length = max((row['end'] - row['start'] for row in rows), default=0)
        return rows, starts, max_length

    @staticmethod
    def near(index, start, end):
        rows, starts, max_length = index
        left = bisect_left(starts, start - max_length)
        right = bisect_right(starts, end)
        return [row for row in rows[left:right] if row['end'] > start]

    def compare(self, cue):
        target = text_key(cue['text'])
        start, end = cue['start'], cue['end']
        if not target:
            return {'status': 'no_comparable_text'}

        segments = self.near(self.segments, start - 0.45, end + 0.45)
        words = self.near(self.words, start - 0.45, end + 0.45)
        best = None
        best_rank = None
        tier = {'match': 4, 'short_match': 3, 'near_match': 2, 'partial_match': 1, 'mismatch': 0}

        def add_candidate(text, candidate_start, candidate_end, source):
            nonlocal best, best_rank
            key = text_key(text)
            common = overlap(start, end, candidate_start, candidate_end)
            if not key or common <= 0:
                return
            score = SequenceMatcher(None, target, key, autojunk=False).ratio()
            if key == target:
                status = 'match' if len(target) >= 3 else 'short_match'
            elif source == 'segment' and len(target) >= 3 and target in key:
                status = 'partial_match'
            elif len(target) >= 5 and score >= 0.82:
                status = 'near_match'
            else:
                status = 'mismatch'
            intersection = common / max(end - start, candidate_end - candidate_start)
            rank = (tier[status], score, intersection, source == 'token')
            if best_rank is not None and rank <= best_rank:
                return
            best_rank = rank
            best = {
                'status': status,
                'similarity': round(score, 3),
                'text': text.strip(),
                'start': candidate_start,
                'end': candidate_end,
                'granularity': source,
            }

        for segment in segments:
            add_candidate(segment['text'], segment['start'], segment['end'], 'segment')
        for index, first in enumerate(words):
            text = ''
            previous_end = first['start']
            for following in range(index, len(words)):
                word = words[following]
                if word['start'] - previous_end > 0.6:
                    break
                piece = word['text']
                if text and text[-1].isascii() and piece[0].isascii() and text[-1].isalnum() and piece[0].isalnum():
                    text += ' '
                text += piece
                add_candidate(text, first['start'], word['end'], 'token')
                previous_end = word['end']
                if len(text_key(text)) >= len(target) * 1.6 + 2:
                    break

        return best or {'status': 'no_audio_match'}


def speaker_match(start, end, turns):
    coverage = defaultdict(list)
    for turn in turns:
        left, right = max(start, turn['start']), min(end, turn['end'])
        if left < right:
            coverage[turn['speaker']].append((left, right))
    ranked = sorted(((merged_duration(spans), speaker) for speaker, spans in coverage.items()), reverse=True)
    if not ranked:
        return {'status': 'no_turn', 'candidates': []}
    length = end - start
    candidates = [{'id': speaker, 'seconds': round(seconds, 3), 'coverage': round(seconds / length, 3)}
                  for seconds, speaker in ranked]
    seconds, speaker = ranked[0]
    if len(ranked) > 1 and ranked[1][0] >= max(0.08, length * 0.20):
        return {'status': 'ambiguous', 'candidates': candidates}
    if seconds < 0.10 or seconds / length < 0.55:
        return {'status': 'insufficient_coverage', 'candidates': candidates}
    return {'status': 'audio_turn', 'id': speaker, 'candidates': candidates}


def assess(cue, transcript, turns, asr_status, diarization_status):
    if cue.get('reason') == 'possible_static_overlay' and cue['end'] - cue['start'] >= 12:
        return {**cue, 'audio': {'status': 'long_static_review'},
                'speaker': {'status': 'long_static_review', 'candidates': []}}
    audio = (transcript.compare(cue) if asr_status == 'ok' else {'status': asr_status})
    aligned = audio['status'] in {'match', 'near_match'}
    start, end = cue['start'], cue['end']
    if audio['status'] in {'match', 'near_match', 'partial_match'}:
        start, end = max(start, audio['start']), min(end, audio['end'])
    speaker = (speaker_match(start, end, turns) if diarization_status == 'ok'
               else {'status': diarization_status, 'candidates': []})
    if speaker.get('id') and audio['status'] == 'partial_match' and len(text_key(cue['text'])) >= 5:
        full_segment = speaker_match(audio['start'], audio['end'], turns)
        aligned = full_segment.get('id') == speaker['id']
    if speaker.get('id') and not aligned:
        speaker = {'status': 'time_only', 'candidates': speaker['candidates']}
    return {**cue, 'audio': audio, 'speaker': speaker}


def read_labels(path):
    if path is None:
        return {}
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError('说话人标注必须是以 SPEAKER 编号为键的 JSON 对象。')
    for speaker, details in data.items():
        if not isinstance(details, dict) or details.get('voice', 'unknown') not in ('male', 'female', 'unknown'):
            raise ValueError(f'{speaker} 的 voice 必须是 male、female 或 unknown。')
        if 'label' in details and (not isinstance(details['label'], str) or not details['label'].strip()
                                   or '\n' in details['label'] or '\r' in details['label']):
            raise ValueError(f'{speaker} 的 label 必须是非空的单行文字。')
    return data


def summarize_speakers(turns, labels):
    coverage = defaultdict(list)
    for turn in turns:
        coverage[turn['speaker']].append((turn['start'], turn['end']))
    speakers = []
    counts = {'male': 0, 'female': 0, 'unknown': 0}
    for speaker, spans in coverage.items():
        details = labels.get(speaker, {})
        voice = details.get('voice', 'unknown')
        counts[voice] += 1
        samples = []
        for start, end in sorted(spans, key=lambda span: span[1] - span[0], reverse=True)[:3]:
            overlapping = any(overlap(start, end, other_start, other_end) > 0.15
                              for other, intervals in coverage.items() if other != speaker
                              for other_start, other_end in intervals)
            samples.append({'start': start, 'end': end, 'may_overlap': overlapping})
        speakers.append({'id': speaker, 'label': details.get('label', speaker), 'voice': voice,
                         'total_seconds': round(merged_duration(spans), 3), 'review_samples': samples})
    return {'estimated_clusters': len(speakers), 'reviewed_voice_counts_by_cluster': counts, 'clusters': speakers}


def extract_audio(video, scratch, args):
    empty = {'transcript': [], 'turns': [], 'asr_status': 'not_requested',
             'diarization_status': 'not_requested', 'warnings': []}
    if args.ocr_only:
        return empty
    executable = shutil.which('ffmpeg')
    if not executable:
        return {**empty, 'asr_status': 'unavailable', 'diarization_status': 'unavailable',
                'warnings': ['未找到 ffmpeg，无法提取音频。']}
    wav = scratch / 'audio.wav'
    command = [executable, '-hide_banner', '-loglevel', 'error', '-nostdin', '-i', str(video),
               '-map', f'0:a:{args.audio_stream}', '-vn', '-af', 'aresample=async=1:first_pts=0', '-ac', '1',
               '-ar', '16000', '-c:a', 'pcm_s16le', str(wav)]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        status = 'no_audio_track' if 'matches no streams' in result.stderr else 'error'
        return {**empty, 'asr_status': status, 'diarization_status': status,
                'warnings': [result.stderr.strip() or '无法提取音频。']}
    try:
        return analyze_audio(wav, language=args.asr_language, expected_speakers=args.expected_speakers)
    except (OSError, wave.Error) as error:
        return {**empty, 'asr_status': 'error', 'diarization_status': 'error',
                'warnings': [f'无法读取抽取的音频（{error}）。']}


def tagged_text(row, labels):
    speaker = row['speaker'].get('id')
    prefix = labels.get(speaker, {}).get('label', speaker) if speaker else '未确认'
    return {**row, 'text': '\n'.join(f'【{prefix}】{line}' for line in row['text'].splitlines())}


def scan_picture(video, scratch, args):
    # Linux 适配：macOS 上用 Swift + Vision；Linux 上没有 Swift/Vision，
    # 改用同目录的 hard_subtitle_ocr_linux.py（RapidOCR，Tesseract 兜底），
    # 输出同一 JSONL 格式，下游 build_tracks 不用改。
    scan = scratch / 'scan.jsonl'
    if shutil.which('swift'):
        scanner = Path(__file__).with_name('hard_subtitle_ocr.swift')
        command = ['swift', str(scanner), str(video), '--fps', str(args.fps), '--languages', args.ocr_languages]
    else:
        scanner = Path(__file__).with_name('hard_subtitle_ocr_linux.py')
        if not scanner.is_file():
            raise ValueError('全画面 OCR 需要 macOS 的 Swift 和 Vision，或 Linux 的 '
                             'hard_subtitle_ocr_linux.py（RapidOCR）。')
        command = [sys.executable, str(scanner), str(video), '--fps', str(args.fps),
                   '--languages', args.ocr_languages]
    if args.probe:
        command.append('--probe')
        for center in args.probe_at:
            command.extend(['--probe-at', str(center)])
    print('抽查多处画面的硬字幕。' if args.probe else '扫描全画面硬字幕。', file=sys.stderr, flush=True)
    with scan.open('w', encoding='utf-8') as output:
        subprocess.run(command, stdout=output, check=True)
    frames, metadata = load_frames(scan)
    if not frames:
        raise ValueError('没有读到可供 OCR 的视频帧。')
    sampled_seconds = sum(window['end'] - window['start'] for window in metadata['windows'])
    tracks = build_tracks(frames, interval=1 / metadata['fps'], duration=metadata['duration'],
                          coverage_duration=sampled_seconds if args.probe else None)
    metadata.update(sampled_seconds=round(sampled_seconds, 3), sampled_frames=len(frames))
    return metadata, tracks


def output_directory(video, directory):
    directory = directory.expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f'{video.stem[:32]}-', dir=directory))


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def run(args):
    video = args.video.expanduser().resolve(strict=True)
    if not video.is_file():
        raise ValueError('请提供一个本地视频文件。')
    labels = read_labels(args.speaker_labels)
    metadata = None
    tracks = {'cues': [], 'review': []}
    with tempfile.TemporaryDirectory(prefix='ytdlp-hard-subtitles-') as temp:
        scratch = Path(temp)
        if not args.audio_only:
            metadata, tracks = scan_picture(video, scratch, args)
        if not args.probe:
            if not args.ocr_only:
                print('分析音频转写和匿名说话人。', file=sys.stderr, flush=True)
            audio = extract_audio(video, scratch, args)

    output = output_directory(video, args.out_dir)
    if args.probe:
        write_json(output / 'probe.json', {'source': str(video), 'scan': metadata,
                   'visual_candidates': tracks['cues'], 'visual_review': tracks['review']})
        print(output)
        return

    transcript = Transcript(audio['transcript'])
    cues, review = ([assess(row, transcript, audio['turns'], audio['asr_status'], audio['diarization_status'])
                     for row in tracks[key]] for key in ('cues', 'review'))
    speaker_summary = summarize_speakers(audio['turns'], labels)
    recognized_ids = {row['id'] for row in speaker_summary['clusters']}
    unused = set(labels) - recognized_ids
    if unused:
        audio['warnings'].append(f'这些说话人标注未匹配到本次编号：{", ".join(sorted(unused))}。')

    if metadata is not None:
        write_srt(cues, output / 'hard.srt')
    if audio['diarization_status'] == 'ok' and cues:
        write_srt([tagged_text(row, labels) for row in cues], output / 'speakers.srt')
    if audio['transcript']:
        write_srt(audio['transcript'], output / 'audio.srt')
        if audio['diarization_status'] == 'ok':
            audio_cues = [{**row, 'speaker': speaker_match(row['start'], row['end'], audio['turns'])}
                          for row in audio['transcript']]
            write_srt([tagged_text(row, labels) for row in audio_cues], output / 'audio-speakers.srt')
    report = {'source': str(video), 'scan': metadata, 'cues': cues, 'visual_review': review,
              'speakers': speaker_summary, 'expected_speakers': args.expected_speakers,
              'audio_stream': None if args.ocr_only else args.audio_stream, **audio}
    write_json(output / 'review.json', report)
    for warning in audio['warnings']:
        print(warning, file=sys.stderr)
    print(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('--out-dir', required=True, type=Path)
    parser.add_argument('--fps', type=float, default=3, help='Full-frame OCR samples per second (default: 3)')
    parser.add_argument('--ocr-languages', default='zh-Hans,zh-Hant,en-US')
    parser.add_argument('--asr-language', help='Language code such as zh or en (default: automatic)')
    parser.add_argument('--audio-stream', type=int, default=0, help='Zero-based audio stream index (default: 0)')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--probe', action='store_true', help='Check distributed windows; no audio or full SRT')
    source.add_argument('--ocr-only', action='store_true')
    source.add_argument('--audio-only', action='store_true')
    parser.add_argument('--probe-at', action='append', type=float, default=[], metavar='SECONDS',
                        help='Replace distributed windows with a window centered here (up to four times)')
    parser.add_argument('--expected-speakers', type=int, help='Known count, only with independent evidence')
    parser.add_argument('--speaker-labels', type=Path, help='Optional reviewed labels for this source, in JSON')
    args = parser.parse_args()
    if not 0 < args.fps <= 60:
        parser.error('--fps must be greater than 0 and at most 60')
    if args.probe_at and (not args.probe or len(args.probe_at) > 4
                          or any(not math.isfinite(center) or center < 0 for center in args.probe_at)):
        parser.error('--probe-at requires --probe and up to four nonnegative times')
    if args.audio_stream < 0:
        parser.error('--audio-stream must be nonnegative')
    if args.expected_speakers is not None and args.expected_speakers < 1:
        parser.error('--expected-speakers must be a positive integer')
    try:
        run(args)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'hard_subtitles: {error}\n')


if __name__ == '__main__':
    main()

"""Use the installed OpenWhispr backends without opening its app or uploading audio."""

from contextlib import closing
import http.client
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import time
import uuid
import wave


APP_BIN = Path("/Applications/OpenWhispr.app/Contents/Resources/bin")
WHISPER_MODEL = Path.home() / ".cache/openwhispr/whisper-models/ggml-large-v3-turbo.bin"
TURN_ROW = re.compile(
    r"^(\d+(?:\.\d+)?)\s+--\s+(\d+(?:\.\d+)?)\s+(speaker_\d+)(?:\s+confidence=\S+)?\s*$"
)


def _timed_text(record, text_key):
    start = record.get("start")
    end = record.get("end")
    text = record.get(text_key)
    if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
        return None
    if not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end:
        return None
    if not isinstance(text, str) or not text.strip():
        return None
    return {"start": start, "end": end, "text": text.strip()}


def _wait_for_whisper(process, port, route):
    deadline = time.monotonic() + 60
    while process.poll() is None and time.monotonic() < deadline:
        try:
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=1)) as connection:
                connection.request("GET", f"{route}/health")
                if connection.getresponse().status == 200:
                    return
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(0.1)
    raise RuntimeError("Whisper 服务未能启动")


def _whisper_request(wav, port, route, language, timeout):
    boundary = uuid.uuid4().hex
    fields = {"response_format": "verbose_json", "language": language, "temperature": "0"}
    body_head = "".join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'
        for key, value in fields.items()
    ).encode()
    body_head += (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
        "Content-Type: audio/wav\r\n\r\n"
    ).encode()
    body_tail = f"\r\n--{boundary}--\r\n".encode()
    headers = {
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(body_head) + wav.stat().st_size + len(body_tail)),
    }
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)) as connection:
        with wav.open("rb") as source:
            connection.request("POST", f"{route}/inference",
                               _multipart_chunks(body_head, source, body_tail), headers)
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Whisper 拒绝了转写请求（HTTP {response.status}）")
        return json.load(response)


def _multipart_chunks(head, source, tail):
    yield head
    yield from iter(lambda: source.read(256 * 1024), b"")
    yield tail


def _transcribe(wav, executable, model, language, timeout):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    route = f"/{uuid.uuid4().hex}"
    with subprocess.Popen(
        [str(executable), "-m", str(model), "--host", "127.0.0.1", "--port", str(port),
         "--request-path", route, "-t", "4"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ) as process:
        try:
            _wait_for_whisper(process, port, route)
            result = _whisper_request(wav, port, route, language, timeout)
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    rows = result.get("segments") if isinstance(result, dict) else None
    if not isinstance(rows, list):
        raise RuntimeError("Whisper 未返回带时间戳的分段")
    transcript = []
    for row in rows:
        segment = _timed_text(row, "text")
        if segment is None:
            continue
        # Whisper.cpp emits timestamped tokens, including subwords in some languages.
        segment["words"] = [
            timed for word in row.get("words", [])
            if (timed := _timed_text(word, "word")) is not None
        ]
        transcript.append(segment)
    return transcript


def _diarize(wav, executable, segmentation_model, embedding_model, expected_speakers, timeout):
    command = [
        str(executable), "--print-args=false",
        f"--segmentation.pyannote-model={segmentation_model}",
        f"--embedding.model={embedding_model}",
    ]
    if expected_speakers is not None:
        command.append(f"--clustering.num-clusters={expected_speakers}")
    # v2 shared 版二进制靠 $ORIGIN/../lib 找 libonnxruntime；经软链调用时
    # $ORIGIN 会变，显式把真实路径旁的 lib 目录加进 LD_LIBRARY_PATH 更稳。
    env = dict(os.environ)
    lib_dir = Path(executable).resolve().parent.parent / "lib"
    if lib_dir.is_dir():
        env["LD_LIBRARY_PATH"] = str(lib_dir) + os.pathsep + env.get("LD_LIBRARY_PATH", "")
    result = subprocess.run([*command, str(wav)], capture_output=True, text=True,
                            timeout=timeout, check=True, env=env)
    intervals = sorted(
        (float(match[1]), float(match[2]), match[3])
        for row in result.stdout.splitlines()
        if (match := TURN_ROW.fullmatch(row)) and float(match[1]) < float(match[2])
    )
    speakers = {}
    turns = []
    for start, end, raw_label in intervals:
        speaker = speakers.setdefault(raw_label, f"SPEAKER_{len(speakers) + 1:02d}")
        turns.append({"start": start, "end": end, "speaker": speaker})
    return turns


def _transcribe_faster_whisper(wav, language, timeout):
    """Linux 适配：用 faster-whisper（CTranslate2，纯 CPU 可跑）代替 OpenWhispr。
    模型名/大小由 YTDLP_WHISPER_MODEL_SIZE 控制，默认 base；首次运行会下载模型
    到 ~/.cache/huggingface。返回与 OpenWhispr 后端同形的 segments（含 words）。"""
    import os as _os
    import wave as _wave
    import numpy as _np
    from faster_whisper import WhisperModel
    model_size = _os.environ.get("YTDLP_WHISPER_MODEL_SIZE", "base")
    device = _os.environ.get("YTDLP_WHISPER_DEVICE", "cpu")
    model = WhisperModel(model_size, device=device, compute_type="int8")
    # 注意：不要把 wav 路径直接传给 faster-whisper，它内部用 PyAV 解码；
    # PyAV 19 已去掉 metadata_errors 参数，会报 TypeError。这里先用标准库
    # wave 读成 16 kHz 单声道 float32 数组再传，绕开 PyAV。
    with _wave.open(str(wav), "rb") as audio:
        if audio.getframerate() != 16000 or audio.getnchannels() != 1:
            raise RuntimeError("只支持 16 kHz 单声道 WAV")
        samples = _np.frombuffer(audio.readframes(audio.getnframes()), dtype=_np.int16)
    audio_array = samples.astype(_np.float32) / 32768.0
    segments, _info = model.transcribe(
        audio_array, language=None if language in (None, "auto") else language,
        word_timestamps=True, vad_filter=True)
    transcript = []
    for segment in segments:
        row = {"start": float(segment.start), "end": float(segment.end),
               "text": segment.text.strip(),
               # 注意：下游 Transcript.compare 用的是 word['text']（OpenWhispr
               # 后端经 _timed_text 归一化后的键），这里也要用 "text"，不能用 "word"。
               "words": [{"start": float(w.start), "end": float(w.end), "text": w.word}
                         for w in (segment.words or [])]}
        if row["text"]:
            transcript.append(row)
    return transcript


def _diarize_linux(wav, expected_speakers, timeout):
    """Linux 说话人分离：仅当 YTDLP_SHERPA_BIN_DIR 指向 Linux 版
    sherpa-onnx-diarize + 配套模型时才跑，否则返回空（调用方标注 unavailable）。
    中文优先：声纹模型先找中文 eres2net_base_sv_zh-cn，找不到再退回英文
    campplus_sv_en_voxceleb。二进制名兼容 v1（sherpa-onnx-diarize）和
    v2（sherpa-onnx-offline-speaker-diarization）。"""
    # 一劳永逸：没设 YTDLP_SHERPA_BIN_DIR 时默认用 ~/workspace/.sherpa-onnx，
    # 不用每次 export；设了则以环境变量为准。
    binary_dir = Path(os.environ.get("YTDLP_SHERPA_BIN_DIR") or
                      "~/workspace/.sherpa-onnx").expanduser()
    diarizer = next((binary_dir / name for name in
                     ("sherpa-onnx-diarize", "sherpa-onnx-offline-speaker-diarization")
                     if (binary_dir / name).is_file()), None)
    models = binary_dir / "diarization-models"
    segmentation = models / "sherpa-onnx-pyannote-segmentation-3-0/model.onnx"
    embedding = next((models / name for name in
                      ("3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx",
                       "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx")
                      if (models / name).is_file()), None)
    if diarizer is None or embedding is None or not segmentation.is_file():
        return None
    return _diarize(wav, diarizer, segmentation, embedding, expected_speakers, timeout)


def analyze_audio(wav: Path, *, language: str | None, expected_speakers: int | None) -> dict:
    """Analyze one 16 kHz mono PCM WAV. Times are seconds relative to the WAV."""
    result = {"transcript": [], "turns": [], "asr_status": "unavailable",
              "diarization_status": "unavailable", "warnings": []}
    warnings = result["warnings"]
    try:
        with wave.open(str(wav), "rb") as audio:
            timeout = 180 + 2 * audio.getnframes() / audio.getframerate()
    except (OSError, EOFError, wave.Error):
        result["asr_status"] = result["diarization_status"] = "error"
        warnings.append("无法读取本地 WAV，音频转写及说话人分离均未运行。")
        return result
    language = (language or "auto").lower().replace("_", "-").partition("-")[0]
    binary_dir = Path(os.environ.get("YTDLP_OPENWHISPR_BIN_DIR") or APP_BIN).expanduser()
    whisper = binary_dir / "whisper-server-darwin-arm64"
    model = Path(os.environ.get("YTDLP_WHISPER_MODEL") or WHISPER_MODEL).expanduser()
    if whisper.is_file() and model.is_file():
        try:
            if not re.fullmatch(r"[a-z]{2,15}", language):
                raise RuntimeError("无效的 Whisper 语言代码")
            result["transcript"] = _transcribe(wav, whisper, model, language, timeout)
            result["asr_status"] = "ok" if result["transcript"] else "no_speech"
        except (RuntimeError, OSError, ValueError, AttributeError, http.client.HTTPException) as error:
            result["asr_status"] = "error"
            warnings.append(f"本地音频转写失败（{type(error).__name__}）：{error}")
    else:
        # Linux 适配：没有 OpenWhispr 时改用 faster-whisper（本地 CPU）。
        try:
            if not re.fullmatch(r"[a-z]{2,15}", language):
                raise RuntimeError("无效的 Whisper 语言代码")
            result["transcript"] = _transcribe_faster_whisper(wav, language, timeout)
            result["asr_status"] = "ok" if result["transcript"] else "no_speech"
        except Exception as error:
            result["asr_status"] = "error"
            warnings.append(f"本地音频转写失败（faster-whisper，{type(error).__name__}）：{error}")

    diarizer = binary_dir / "sherpa-onnx-diarize-darwin-arm64"
    models = binary_dir / "diarization-models"
    segmentation = models / "sherpa-onnx-pyannote-segmentation-3-0/model.onnx"
    embedding = models / "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
    if all(path.is_file() for path in (diarizer, segmentation, embedding)):
        try:
            result["turns"] = _diarize(wav, diarizer, segmentation, embedding, expected_speakers, timeout)
            result["diarization_status"] = "ok" if result["turns"] else "no_speech"
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            result["diarization_status"] = "error"
            warnings.append(f"本地说话人分离失败（{type(error).__name__}）。")
    else:
        # Linux 适配：先试 Linux 版 Sherpa（YTDLP_SHERPA_BIN_DIR），没有则
        # 明确标注不可用，不静默造假。说话人分离是本次适配已知降级项。
        try:
            turns = _diarize_linux(wav, expected_speakers, timeout)
        except Exception:
            turns = None
        if turns is not None:
            result["turns"] = turns
            result["diarization_status"] = "ok" if turns else "no_speech"
        else:
            warnings.append("本地说话人分离不可用：Linux 上未找到 Sherpa 程序或配套模型"
                            "（可设 YTDLP_SHERPA_BIN_DIR 指向 Linux 版 sherpa-onnx-diarize）。"
                            "未找到 OpenWhispr 的 Sherpa 程序或配套模型。")
    return result

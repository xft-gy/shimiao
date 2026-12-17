"""拾秒本地转写。每次只处理一个指定的文件，不写原库。"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable


def available():
    model = os.environ.get("SHIMIAO_MODEL")
    return bool(
        model
        and all(
            (Path(model).expanduser() / name).is_file()
            for name in ("model.bin", "config.json", "tokenizer.json")
        )
        and all(
            importlib.util.find_spec(name) is not None
            for name in ("faster_whisper", "zhconv", "av", "numpy")
        )
    )


def transcribe(
    path: Path, progress: Callable[[int], None], *, audio_only=False
) -> list[dict]:
    """Run local recognition in an isolated subprocess; never download weights."""
    if not available():
        raise RuntimeError("请先指定本地模型并安装转写依赖")
    model = Path(os.environ["SHIMIAO_MODEL"]).expanduser().resolve()
    python = sys.executable
    env = dict(
        os.environ,
        HF_HUB_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",
        OMP_NUM_THREADS="4",
        OPENBLAS_NUM_THREADS="1",
        VECLIB_MAXIMUM_THREADS="1",
    )
    # 子进程隔离依赖和线程设置，结束时释放模型，不在库中写入 pyc。
    args = [str(python), "-IBu", str(Path(__file__).resolve()), str(model), str(path)]
    if audio_only:
        args.append("audio")
    progress(0)
    rows = []
    with subprocess.Popen(
        args,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    ) as proc:
        try:
            for line in proc.stdout:
                if not line.startswith("timing "):
                    continue  # 过滤底层库的诊断消息
                event = json.loads(line[7:])
                if isinstance(event, int):
                    progress(event)
                elif "error" in event:
                    raise RuntimeError(event["error"])
                else:
                    rows.append(event)
            if proc.wait():
                raise RuntimeError("本地转写进程意外中断。")
        finally:
            if proc.poll() is None:
                proc.terminate()
    progress(100)
    return rows


def _audio(path: Path):
    import av
    import numpy as np

    # 仅向解码器提供只读文件流，禁止跟随播放列表中的外部地址。
    with (
        path.open("rb") as source,
        av.open(source, options={"protocol_whitelist": "none"}) as media,
    ):
        speech = sys.argv[3:] == ["audio"]
        if speech and (media.streams.video or not media.streams.audio):
            raise ValueError("仅支持独立音轨")
        if not media.streams.audio:
            return None, 0.0, 0.0
        stream = media.streams.audio[0]
        stream.thread_count = 1
        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
        pcm = bytearray()
        offset = 0.0
        for i, frame in enumerate(media.decode(stream)):
            if i == 0 and frame.time is not None:
                offset = max(0.0, frame.time - (media.start_time or 0) / av.time_base)
            if speech and len(pcm) > 16000 * 2 * 3601:
                raise ValueError("音轨时长超出范围")
            for sample in resampler.resample(frame):
                pcm.extend(sample.to_ndarray().tobytes())
        for sample in resampler.resample(None):
            pcm.extend(sample.to_ndarray().tobytes())
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768
        duration = offset + samples.size / 16000
        if media.duration:
            duration = min(duration, media.duration / av.time_base)
        return samples, offset, duration


def _emit(value):
    print("timing " + json.dumps(value, ensure_ascii=True), flush=True)


def _worker(model: Path, path: Path):
    import zhconv
    from faster_whisper import WhisperModel

    _emit(2)
    samples, offset, duration = _audio(path)
    if samples is None or not samples.size or not samples.any():
        return
    _emit(5)
    engine = WhisperModel(
        str(model),
        device="cpu",
        compute_type="int8",
        local_files_only=True,
        cpu_threads=4,
        num_workers=1,
    )
    segments, _ = engine.transcribe(
        samples,
        language="zh",
        beam_size=5,
        temperature=0,
        condition_on_previous_text=False,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 800},
    )
    last = 8
    _emit(last)
    for seg in segments:
        start = round(max(0.0, seg.start + offset), 3)
        end = round(min(duration, seg.end + offset), 3)
        text = zhconv.convert(seg.text.strip(), "zh-cn")
        if text and end > start:
            _emit({"start": start, "end": end, "text": text})
            pct = min(99, 8 + int(91 * end / duration))
            if pct > last:
                last = pct
                _emit(pct)


if __name__ == "__main__":
    try:
        _worker(Path(sys.argv[1]), Path(sys.argv[2]))
    except Exception as exc:
        _emit({"error": f"本地转写失败，{exc}"})
        sys.exit(1)

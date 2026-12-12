import math
import os
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Any

from .logging_utils import sha256_file, write_json


@dataclass(frozen=True)
class Cue:
    id: str
    start_seconds: float
    end_seconds: float | None
    text: str
    time_basis: str


STAMP = r"(?:[0-9]{1,3}:)?[0-9]{1,2}:[0-9]{2}(?:[.,][0-9]{1,3})?"
RANGE = re.compile(rf"^({STAMP})\s+-->\s+({STAMP})(?:\s.*)?$")
TXT_CUE = re.compile(rf"^(?:\[({STAMP})\]|({STAMP}))(?:[ \t]+(.*))?$")


def _seconds(value: str) -> float:
    fields = list(map(float, value.replace(",", ".").split(":")))
    if fields[-1] >= 60 or (len(fields) == 3 and fields[1] >= 60):
        raise ValueError(f"invalid caption timestamp: {value}")
    return sum(field * 60**index for index, field in enumerate(reversed(fields)))


def read_cues(path: Path, offset: float = 0) -> list[Cue]:
    if not math.isfinite(offset) or offset < 0:
        raise ValueError("transcript offset must be finite and nonnegative")
    content = path.read_text(encoding="utf-8-sig")
    parsed: list[tuple[float, float | None, str]] = []
    if path.suffix.lower() in {".vtt", ".srt"}:
        for block in re.split(r"\n[ \t]*\n", content):
            lines = block.splitlines()
            if lines and lines[0].startswith(("NOTE", "STYLE", "REGION")):
                continue
            for index, line in enumerate(lines):
                matched = RANGE.fullmatch(line.strip())
                if matched:
                    text = re.sub(r"<[^>]*>", "", "\n".join(lines[index + 1 :])).strip()
                    if text:
                        parsed.append((_seconds(matched[1]), _seconds(matched[2]), text))
                    break
    elif path.suffix.lower() == ".txt":
        begin = None
        parts: list[str] = []
        for line in content.splitlines():
            matched = TXT_CUE.fullmatch(line.strip())
            if matched:
                if begin is not None and parts:
                    parsed.append((begin, None, " ".join(parts)))
                begin = _seconds(matched[1] or matched[2])
                parts = [matched[3]] if matched[3] else []
            elif begin is not None and line.strip():
                parts.append(line.strip())
        if begin is not None and parts:
            parsed.append((begin, None, " ".join(parts)))
    else:
        raise ValueError("supported caption inputs are SRT, WebVTT and timestamped TXT")
    if not parsed:
        raise ValueError("no timestamped cues found in the selected caption file")

    cues = []
    for index, (start, end, text) in enumerate(parsed):
        if index and start < parsed[index - 1][0]:
            raise ValueError("captions are out of timestamp order")
        basis = "source_range" if end is not None else "start_only"
        if end is None and index + 1 < len(parsed) and parsed[index + 1][0] > start:
            end, basis = parsed[index + 1][0], "next_cue_start"
        if end is not None and end <= start:
            raise ValueError(f"caption end precedes its start at {start}")
        cues.append(
            Cue(f"cue-{index + 1:05d}", start + offset, end + offset if end else None, text, basis)
        )
    return cues


def _transcribe(
    path: Path,
    model: str,
    device: str,
    start: float,
    end: float,
    offset: float,
) -> tuple[list[Cue], dict[str, Any]]:
    from faster_whisper import WhisperModel
    from faster_whisper.utils import download_model

    model_dir = Path(model) if Path(model).is_dir() else Path(download_model(model))
    engine = WhisperModel(
        str(model_dir),
        device=device,
        compute_type="int8" if device == "cpu" else "float16",
        cpu_threads=min(os.cpu_count() or 1, 8),
    )
    segments, _ = engine.transcribe(
        str(path),
        language="fa",
        clip_timestamps=[start, end],
        beam_size=5,
        condition_on_previous_text=False,
    )
    cues = [
        Cue(
            f"asr-{index:05d}",
            segment.start + offset,
            segment.end + offset,
            segment.text.strip(),
            "asr",
        )
        for index, segment in enumerate(segments, 1)
        if segment.text.strip() and segment.end > segment.start
    ]
    return cues, {
        "kind": "unreviewed_asr",
        "language": "fa",
        "model": model,
        "model_sha256": sha256_file(model_dir / "model.bin"),
        "version": version("faster-whisper"),
    }


def _ocr(backend: str, language: str, executable: str | None) -> Callable[[Any], str]:
    if backend == "windows":
        import winocr

        def windows_ocr(image: Any) -> str:
            return winocr.recognize_pil_sync(image, language)["text"].strip()

        return windows_ocr
    if backend != "tesseract":
        raise ValueError(f"unknown OCR backend: {backend}")
    import pytesseract

    if executable:
        pytesseract.pytesseract.tesseract_cmd = executable

    def tesseract_ocr(image: Any) -> str:
        return pytesseract.image_to_string(image, lang=language).strip()

    return tesseract_ocr


def inspect_media(
    path: Path,
    output: Path,
    *,
    source_id: str,
    start: float = 0,
    end: float | None = None,
    step: float = 30,
    offset: float = 0,
    captions: Path | None = None,
    asr_model: str | None = None,
    device: str = "cpu",
    ocr_lang: str | None = None,
    ocr_backend: str = "tesseract",
    tesseract: str | None = None,
    ocr_crop: tuple[int, int, int, int] | None = None,
) -> dict[str, Any]:
    import av

    if captions and asr_model:
        raise ValueError("choose captions or ASR for this review")
    if not all(map(math.isfinite, (start, offset, step))) or min(start, offset) < 0 or step <= 0:
        raise ValueError("media start, offset and step must be finite and step must be positive")
    if not path.is_file():
        raise ValueError("media inspection takes an accessible local file")
    output.mkdir(parents=True, exist_ok=False)
    cues: list[Cue] = []
    transcript = None
    if captions:
        cues = read_cues(captions, offset)
        transcript = {"kind": "provided_captions", "sha256": sha256_file(captions)}
    with av.open(str(path)) as container:
        if not container.streams.video:
            raise ValueError("the media file contains no video stream")
        stream = container.streams.video[0]
        duration = container.duration / av.time_base if container.duration is not None else None
        upper = duration if end is None else end
        if (
            upper is None
            or not math.isfinite(upper)
            or upper <= start
            or (duration is not None and upper > duration)
        ):
            raise ValueError("invalid review range for this video")
        if ocr_crop is not None:
            left, top, right, bottom = ocr_crop
            if not (0 <= left < right <= stream.width and 0 <= top < bottom <= stream.height):
                raise ValueError("OCR crop is outside the video dimensions")
        has_audio = bool(container.streams.audio)
        if asr_model:
            if not has_audio:
                raise ValueError("the media file has no audio track for ASR")
            cues, transcript = _transcribe(path, asr_model, device, start, upper, offset)
        extract_text = _ocr(ocr_backend, ocr_lang, tesseract) if ocr_lang else None
        frames = []
        origin = stream.start_time or 0
        timestamp = start
        while timestamp < upper:
            container.seek(origin + int(timestamp / stream.time_base), stream=stream, backward=True)
            for frame in container.decode(stream):
                if frame.pts is None:
                    continue
                actual = float((frame.pts - origin) * stream.time_base)
                if actual < timestamp:
                    continue
                if actual < upper:
                    frame_path = f"frame-{len(frames) + 1:04d}.png"
                    picture = frame.to_image()
                    frame_file = output / frame_path
                    picture.save(frame_file)
                    text = None
                    if extract_text is not None:
                        region = picture.crop(ocr_crop) if ocr_crop else picture
                        text = extract_text(region)
                    source_time = actual + offset
                    frames.append(
                        {
                            "path": frame_path,
                            "sha256": sha256_file(frame_file),
                            "file_seconds": actual,
                            "source_seconds": source_time,
                            "ocr_unreviewed": text,
                            "cue_ids": [
                                cue.id
                                for cue in cues
                                if cue.start_seconds <= source_time
                                and (
                                    source_time < cue.end_seconds
                                    if cue.end_seconds is not None
                                    else source_time == cue.start_seconds
                                )
                            ],
                        }
                    )
                break
            timestamp += step
    if cues:
        write_json(output / "cues.json", [asdict(cue) for cue in cues])
    index = {
        "source_id": source_id,
        "input_sha256": sha256_file(path),
        "duration_seconds": duration,
        "audio_available": has_audio,
        "offset_seconds": offset,
        "range_seconds": [start, upper],
        "frame_step_seconds": step,
        "transcript": transcript,
        "ocr_lang": ocr_lang,
        "ocr_backend": ocr_backend if ocr_lang else None,
        "ocr_crop": ocr_crop,
        "frames": frames,
    }
    write_json(output / "index.json", index)
    return index

"""Audio API: generation jobs plus OpenAI-compatible speech synthesis.

Music generation has no stable OpenAI endpoint, so litegm exposes an asynchronous
extension shaped like its video protocol:

* ``POST /v1/audio/generations`` — create a job (JSON or multipart; optional ``audio`` file)
* ``GET  /v1/audio/{id}``        — poll status/progress
* ``GET  /v1/audio/{id}/content`` — download the audio file
* ``GET  /v1/audio``             — list jobs
* ``DELETE /v1/audio/{id}``      — delete a job

TTS is also available through OpenAI's synchronous speech contract
(``POST /v1/audio/speech``), which runs the same job and returns the audio bytes
in the requested format.
"""

from __future__ import annotations

import asyncio
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.datastructures import UploadFile as FormUploadFile

from .api import _require_api_key, run_task_sync
from .config import Config
from .engine import Engine
from .errors import (
    GenerationFailedError,
    NotFoundError,
    UnsupportedParameterError,
    ValidationError,
)
from .requests import GenerationRequest, validate_request

router = APIRouter()

AUDIO_STATUS = {
    "queued": "queued",
    "submitting": "in_progress",
    "running": "in_progress",
    "succeeded": "completed",
    "failed": "failed",
    "cancelled": "failed",
    "timed_out": "failed",
}

SPEECH_FORMATS = ("mp3", "opus", "aac", "flac", "wav", "pcm")
MAX_AUDIO_UPLOAD_BYTES = 100 * 1024 * 1024
_SPEECH_MIME = {
    "mp3": "audio/mpeg",
    "opus": "audio/ogg",
    "aac": "audio/aac",
    "flac": "audio/flac",
    "wav": "audio/wav",
    "pcm": "audio/pcm",
}
_SPEECH_EXT = {
    "mp3": "mp3",
    "opus": "opus",
    "aac": "aac",
    "flac": "flac",
    "wav": "wav",
    "pcm": "pcm",
}
_SPEECH_FFMPEG_ARGS = {
    "mp3": ["-c:a", "libmp3lame", "-b:a", "192k", "-f", "mp3"],
    "opus": ["-c:a", "libopus", "-b:a", "96k", "-f", "ogg"],
    "aac": ["-c:a", "aac", "-b:a", "192k", "-f", "adts"],
    "flac": ["-c:a", "flac", "-f", "flac"],
    "wav": ["-c:a", "pcm_s16le", "-ar", "24000", "-f", "wav"],
    "pcm": ["-c:a", "pcm_s16le", "-ar", "24000", "-ac", "1", "-f", "s16le"],
}


class SpeechBody(BaseModel):
    """OpenAI speech request; ``language``/``emotion`` are litegm extensions."""

    model: str | None = Field(
        default=None,
        description="TTS alias from audio.generate; defaults to the first TTS-capable model.",
    )
    input: str = Field(description="Text to speak.")
    voice: str | None = Field(
        default=None,
        description="Backend voice_name; see capabilities.voices on GET /v1/models.",
    )
    response_format: str | None = Field(
        default=None,
        description="mp3 (default), opus, aac, flac, wav or pcm; non-FLAC needs ffmpeg.",
    )
    speed: float | None = Field(
        default=None, ge=0.25, le=4.0,
        description="Playback speed, pitch preserved (0.25-4.0).",
    )
    language: str | None = Field(
        default=None,
        description="TTS extension; see capabilities.languages on GET /v1/models.",
    )
    emotion: dict[str, float] | None = Field(
        default=None,
        description=(
            "TTS extension: emotion name -> strength 0..1.2; keys come from "
            "capabilities.emotion_keys."
        ),
    )
    emotion_alpha: float | None = Field(
        default=None, ge=0.0, le=1.0,
        description="TTS extension: overall emotion strength (template default 0.7).",
    )
    duration_factor: float | None = Field(
        default=None, ge=0.5, le=2.0,
        description="TTS extension: duration/speed scaling (0.5-2.0).",
    )
    seed: int | None = Field(default=None, description="TTS extension: reproducible seed.")
    instructions: str | None = Field(
        default=None, description="Rejected: not supported by this deployment.",
    )
    stream_format: str | None = Field(
        default=None, description="Only 'audio' is supported; SSE streaming is rejected.",
    )


def _audio_object(state: Any, task: Any) -> dict[str, Any]:
    req = task.request or {}
    extra = req.get("extra") or {}
    error = None
    if task.error:
        error = {
            "code": task.error.get("code") or "generation_failed",
            "message": task.error.get("message") or "generation failed",
            "param": task.error.get("param"),
        }
    arts = state.tasks.list_artifacts(task.id)
    return {
        "id": task.id,
        "object": "audio",
        "created_at": int(task.created_at),
        "completed_at": int(task.finished_at) if task.finished_at else None,
        "model": task.model_alias,
        "input": task.prompt,
        "lyrics": extra.get("lyrics") or "",
        "voice": extra.get("voice"),
        "language": extra.get("language"),
        "emotion": extra.get("emotion"),
        "emotion_alpha": extra.get("emotion_alpha"),
        "duration_factor": extra.get("duration_factor"),
        "seconds": req.get("seconds"),
        "status": AUDIO_STATUS.get(task.status, "in_progress"),
        "progress": int(task.progress or 0),
        "error": error,
        "duration": (arts[0].meta or {}).get("duration") if arts else None,
        "litegm": {"task_id": task.id, "backend": task.backend_id, "stage": task.stage},
    }


def _resolve_audio_model(cfg: Config, model: str | None) -> str:
    models = cfg.task("audio.generate").models
    if not models:
        raise ValidationError("no audio models configured")
    if model is None:
        return models[0].alias
    if model not in {m.alias for m in models}:
        raise NotFoundError(f"model {model!r} is not configured for audio.generate",
                            code="model_not_found", param="model")
    return model


def _resolve_speech_model(cfg: Config, model: str | None) -> str:
    """Pick the speech alias, preferring a variant that accepts TTS parameters."""
    models = cfg.task("audio.generate").models
    if not models:
        raise ValidationError("no audio models configured")
    if model is not None:
        if model not in {m.alias for m in models}:
            raise NotFoundError(f"model {model!r} is not configured for audio.generate",
                                code="model_not_found", param="model")
        return model
    for m in models:
        if "voice" in m.inject or "emotion" in m.inject_object:
            return m.alias
    return models[0].alias


def _audio_extra(cfg: Config, alias: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate TTS/music extras and return the request ``extra`` map."""
    variant = cfg.variant("audio.generate", alias)
    extra: dict[str, Any] = {"lyrics": str(payload.get("lyrics") or "")}

    for name in ("voice", "language", "reference_text"):
        raw = payload.get(name)
        if raw is None:
            continue
        if not isinstance(raw, str):
            raise ValidationError(f"{name} must be a string", param=name)
        raw = raw.strip()
        if not raw:
            continue
        if name not in variant.inject:
            raise UnsupportedParameterError(
                f"model {alias!r} does not accept {name!r}", param=name
            )
        extra[name] = raw

    for name, low, high in (("emotion_alpha", 0.0, 1.0), ("duration_factor", 0.5, 2.0)):
        raw = payload.get(name)
        if raw is None or raw == "":
            continue
        if name not in variant.inject:
            raise UnsupportedParameterError(
                f"model {alias!r} does not accept {name!r}", param=name
            )
        try:
            value = float(raw)
        except (TypeError, ValueError) as exc:
            raise ValidationError(f"{name} must be a number", param=name) from exc
        if not low <= value <= high:
            raise ValidationError(f"{name} must be between {low:g} and {high:g}", param=name)
        extra[name] = value

    raw_emotion = payload.get("emotion")
    if raw_emotion is not None:
        mapping = variant.inject_object.get("emotion")
        if mapping is None:
            raise UnsupportedParameterError(
                f"model {alias!r} does not accept emotion vectors", param="emotion"
            )
        if not isinstance(raw_emotion, dict):
            raise ValidationError("emotion must be an object of name -> strength", param="emotion")
        allowed = set(mapping.keys)
        cleaned: dict[str, float] = {}
        for key, value in raw_emotion.items():
            if not isinstance(key, str) or (allowed and key not in allowed):
                raise ValidationError(
                    f"unsupported emotion {key!r}; expected one of {sorted(allowed)}",
                    param="emotion",
                )
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValidationError(f"emotion[{key}] must be a number", param="emotion")
            strength = float(value)
            if not 0.0 <= strength <= 1.2:
                raise ValidationError(f"emotion[{key}] must be between 0 and 1.2", param="emotion")
            cleaned[key] = strength
        if cleaned:
            extra["emotion"] = cleaned
    return extra


def _atempo_filter(speed: float) -> str:
    """Build an ffmpeg ``atempo`` chain for 0.25x-4x without pitch changes."""
    parts: list[str] = []
    value = speed
    while value < 0.5:
        parts.append("atempo=0.5")
        value /= 0.5
    while value > 2.0:
        parts.append("atempo=2.0")
        value /= 2.0
    parts.append(f"atempo={value:.6f}")
    return ",".join(parts)


def _find_ffmpeg() -> str | None:
    """ffmpeg from PATH, or from the active environment when it is not exported."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    exe = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    for candidate in (Path(sys.prefix) / "Library" / "bin" / exe, Path(sys.prefix) / "bin" / exe):
        if candidate.is_file():
            return str(candidate)
    return None


async def _transcode_audio(data: bytes, fmt: str, speed: float | None) -> bytes:
    """Convert the stored FLAC artifact to the requested speech format."""
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        raise GenerationFailedError(
            f"ffmpeg is required to produce response_format={fmt!r}",
            code="ffmpeg_unavailable",
        )
    args = ["-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-vn"]
    if speed is not None and abs(speed - 1.0) > 1e-6:
        args += ["-filter:a", _atempo_filter(speed)]
    args += _SPEECH_FFMPEG_ARGS[fmt]
    args += ["pipe:1"]
    try:
        proc = await asyncio.create_subprocess_exec(
            ffmpeg, *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await proc.communicate(data)
    except OSError as exc:
        raise GenerationFailedError(f"failed to run ffmpeg: {exc}", code="ffmpeg_unavailable") from exc
    if proc.returncode != 0:
        detail = err.decode("utf-8", "replace").strip()[:500]
        raise GenerationFailedError(f"audio transcoding to {fmt} failed: {detail}",
                                    code="transcode_failed")
    if not out:
        raise GenerationFailedError("audio transcoding produced no output",
                                    code="transcode_failed")
    return out


@router.post("/v1/audio/generations", dependencies=[Depends(_require_api_key)])
async def create_audio(request: Request) -> Any:
    """Create an audio job.

    JSON body: ``{"model", "input", "lyrics", "seconds", "seed"}`` plus the
    model-specific optional fields ``voice``, ``language``, ``reference_text``,
    ``emotion``, ``emotion_alpha`` and ``duration_factor`` (used by TTS models).
    Multipart accepts the same fields and one ``audio`` file for reference-audio
    models (e.g. music covers); the file is uploaded to the backend per task.
    """
    state = request.app.state
    cfg: Config = state.config
    engine: Engine = state.engine

    payload: dict[str, Any]
    audio_upload: FormUploadFile | None = None
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        payload = {}
        for key, value in form.multi_items():
            if isinstance(value, str):
                payload[key] = value
            elif key == "audio" and isinstance(value, FormUploadFile):
                if audio_upload is not None:
                    raise ValidationError("only one audio upload is supported", param="audio")
                audio_upload = value
    else:
        try:
            body = await request.json()
        except Exception as exc:  # noqa: BLE001
            raise ValidationError(f"invalid JSON body: {exc}") from exc
        if not isinstance(body, dict):
            raise ValidationError("request body must be a JSON object")
        payload = body

    caption = payload.get("input") or payload.get("prompt") or payload.get("caption")
    if not isinstance(caption, str) or not caption.strip():
        raise ValidationError("input (caption) is required", param="input")
    alias = _resolve_audio_model(cfg, payload.get("model"))
    variant = cfg.variant("audio.generate", alias)
    audio_bytes: bytes | None = None
    audio_name: str | None = None
    if audio_upload is not None:
        if variant.audio_input is None:
            raise UnsupportedParameterError(
                f"model {alias!r} does not accept reference audio", param="audio"
            )
        audio_name = Path(audio_upload.filename or "reference.flac").name or "reference.flac"
        audio_bytes = await audio_upload.read()
        if not audio_bytes:
            raise ValidationError("empty audio upload", param="audio")
        if len(audio_bytes) > MAX_AUDIO_UPLOAD_BYTES:
            raise ValidationError(
                f"{audio_name} exceeds {MAX_AUDIO_UPLOAD_BYTES // (1024 * 1024)}MB", param="audio"
            )

    seconds: float | None = None
    raw_seconds = payload.get("seconds") or payload.get("duration")
    if raw_seconds not in (None, ""):
        try:
            seconds = float(raw_seconds)
        except (TypeError, ValueError) as exc:
            raise ValidationError("seconds must be a number", param="seconds") from exc

    seed: int | None = None
    if payload.get("seed") not in (None, ""):
        try:
            seed = int(payload["seed"])
        except (TypeError, ValueError) as exc:
            raise ValidationError("seed must be an integer", param="seed") from exc

    extra = _audio_extra(cfg, alias, payload)

    req = GenerationRequest(
        task_type="audio.generate",
        model_alias=alias,
        prompt=caption,
        n=1,
        seconds=seconds,
        seed=seed,
        output_format="flac",
        background="opaque",
        audio=audio_bytes,
        audio_name=audio_name,
        extra=extra,
    )
    task = await engine.submit(req)
    runner = asyncio.create_task(engine.run(task, req))
    state.running[task.id] = runner
    runner.add_done_callback(lambda _t, tid=task.id: state.running.pop(tid, None))
    return JSONResponse(_audio_object(state, task), status_code=200)


@router.post("/v1/audio/speech", dependencies=[Depends(_require_api_key)])
async def create_speech(request: Request, body: SpeechBody) -> Any:
    """OpenAI-compatible text-to-speech: returns the audio bytes directly.

    ``language``, ``emotion`` (name -> strength), ``emotion_alpha`` and
    ``duration_factor`` are litegm extensions for TTS workflows; unknown values
    are rejected before any GPU work. ``response_format`` is produced with ffmpeg
    from the workflow's FLAC artifact.
    """
    state = request.app.state
    cfg: Config = state.config
    if not body.input.strip():
        raise ValidationError("input is required", param="input")
    if body.stream_format not in (None, "", "audio"):
        raise UnsupportedParameterError(
            "streamed speech (stream_format=sse) is not supported", param="stream_format"
        )
    if body.instructions:
        raise UnsupportedParameterError(
            "instructions are not supported by this deployment", param="instructions"
        )
    fmt = (body.response_format or "mp3").lower()
    if fmt not in SPEECH_FORMATS:
        raise ValidationError(
            f"response_format must be one of {list(SPEECH_FORMATS)}", param="response_format"
        )
    alias = _resolve_speech_model(cfg, body.model)
    payload = body.model_dump(exclude_none=True)
    extra = _audio_extra(cfg, alias, payload)
    req = GenerationRequest(
        task_type="audio.generate",
        model_alias=alias,
        prompt=body.input,
        n=1,
        seed=body.seed,
        output_format="flac",
        background="opaque",
        response_format=fmt,
        extra=extra,
    )
    validate_request(req, cfg.variant("audio.generate", alias), is_edit=False)
    task = await run_task_sync(state, req)
    arts = [a for a in state.tasks.list_artifacts(task.id) if a.kind == "audio"]
    if not arts:
        raise NotFoundError("no audio artifact for this job", code="artifact_not_found")
    path = state.artifacts.artifact_path(arts[0])
    if not path.exists():
        raise NotFoundError("audio file is missing from storage", code="artifact_missing")
    data = await _transcode_audio(path.read_bytes(), fmt, body.speed)
    return Response(
        content=data,
        media_type=_SPEECH_MIME[fmt],
        headers={"Content-Disposition": f'inline; filename="speech.{_SPEECH_EXT[fmt]}"'},
    )


@router.get("/v1/audio/{audio_id}", dependencies=[Depends(_require_api_key)])
async def retrieve_audio(audio_id: str, request: Request) -> dict[str, Any]:
    state = request.app.state
    task = state.tasks.get_task(audio_id)
    if task is None or not task.task_type.startswith("audio"):
        raise NotFoundError(f"no such audio job: {audio_id}", code="not_found")
    return _audio_object(state, task)


@router.get("/v1/audio", dependencies=[Depends(_require_api_key)])
async def list_audio(request: Request, limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
    state = request.app.state
    tasks, _ = state.tasks.list_tasks(limit=limit, task_type="audio.generate")
    data = [_audio_object(state, t) for t in tasks]
    return {"object": "list", "data": data,
            "first_id": data[0]["id"] if data else None,
            "last_id": data[-1]["id"] if data else None,
            "has_more": False}


@router.get("/v1/audio/{audio_id}/content", dependencies=[Depends(_require_api_key)])
async def audio_content(audio_id: str, request: Request) -> Any:
    state = request.app.state
    task = state.tasks.get_task(audio_id)
    if task is None or not task.task_type.startswith("audio"):
        raise NotFoundError(f"no such audio job: {audio_id}", code="not_found")
    if task.status != "succeeded":
        raise ValidationError(f"audio {audio_id} is not ready ({task.status})", param="id")
    arts = [a for a in state.tasks.list_artifacts(audio_id) if a.kind == "audio"]
    if not arts:
        raise NotFoundError("no audio artifact for this job", code="artifact_not_found")
    art = arts[0]
    path = state.artifacts.artifact_path(art)
    if not path.exists():
        raise NotFoundError("audio file is missing from storage", code="artifact_missing")
    return FileResponse(path, media_type=art.mime_type, filename=art.filename)


@router.delete("/v1/audio/{audio_id}", dependencies=[Depends(_require_api_key)])
async def delete_audio(audio_id: str, request: Request) -> dict[str, Any]:
    state = request.app.state
    task = state.tasks.get_task(audio_id)
    if task is None or not task.task_type.startswith("audio"):
        raise NotFoundError(f"no such audio job: {audio_id}", code="not_found")
    runner = state.running.get(audio_id)
    if runner is not None and not runner.done():
        await state.engine.cancel(audio_id)
    for art in state.tasks.list_artifacts(audio_id):
        try:
            state.artifacts.artifact_path(art).unlink(missing_ok=True)
        except OSError:
            pass
    state.tasks.delete_task(audio_id)
    return {"id": audio_id, "object": "audio.deleted", "deleted": True}

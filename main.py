"""
Inworld TTS → OpenAI-compatible FastAPI proxy.

Exposes /v1/audio/speech (POST) so that any OpenAI TTS client
(including Open-WebUI) can generate speech with the
inworld-tts-1.5-max / inworld-tts-1.5 models with zero client changes.

Inworld API reference:
  Non-streaming : POST https://api.inworld.ai/tts/v1/voice
  Streaming     : POST https://api.inworld.ai/tts/v1/voice:stream
    Response chunks: newline-delimited JSON  {"result": {"audioContent": "<base64>"}}

OpenAI TTS reference:
  POST /v1/audio/speech  { model, input, voice, response_format, speed }
  → raw audio bytes (mp3, opus, aac, flac, wav, pcm)
"""

import base64
import io
import json
import logging
import os
import struct
import wave
from typing import AsyncIterator, List, Optional

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from text_sanitizer import sanitize_text

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(message)s")
log = logging.getLogger("inworld-proxy")

INWORLD_API_BASE = "https://api.inworld.ai/tts/v1"
INWORLD_VOICE_URL = f"{INWORLD_API_BASE}/voice"
INWORLD_STREAM_URL = f"{INWORLD_API_BASE}/voice:stream"

# Inworld model IDs available through this proxy
AVAILABLE_MODELS = [
    {
        "id": "inworld-tts-1.5-max",
        "object": "model",
        "created": 1700000000,
        "owned_by": "inworld-ai",
        "description": "Highest-quality Inworld TTS model (non-streaming preferred)",
    },
    {
        "id": "inworld-tts-1.5",
        "object": "model",
        "created": 1700000000,
        "owned_by": "inworld-ai",
        "description": "Balanced Inworld TTS model with streaming support",
    },
    {
        "id": "inworld-tts-1",
        "object": "model",
        "created": 1700000000,
        "owned_by": "inworld-ai",
        "description": "Inworld TTS v1 model",
    },
]

# Default voices available in Inworld TTS (non-exhaustive; full list from /v1/audio/voices)
DEFAULT_VOICES = [
    # English voices
    {"id": "Dennis", "name": "Dennis", "language": "en", "gender": "male"},
    {"id": "Abby", "name": "Abby", "language": "en", "gender": "female"},
    {"id": "Jordan", "name": "Jordan", "language": "en", "gender": "neutral"},
    {"id": "Aria", "name": "Aria", "language": "en", "gender": "female"},
    {"id": "Marcus", "name": "Marcus", "language": "en", "gender": "male"},
    {"id": "Elena", "name": "Elena", "language": "en", "gender": "female"},
    {"id": "Oliver", "name": "Oliver", "language": "en", "gender": "male"},
    {"id": "Sofia", "name": "Sofia", "language": "en", "gender": "female"},
    # Spanish voices
    {"id": "Diego", "name": "Diego", "language": "es", "gender": "male"},
    {"id": "Lupita", "name": "Lupita", "language": "es", "gender": "female"},
    {"id": "Miguel", "name": "Miguel", "language": "es", "gender": "male"},
    {"id": "Rafael", "name": "Rafael", "language": "es", "gender": "male"},
    {
        "id": "default-npd6kz7cwidzz0gda6oqja__pila",
        "name": "Pila",
        "language": "es",
        "gender": "male",
    },
]

# response_format → (audio_encoding for Inworld, mime-type, use_streaming)
FORMAT_MAP = {
    "mp3": ("MP3", "audio/mpeg", True),
    "opus": ("OGG_OPUS", "audio/ogg", True),
    "ogg": ("OGG_OPUS", "audio/ogg", True),
    "aac": ("MP3", "audio/mpeg", True),  # no native AAC; fall back to MP3
    "flac": ("LINEAR16", "audio/wav", False),  # no native FLAC; fall back to WAV
    "wav": ("LINEAR16", "audio/wav", False),
    "pcm": ("LINEAR16", "audio/pcm", False),
}
DEFAULT_FORMAT = "mp3"


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Inworld TTS — OpenAI-compatible proxy",
    description=(
        "Drop-in replacement for the OpenAI /v1/audio/speech endpoint.\n"
        "Backed by the Inworld AI TTS API (inworld-tts-1.5-max and siblings).\n\n"
        "Set `INWORLD_API_KEY` in .env or as an environment variable."
    ),
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class SpeechRequest(BaseModel):
    model: str = Field(
        default="inworld-tts-1.5-max",
        description="Inworld model ID (e.g. inworld-tts-1.5-max, inworld-tts-1.5)",
    )
    input: str = Field(..., description="Text to synthesize (≤ 4 096 characters)")
    voice: str = Field(
        default="Dennis",
        description="Voice ID (e.g. Dennis, Abby, Jordan).  Use GET /v1/audio/voices for the full list.",
    )
    response_format: str = Field(
        default="mp3",
        description="Output format: mp3 | opus | aac | flac | wav | pcm",
    )
    speed: float = Field(
        default=1.0,
        ge=0.25,
        le=4.0,
        description="Playback speed (0.25–4.0). Note: Inworld does not natively support speed; this parameter is accepted but ignored.",
    )
    # Extra Inworld-specific pass-through fields (optional)
    stream: bool = Field(
        default=True,
        description="If false, use the non-streaming endpoint even for streamable formats.",
    )
    temperature: Optional[float] = Field(
        default=None,
        ge=0.1,
        le=2.0,
        description="Inworld temperature (0.1–2.0). Passed through to the Inworld API.",
    )
    timestamp_type: Optional[str] = Field(
        default=None,
        description="Timestamp type for word-level timing (e.g. WORD). Passed through to the Inworld API.",
    )
    speaking_rate: Optional[float] = Field(
        default=None,
        ge=0.25,
        le=4.0,
        description="Speaking rate (0.25–4.0). Passed through to the Inworld API as audio_config.speakingRate.",
    )


class VoiceInfo(BaseModel):
    id: str
    name: str
    language: str
    gender: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resolve_api_key(authorization: Optional[str]) -> str:
    """
    Resolve the Inworld API key.

    Priority:
      1. Bearer / Basic token from the Authorization header (passed by the client)
      2. INWORLD_API_KEY environment variable
    """
    if authorization:
        # Strip "Bearer " or "Basic " prefix if present
        for prefix in ("Bearer ", "Basic "):
            if authorization.startswith(prefix):
                return authorization[len(prefix) :]
        return authorization  # raw value

    env_key = os.getenv("INWORLD_API_KEY")
    if env_key:
        return env_key

    raise HTTPException(
        status_code=401,
        detail=(
            "No Inworld API key found. "
            "Set INWORLD_API_KEY in .env or pass it as an Authorization header."
        ),
    )


def _build_wav_bytes(
    pcm_data: bytes, sample_rate: int = 48000, channels: int = 1, sample_width: int = 2
) -> bytes:
    """Wrap raw LINEAR16 PCM bytes in a proper RIFF/WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_data)
    return buf.getvalue()


async def _inworld_non_stream(
    text: str,
    voice_id: str,
    model_id: str,
    audio_encoding: str,
    api_key: str,
    temperature: Optional[float] = None,
    timestamp_type: Optional[str] = None,
    speaking_rate: Optional[float] = None,
) -> bytes:
    """Call the non-streaming Inworld endpoint and return raw audio bytes."""
    sample_rate = 48000 if audio_encoding == "LINEAR16" else 24000

    payload: dict = {
        "text": text,
        "voice_id": voice_id,
        "model_id": model_id,
        "audio_config": {
            "audio_encoding": audio_encoding,
            "sample_rate_hertz": sample_rate,
        },
    }
    if temperature is not None:
        payload["temperature"] = temperature
    if timestamp_type is not None:
        payload["timestampType"] = timestamp_type
    if speaking_rate is not None:
        payload["audio_config"]["speakingRate"] = speaking_rate
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Basic {api_key}",
    }

    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(INWORLD_VOICE_URL, json=payload, headers=headers)

    if not resp.is_success:
        _raise_upstream_error(resp)

    result = resp.json()
    raw = base64.b64decode(result["audioContent"])

    # Strip RIFF header if Inworld included one
    if raw[:4] == b"RIFF":
        raw = raw[44:]

    return raw


async def _inworld_stream(
    text: str,
    voice_id: str,
    model_id: str,
    audio_encoding: str,
    api_key: str,
    temperature: Optional[float] = None,
    timestamp_type: Optional[str] = None,
    speaking_rate: Optional[float] = None,
) -> AsyncIterator[bytes]:
    """
    Call the streaming Inworld endpoint and yield audio chunk bytes
    as they arrive (no base64 — decoded inline).
    """
    sample_rate = 24000
    bit_rate = 32000

    payload: dict = {
        "text": text,
        "voice_id": voice_id,
        "model_id": model_id,
        "audio_config": {
            "audio_encoding": audio_encoding,
            "sample_rate_hertz": sample_rate,
            "bit_rate": bit_rate,
        },
    }
    if temperature is not None:
        payload["temperature"] = temperature
    if timestamp_type is not None:
        payload["timestampType"] = timestamp_type
    if speaking_rate is not None:
        payload["audio_config"]["speakingRate"] = speaking_rate
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Basic {api_key}",
    }

    async with httpx.AsyncClient(timeout=120.0) as client:
        async with client.stream(
            "POST", INWORLD_STREAM_URL, json=payload, headers=headers
        ) as resp:
            if not resp.is_success:
                body = await resp.aread()
                _raise_upstream_error_raw(resp.status_code, body)

            async for line in resp.aiter_lines():
                line = line.strip()
                if not line:
                    continue
                try:
                    chunk_data = json.loads(line)
                    result = chunk_data.get("result", {})
                    audio_b64 = result.get("audioContent", "")
                    if audio_b64:
                        yield base64.b64decode(audio_b64)
                except (json.JSONDecodeError, KeyError):
                    continue


def _raise_upstream_error(resp: httpx.Response) -> None:
    try:
        detail = resp.json()
    except Exception:
        detail = resp.text
    raise HTTPException(status_code=resp.status_code, detail=detail)


def _raise_upstream_error_raw(status_code: int, body: bytes) -> None:
    try:
        detail = json.loads(body)
    except Exception:
        detail = body.decode(errors="replace")
    raise HTTPException(status_code=status_code, detail=detail)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/", include_in_schema=False)
async def root():
    static_dir = os.path.join(os.path.dirname(__file__), "static")
    index_path = os.path.join(static_dir, "index.html")
    if os.path.exists(index_path):
        with open(index_path, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read())
    return {"service": "inworld-tts-proxy", "docs": "/docs", "status": "ok"}


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/v1/models")
async def list_models():
    """List available Inworld TTS models (OpenAI-compatible format)."""
    return {"object": "list", "data": AVAILABLE_MODELS}


@app.get("/v1/audio/voices")
async def list_voices():
    """List built-in voices. Clients can also pass any custom Inworld voice ID."""
    return {
        "object": "list",
        "data": DEFAULT_VOICES,
    }


@app.post("/v1/audio/speech")
async def create_speech(
    req: SpeechRequest,
    authorization: Optional[str] = Header(default=None),
):
    """
    OpenAI-compatible text-to-speech endpoint.

    Maps the standard OpenAI TTS request to the Inworld TTS API and returns
    audio in the requested format.  Compatible with Open-WebUI and any other
    client that targets the OpenAI TTS API.

    Supported response_format values: mp3, opus, ogg, wav, pcm, aac (→mp3), flac (→wav)
    """
    api_key = _resolve_api_key(authorization)

    # Sanitize: strip markdown, LLM think-tags, normalize special chars
    clean_text = sanitize_text(req.input)

    if not clean_text:
        raise HTTPException(status_code=400, detail="`input` must not be empty.")

    if clean_text != req.input:
        log.info("Text sanitized: %d → %d chars", len(req.input), len(clean_text))

    fmt = req.response_format.lower()
    audio_encoding, mime_type, supports_stream = FORMAT_MAP.get(
        fmt, FORMAT_MAP[DEFAULT_FORMAT]
    )

    use_stream = supports_stream and req.stream

    log.info(
        "TTS request | model=%s voice=%s format=%s(%s) stream=%s chars=%d",
        req.model,
        req.voice,
        fmt,
        audio_encoding,
        use_stream,
        len(clean_text),
    )

    # ------------------------------------------------------------------
    # Streaming response
    # ------------------------------------------------------------------
    if use_stream:

        async def audio_generator() -> AsyncIterator[bytes]:
            async for chunk in _inworld_stream(
                text=clean_text,
                voice_id=req.voice,
                model_id=req.model,
                audio_encoding=audio_encoding,
                api_key=api_key,
                temperature=req.temperature,
                timestamp_type=req.timestamp_type,
                speaking_rate=req.speaking_rate,
            ):
                yield chunk

        return StreamingResponse(
            audio_generator(),
            media_type=mime_type,
            headers={"X-Accel-Buffering": "no"},
        )

    # ------------------------------------------------------------------
    # Non-streaming response (wav / pcm / flac fallback)
    # ------------------------------------------------------------------
    raw_pcm = await _inworld_non_stream(
        text=clean_text,
        voice_id=req.voice,
        model_id=req.model,
        audio_encoding=audio_encoding,
        api_key=api_key,
        temperature=req.temperature,
        timestamp_type=req.timestamp_type,
        speaking_rate=req.speaking_rate,
    )

    if fmt == "pcm":
        audio_bytes = raw_pcm
        response_mime = "audio/pcm"
    else:
        # Wrap in WAV container (handles wav + flac fallback)
        audio_bytes = _build_wav_bytes(raw_pcm, sample_rate=48000)
        response_mime = "audio/wav"

    return StreamingResponse(
        iter([audio_bytes]),
        media_type=response_mime,
    )


# ---------------------------------------------------------------------------
# Entry-point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8881"))
    host = os.getenv("HOST", "0.0.0.0")
    log.info("Starting Inworld TTS proxy on %s:%d", host, port)
    uvicorn.run("main:app", host=host, port=port, reload=False)

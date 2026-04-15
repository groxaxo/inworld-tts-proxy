# Inworld TTS Proxy

A **FastAPI** server that exposes a `/v1/audio/speech` endpoint 100% compatible with the [OpenAI TTS API](https://platform.openai.com/docs/api-reference/audio/createSpeech). Backed by the **Inworld AI TTS API**.

Plug directly into **Open-WebUI**, LangChain, or any other OpenAI TTS client with zero code changes.

## Features

- OpenAI-compatible API (`/v1/audio/speech`)
- Multiple output formats: MP3, Opus, WAV, PCM
- Streaming support for low latency
- English and Spanish voices
- Beautiful web UI for testing
- Docker support
- **Automatic text sanitization** — strips markdown, LLM think-tags, and normalizes special characters before sending to Inworld

## Architecture

```
Open-WebUI / any OpenAI client
        │  POST /v1/audio/speech  {model, input, voice, response_format}
        ▼
  ┌─────────────────────────┐
  │   inworld-tts-proxy     │  (this server — port 8881)
  │   FastAPI + httpx       │
  │   + text_sanitizer      │  ← strips markdown & LLM artifacts
  └─────────┬───────────────┘
            │  POST https://api.inworld.ai/tts/v1/voice[:stream]
            ▼
   Inworld AI TTS API   →  audio bytes  →  client
```

## Quick Start

### Option 1: Docker (Recommended)

```bash
# Clone the repository
git clone https://github.com/groxaxo/inworld-tts-proxy.git
cd inworld-tts-proxy

# Create .env file with your API key
echo "INWORLD_API_KEY=your_api_key_here" > .env

# Run with Docker Compose
docker-compose up -d

# Or build and run manually
docker build -t inworld-tts-proxy .
docker run -d -p 8881:8881 -e INWORLD_API_KEY=your_key inworld-tts-proxy
```

### Option 2: Python

```bash
# Clone and enter
git clone https://github.com/groxaxo/inworld-tts-proxy.git
cd inworld-tts-proxy

# Create virtual environment
python -m venv venv
source venv/bin/activate  # or `venv\Scripts\activate` on Windows

# Install dependencies
pip install -r requirements.txt

# Configure
cp .env.example .env
# Edit .env and set INWORLD_API_KEY=<your key>

# Run
python main.py
```

Get your API key at [Inworld Studio](https://studio.inworld.ai).

## Web UI

Access the beautiful web interface at `http://localhost:8881/` to test voices and generate speech directly from your browser.

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/v1/audio/speech` | **OpenAI-compatible TTS** — main endpoint |
| `GET` | `/v1/models` | List available Inworld models |
| `GET` | `/v1/audio/voices` | List built-in voices |
| `GET` | `/health` | Health check |
| `GET` | `/docs` | Swagger UI |

### POST /v1/audio/speech

```json
{
  "model": "inworld-tts-1.5-max",
  "input": "Hello, how are you today?",
  "voice": "Dennis",
  "response_format": "mp3",
  "speed": 1.0
}
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `model` | string | `inworld-tts-1.5-max` | `inworld-tts-1.5-max`, `inworld-tts-1.5`, `inworld-tts-1` |
| `input` | string | **required** | Text to synthesize (≤ 4,096 chars) |
| `voice` | string | `Dennis` | Any valid Inworld voice ID |
| `response_format` | string | `mp3` | `mp3`, `opus`, `ogg`, `wav`, `pcm` |
| `speed` | float | `1.0` | Accepted but ignored (Inworld limitation) |
| `stream` | bool | `true` | Set `false` to use non-streaming backend |

### Format Mapping

| Format | Encoding | Streaming |
|--------|----------|-----------|
| `mp3` | MP3 | Yes |
| `opus` / `ogg` | OGG_OPUS | Yes |
| `wav` | LINEAR16 + WAV header | No |
| `pcm` | LINEAR16 raw | No |

## Available Voices

### English Voices

| Voice ID | Gender |
|----------|--------|
| Dennis | Male |
| Abby | Female |
| Jordan | Neutral |
| Aria | Female |
| Marcus | Male |
| Elena | Female |
| Oliver | Male |
| Sofia | Female |

### Spanish Voices

| Voice ID | Gender |
|----------|--------|
| Diego | Male |
| Lupita | Female |
| Miguel | Male |
| Rafael | Male |

For the complete list of voices, call `GET /v1/audio/voices` or check the [Inworld documentation](https://docs.inworld.ai/docs/tts/).

## Text Sanitization

All input text is automatically sanitized before being sent to the Inworld API. This prevents LLM-generated markdown, reasoning blocks, and special characters from causing early stops or garbled audio.

The sanitization pipeline (implemented in `text_sanitizer.py`) runs these stages:

1. **LLM artifact removal** — strips `<think>`, `<thinking>`, `<reasoning>`, `<reflection>` blocks entirely
2. **HTML tag stripping** — removes any remaining HTML/XML tags
3. **Markdown stripping** — handles:
   - Fenced and inline code blocks
   - Headers (`#`, `##`, setext-style)
   - Bold (`**text**`, `__text__`), italic (`*text*`, `_text_`), strikethrough (`~~text~~`)
   - Blockquotes, unordered/ordered lists, markdown links and images
   - Table rows (pipe separators stripped)
4. **Unicode normalization** — NFKC + smart quotes → ASCII
5. **CJK punctuation** → Western equivalents
6. **URL normalization** → spoken form (`example dot com slash path`)
7. **Email normalization** → spoken form (`user at example dot com`)
8. **Phone normalization** → digit groups
9. **Title/abbreviation expansion** — `Dr.` → `Doctor`, `etc.` → `et cetera`, etc.
10. **Symbol replacement** — `&` → `and`, `%` → `percent`, `#` → `number`, etc.
11. **Whitespace normalization** — collapses spaces and excessive newlines

Based on sanitization strategies from [Kokoro-FastAPI](https://github.com/groxaxo/kokoro-fastapi/blob/master/docs/TEXT_SANITIZATION_GUIDE.md).

## Open-WebUI Integration

1. Go to **Admin Panel → Settings → Audio**
2. Set **TTS Engine** to `OpenAI`
3. Set **API Base URL** to `http://localhost:8881/v1`
4. Set **API Key** to your Inworld API key
5. Set **TTS Model** to `inworld-tts-1.5-max`
6. Set **TTS Voice** to `Dennis` (or any other voice ID)
7. Save and test

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `INWORLD_API_KEY` | — | Required unless passed in Authorization header |
| `HOST` | `0.0.0.0` | Bind host |
| `PORT` | `8881` | Bind port |

## Example Usage

### cURL

```bash
curl -X POST http://localhost:8881/v1/audio/speech \
  -H "Content-Type: application/json" \
  -d '{"model": "inworld-tts-1.5-max", "input": "Hello!", "voice": "Dennis"}' \
  --output speech.mp3
```

### Python

```python
import requests

response = requests.post(
    "http://localhost:8881/v1/audio/speech",
    json={
        "model": "inworld-tts-1.5-max",
        "input": "Hello, world!",
        "voice": "Dennis",
        "response_format": "mp3"
    }
)

with open("speech.mp3", "wb") as f:
    f.write(response.content)
```

### JavaScript

```javascript
const response = await fetch('http://localhost:8881/v1/audio/speech', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    model: 'inworld-tts-1.5-max',
    input: 'Hello, world!',
    voice: 'Dennis',
    response_format: 'mp3'
  })
});

const blob = await response.blob();
const audio = new Audio(URL.createObjectURL(blob));
audio.play();
```

## License

MIT

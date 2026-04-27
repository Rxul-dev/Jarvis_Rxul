# JARVIS — Quick start / Inicio rápido

> 100 % local, 100 % offline. Todo corre en tu Mac. Cero telemetría.
> 100 % local, 100 % offline. Everything runs on your Mac. Zero telemetry.

---

## 🇪🇸 Español

### Requisitos

- macOS 13 + (Apple Silicon **muy** recomendado: M1/M2/M3/M4).
- [Homebrew](https://brew.sh) instalado.
- 8 GB de RAM mínimo · 16 GB recomendado · 24 GB+ para razonamiento pesado.
- ~10 GB libres en disco (los modelos se descargan localmente).

### Instalar

```bash
git clone <url-de-este-repo> jarvis-local
cd jarvis-local
./scripts/setup.sh
```

Eso solo va a:

1. Instalar **Ollama** (si falta) y arrancar el demonio en `127.0.0.1:11434`.
2. **Detectar tu hardware** y elegir automáticamente el mejor tier de modelos
   que tu Mac pueda ejecutar sin saturar la RAM. Los tiers son:

   | RAM total | Tier | Primary | Smart (razonamiento) |
   | --- | --- | --- | --- |
   | < 7 GB | `tiny` | llama3.2:1b | llama3.2:3b |
   | 7–9 GB | `compact` | llama3.2:3b | llama3.2:3b |
   | 9–14 GB | `lite` | llama3.2:3b | llama3.1:8b |
   | 14–24 GB | `balanced` | llama3.2:3b | qwen2.5:7b |
   | 24–48 GB | `pro` | qwen2.5:7b | qwen2.5:14b |
   | 48–96 GB | `max` | qwen2.5:14b | qwen2.5:32b |
   | ≥ 96 GB | `ultra` | qwen2.5:14b | llama3.3:70b |

   El juez es siempre `gemma3:1b` y los embeddings `nomic-embed-text`.
3. Instalar dependencias de Python en `.venv/` (con fallback a `uv` si Tahoe).
4. Instalar dependencias de Node/Electron.
5. Generar un **token de autenticación** y guardarlo en el llavero (Keychain).

### Lanzar

```bash
./scripts/launch.sh
```

Te abre el HUD holográfico. La primera vez te va a pedir un token — sácalo con:

```bash
.venv/bin/python -m backend.scripts.print_token
```

Pegalo en el modal y listo.

### Uso bilingüe

JARVIS entiende y responde tanto en **español** como en **inglés**, y cambia de
idioma según el último mensaje:

- *"abre Safari"* → ejecuta `app_launch`
- *"ponme un temporizador de 5 minutos"* → `timer`
- *"recuérdame regar las plantas"* → `reminder`
- *"cómo está la batería?"* → `system_stats`
- *"set a timer for 5 minutes"* → `timer`

La transcripción de voz usa Whisper `base` (multilingüe), así que también
podés hablarle indistintamente en cualquiera de los dos idiomas.

### Cambiar de tier manualmente

Si querés forzar un modelo distinto al auto-detectado:

```bash
JARVIS_PRIMARY_MODEL=qwen2.5:14b \
JARVIS_SMART_MODEL=qwen2.5:32b \
./scripts/launch.sh
```

O ver qué tier elegiría tu Mac sin instalar nada:

```bash
.venv/bin/python -m backend.core.hardware
```

### Tests

```bash
.venv/bin/python -m pytest backend/tests/
```

### Problemas comunes

| Síntoma | Solución |
| --- | --- |
| `Symbol not found: _XML_SetAllocTrackerActivationThreshold` | macOS Tahoe + Homebrew Python. `brew install uv && uv venv .venv --python 3.13 --seed && ./scripts/setup.sh` |
| `ollama pull` se cuelga | `brew services restart ollama` y reintentá |
| El HUD pide token cada vez | Usaste `npm run dev` en una pestaña distinta. Pegá el token una vez y queda en `localStorage`. |
| ChromaDB telemetry en logs | Ya está apagada en `backend/main.py` y `backend/core/memory.py`; reiniciá el backend si seguís viendo PostHog. |

---

## 🇬🇧 English

### Requirements

- macOS 13 +. Apple Silicon strongly recommended (M1/M2/M3/M4).
- [Homebrew](https://brew.sh) installed.
- 8 GB RAM min · 16 GB recommended · 24 GB+ for heavy reasoning.
- ~10 GB free disk (models are pulled locally).

### Install

```bash
git clone <repo-url> jarvis-local
cd jarvis-local
./scripts/setup.sh
```

`setup.sh` will:

1. Install **Ollama** if missing and start its daemon on `127.0.0.1:11434`.
2. **Probe your hardware** and auto-pick the largest model tier this Mac
   can serve without thrashing swap (see the tier table above).
3. Install Python deps inside `.venv/` (with a `uv` fallback if your
   Homebrew Python's `pyexpat` is broken on macOS Tahoe).
4. Install Node/Electron deps.
5. Generate a Keychain bearer token.

### Run

```bash
./scripts/launch.sh
```

Get your token (only needed once, the HUD remembers it):

```bash
.venv/bin/python -m backend.scripts.print_token
```

### Bilingual

JARVIS speaks both **English** and **Spanish** and follows the language of
the last user message. Tools, intents and Whisper transcription all work
in either language out of the box.

### Override the tier

```bash
JARVIS_PRIMARY_MODEL=qwen2.5:14b ./scripts/launch.sh
```

Or just inspect what tier this machine would get:

```bash
.venv/bin/python -m backend.core.hardware
```

### Tests

```bash
.venv/bin/python -m pytest backend/tests/
```

---

For the deep dive (architecture, security, endpoints, tools, audit log
encryption, etc.) see [`README.md`](./README.md).

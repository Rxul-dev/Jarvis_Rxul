# JARVIS — fully offline, local AI assistant for macOS

A J.A.R.V.I.S.-style holographic assistant that runs entirely on your Mac.
No cloud, no telemetry, no outbound calls. Apple Silicon is recommended.

> **TL;DR for users:** clone, run `./scripts/setup.sh`, then
> `./scripts/launch.sh`. See [`QUICKSTART.md`](./QUICKSTART.md) for the
> short bilingual guide. The rest of this document is the architectural
> reference.

> **Status:** initial scaffold. The backend, HUD, voice pipeline, tool
> system, RAG memory, and security layer are all wired up end to end.
> Everything binds to `127.0.0.1` only.

> **Languages:** the assistant is fully bilingual — English + Spanish.
> Whisper uses the multilingual `base` checkpoint, the intent router
> matches both languages, and the system prompt instructs the LLM to
> reply in whichever language the user just used.

> **Model selection is automatic.** On install, `setup.sh` runs
> `python -m backend.core.hardware`, inspects your RAM and SoC, and pulls
> the largest tier this Mac can serve without thrashing swap. Override
> with `JARVIS_PRIMARY_MODEL` / `JARVIS_SMART_MODEL` /
> `JARVIS_JUDGE_MODEL` env vars at any point.

---

## Architecture at a glance

```
+----------------------+     localhost     +----------------------+
|  Electron + Three.js |  <==============> |  FastAPI (Python)    |
|  Holographic HUD     |  REST / SSE / WS  |  http://127.0.0.1:8000|
+----------------------+                   +----------+-----------+
                                                      |
                                                      | OpenAI-compat
                                                      v
                                          +-----------+-----------+
                                          |  Ollama (LLM runtime) |
                                          |  http://127.0.0.1:11434|
                                          +-----------------------+
```

* **Frontend** — Electron shell with `contextIsolation: true`, `sandbox: true`,
  no `nodeIntegration`. Renderer bundled with Vite. The HUD is a Three.js
  scene (energy core, orbital rings, particle field, audio waveform, CSS2D
  panels, post-FX bloom + film grain).
* **Backend** — FastAPI/uvicorn, async-first. Streams LLM output as Server-Sent
  Events. A single websocket pushes UI events (`thinking`, `speaking`, tool
  confirmations, etc.).
* **AI** — Ollama serving local LLMs. The tier is picked at install time
  by [`backend/core/hardware.py`](./backend/core/hardware.py) based on
  total RAM:

  | RAM | tier | primary | smart | judge |
  | --- | --- | --- | --- | --- |
  | < 7 GB | `tiny` | llama3.2:1b | llama3.2:3b | gemma3:1b |
  | 7–9 GB | `compact` | llama3.2:3b | llama3.2:3b | gemma3:1b |
  | 9–14 GB | `lite` | llama3.2:3b | llama3.1:8b | gemma3:1b |
  | 14–24 GB | `balanced` | llama3.2:3b | qwen2.5:7b | gemma3:1b |
  | 24–48 GB | `pro` | qwen2.5:7b | qwen2.5:14b | gemma3:1b |
  | 48–96 GB | `max` | qwen2.5:14b | qwen2.5:32b | gemma3:1b |
  | ≥ 96 GB | `ultra` | qwen2.5:14b | llama3.3:70b | gemma3:1b |

  Embeddings always use `nomic-embed-text`. Inspect what *your* machine
  would pick (without installing anything) with
  `python -m backend.core.hardware`.

---

## Quick start

```bash
git clone <this repo> jarvis-local && cd jarvis-local
./scripts/setup.sh        # installs Ollama, models, Python deps, npm deps
./scripts/launch.sh       # starts backend + HUD
```

`setup.sh` is fully self-contained:

* Installs Ollama via Homebrew if missing, starts the daemon, and waits for
  `http://127.0.0.1:11434/api/tags` to respond before any `ollama pull`.
* Picks a working interpreter (`python3.13` → `3.12` → `3.11`, installs
  `python@3.13` via Homebrew if none is found). It deliberately skips the
  brand-new `python@3.14` because its `pyexpat` is incompatible with the
  system `libexpat` on macOS Tahoe (`Symbol not found:
  _XML_SetAllocTrackerActivationThreshold`), which breaks `pip` itself.
* Creates a project-local virtualenv at `.venv/` and installs all backend
  deps inside it. Nothing is installed into the system Python.
* On macOS Tahoe Homebrew's `python@3.13` *also* trips over the same
  `libexpat` symbol when `ensurepip` runs inside `python -m venv`. The
  installer detects this and automatically falls back to
  [`uv`](https://github.com/astral-sh/uv), which ships statically-built
  CPython binaries that are unaffected. You can force the uv path manually:

  ```bash
  brew install uv
  uv venv .venv --python 3.13 --seed
  .venv/bin/python -m pip install -r backend/requirements.txt
  ```

The first launch generates a bearer token and stores it in the macOS
Keychain. Print it any time with:

```bash
.venv/bin/python -m backend.scripts.print_token
```

Paste the token into the on-screen prompt the first time the HUD opens.

---

## Layout

```
jarvis-local/
├── backend/
│   ├── main.py                   FastAPI app: /chat (SSE), /voice/*, /memory/*, /ws/events
│   ├── config.py                 Pydantic settings; only place toggles live
│   ├── core/
│   │   ├── llm_client.py         Async Ollama client (streaming + embeddings)
│   │   ├── memory.py             SQLite chronology + ChromaDB RAG
│   │   ├── intent_router.py      Regex + tiny-LLM judge
│   │   ├── voice_in.py           faster-whisper STT
│   │   ├── voice_out.py          Kokoro / pyttsx3 TTS
│   │   ├── security.py           Keychain auth, encrypted audit log, confirmation gate
│   │   └── tools/                Skill modules (file_search, app_launch, …)
│   └── tests/                    pytest suite
├── frontend/
│   ├── electron/                 main.js + preload.js (contextBridge)
│   ├── src/
│   │   ├── scene/                Three.js HUD (JarvisHUD, ParticleCore, …)
│   │   ├── ui/                   React overlays
│   │   ├── api/jarvisClient.js   REST + SSE + WS client
│   │   └── styles/main.css
│   └── vite.config.js
└── scripts/
    ├── setup.sh
    └── launch.sh
```

---

## Security architecture

| Layer | Hardening |
| --- | --- |
| Network | FastAPI bound to `127.0.0.1`. CORS allow-list. Optional macOS Application Firewall rule (set in `setup.sh`). |
| Electron | `contextIsolation: true`, `sandbox: true`, `nodeIntegration: false`, strict CSP, IPC allow-list. |
| Auth | Bearer token generated on first run, stored in macOS Keychain, required on every REST call and the websocket. |
| Tool exec | Per-tool timeout, audited start/end, optional confirmation gate for destructive tools, code runner runs in `python -I -S` with a clean env. |
| Audit | `logs/audit.jsonl` Fernet-encrypted; key in Keychain. |
| Data at rest | `~/Library/Application Support/Jarvis/` — SQLite + ChromaDB. No plaintext secrets in repo. |
| Deps | Pinned versions; `pip-audit` and `npm audit` run in `setup.sh`. |

---

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/chat` | Stream LLM response (Server-Sent Events). |
| POST | `/voice/transcribe` | Audio blob → text via faster-whisper. |
| POST | `/voice/speak` | Text → WAV audio (TTS). |
| GET  | `/status` | Live model + system metrics. |
| GET  | `/memory/search` | Semantic search over the long-term store. |
| POST | `/memory/save` | Persist a fact into ChromaDB. |
| POST | `/tools/{name}` | Manually invoke a registered tool. |
| WS   | `/ws/events` | Push events to the HUD (and confirm responses back). |

All require `Authorization: Bearer <token>` unless `JARVIS_REQUIRE_AUTH_TOKEN=false`.

---

## Tools (skills)

| Name | Destructive | Notes |
| --- | --- | --- |
| `file_search` | no | Globs under `~/Documents`. |
| `app_launch` | no | `/usr/bin/open -a "<App>"`. |
| `clipboard` | no | `pbpaste` / `pbcopy`. |
| `timer` | no | Fires a HUD event on expiry. |
| `system_stats` | no | psutil-based metrics. |
| `web_search` | no | DuckDuckGo HTML — disabled by default. |
| `reminder` | yes | macOS Reminders via AppleScript. |
| `code_runner` | yes | Sandboxed `python -I -S`; disabled by default. |

Destructive tools fire a `confirm` event on the websocket; the HUD shows a
modal and only forwards `accepted=true` after the user authorises.

---

## Tests

```bash
cd backend
python -m pytest
```

Covers `intent_router`, `memory`, and the tool registry (with a pytest
fixture isolating each test's data directory).

---

## License

MIT.

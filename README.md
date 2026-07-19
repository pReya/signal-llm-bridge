# signal-llm-bridge

Chat with a self-hosted llama.cpp model over Signal, using
[signal-cli-rest-api](https://github.com/bbernhard/signal-cli-rest-api) for
Signal connectivity.

```
Signal app ──> signal-cli-rest-api ──> bridge.py ──> llama-server (/v1/chat/completions)
                                          │
Signal app <── signal-cli-rest-api <──────┘
```

## What it does

- Answers **direct messages** to the linked Signal account.
- Answers **group messages** only when they start with `GROUP_TRIGGER`
  (default `!ai`), so it doesn't reply to everything. Set `GROUP_TRIGGER=` to
  answer all group messages.
- Answers **Note to Self** — easiest way to test from your own phone.
- Keeps a rolling per-chat history (`HISTORY_TURNS` exchanges). Send `!reset`
  in a chat to clear it.
- Shows a typing indicator while the model generates.
- Ignores reactions, receipts, attachments and other non-text envelopes.

## Requirements

- A registered/linked account in signal-cli-rest-api.
- Websocket receive needs signal-cli-rest-api running with `MODE=json-rpc`.
  In the default `normal` mode the bridge automatically falls back to HTTP
  polling (works, but slower per message).
- A llama.cpp server: `llama-server -m model.gguf -c 8192 --port 8081`
  (or the `ghcr.io/ggml-org/llama.cpp:server` image). Any
  OpenAI-compatible endpoint works, so Ollama etc. are fine too — set
  `LLAMA_API` accordingly (Ollama: `http://host:11434`, plus `MODEL=<name>`).
  Note: llama-server's default port is 8080, which collides with
  signal-cli-rest-api — run it on 8081.

## Run

With Docker (recommended, next to your existing containers):

```sh
cp .env.example .env   # set SIGNAL_NUMBER (+ SIGNAL_API/LLAMA_API if external)
docker compose up -d --build
```

Already running signal-cli-rest-api and/or llama.cpp elsewhere? Delete those
services from `docker-compose.yml` and set `SIGNAL_API`/`LLAMA_API` on the
bridge service to the existing hosts.

Without Docker:

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
SIGNAL_NUMBER=+49... SIGNAL_API=http://host:8080 LLAMA_API=http://host:8081 \
  .venv/bin/python bridge.py
```

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `SIGNAL_NUMBER` | — (required) | Signal account of the bot |
| `SIGNAL_API` | `http://localhost:8080` | signal-cli-rest-api base URL |
| `LLM_API` | `http://localhost:8081` | OpenAI-compatible API base URL (`LLAMA_API` still works) |
| `LLM_API_KEY` | empty | Bearer token, if the backend requires one (`LLAMA_API_KEY` still works) |
| `CHAT_PATH` | `/v1/chat/completions` | Chat endpoint path; Open WebUI uses `/api/chat/completions` |
| `EXTRA_BODY` | `{}` | JSON merged into every request (e.g. Open WebUI `tool_ids`) |
| `MODEL` | `default` | Model name (llama-server ignores it; Open WebUI/Ollama need it) |
| `SYSTEM_PROMPT` | short chat prompt | System prompt |
| `GROUP_TRIGGER` | `!ai` | Prefix required in groups; empty = answer all |
| `HISTORY_TURNS` | `20` | Exchanges kept per chat |
| `MAX_TOKENS` | `1024` | Max tokens per reply |
| `TEMPERATURE` | `0.7` | Sampling temperature |
| `RECEIVE_MODE` | `auto` | `auto` / `websocket` / `poll` |
| `TEXT_MODE` | `styled` | `styled` renders `*italic*` `**bold**` etc. in Signal |
| `NOTE_TO_SELF` | `true` | Reply in Note to Self |

## Using Open WebUI as the backend

Instead of talking to llama.cpp directly, the bridge can go through
[Open WebUI](https://openwebui.com) so its server-side features apply to
every Signal chat: knowledge collections (RAG), tools, and per-model system
prompts. Open WebUI then talks to llama.cpp as *its* backend connection.

1. In Open WebUI, create a **Workspace → Model** preset, attach the
   knowledge collections and tools you want, and note its model id
   (also listable via `GET /api/models`).
2. Create an API key: **Settings → Account → API keys** (an admin may need to
   enable API keys under Admin Settings first).
3. Point the bridge at it:

```sh
LLM_API=http://openwebui:3000        # or wherever Open WebUI runs
CHAT_PATH=/api/chat/completions
LLM_API_KEY=sk-...
MODEL=signal-assistant               # the workspace model id from step 1
```

`EXTRA_BODY` lets you pass Open WebUI request extras without a model preset,
e.g. `EXTRA_BODY={"tool_ids": ["get_weather"]}`. Note that `SYSTEM_PROMPT`
is still injected by the bridge and combines with whatever system prompt the
workspace model defines — keep one of the two minimal to avoid them arguing.

## Notes

- Replies sent by the bridge sync to your other Signal devices like any
  message sent from a linked device.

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
| `LLAMA_API` | `http://localhost:8081` | OpenAI-compatible API base URL |
| `LLAMA_API_KEY` | empty | Bearer token, if your server requires one |
| `MODEL` | `default` | Model name (llama-server ignores it; Ollama needs it) |
| `SYSTEM_PROMPT` | short chat prompt | System prompt |
| `GROUP_TRIGGER` | `!ai` | Prefix required in groups; empty = answer all |
| `HISTORY_TURNS` | `20` | Exchanges kept per chat |
| `MAX_TOKENS` | `1024` | Max tokens per reply |
| `TEMPERATURE` | `0.7` | Sampling temperature |
| `RECEIVE_MODE` | `auto` | `auto` / `websocket` / `poll` |
| `TEXT_MODE` | `styled` | `styled` renders `*italic*` `**bold**` etc. in Signal |
| `NOTE_TO_SELF` | `true` | Reply in Note to Self |

## Notes

- **Tailscale on Synology:** if the bridge container needs to reach llama.cpp
  over a tailnet IP, remember the userspace-mode gotcha — containers can't
  reach tailnet IPs unless the `configure-host` workaround is applied on the
  NAS.
- Replies sent by the bridge sync to your other Signal devices like any
  message sent from a linked device.

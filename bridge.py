#!/usr/bin/env python3
"""Bridge between signal-cli-rest-api and a llama.cpp server.

Receives Signal messages (websocket when signal-cli-rest-api runs in
json-rpc mode, HTTP polling otherwise), forwards them to llama.cpp's
OpenAI-compatible /v1/chat/completions endpoint, and sends the answer
back over Signal. Keeps a rolling per-chat conversation history.
"""

import asyncio
import base64
import json
import logging
import os
from collections import defaultdict, deque

import httpx
import websockets

SIGNAL_API = os.environ.get("SIGNAL_API", "http://localhost:8080").rstrip("/")
SIGNAL_NUMBER = os.environ["SIGNAL_NUMBER"]  # e.g. +4917xxxxxxxx
# Any OpenAI-compatible backend: llama-server, Open WebUI, Ollama, ...
# LLAMA_API/LLAMA_API_KEY are accepted as legacy spellings of LLM_API/LLM_API_KEY.
LLM_API = (os.environ.get("LLM_API") or os.environ.get("LLAMA_API", "http://localhost:8081")).rstrip("/")
LLM_API_KEY = os.environ.get("LLM_API_KEY") or os.environ.get("LLAMA_API_KEY", "")
CHAT_PATH = os.environ.get("CHAT_PATH", "/v1/chat/completions")  # Open WebUI: /api/chat/completions
EXTRA_BODY = json.loads(os.environ.get("EXTRA_BODY", "{}"))  # merged into the request, e.g. {"tool_ids": [...]}
MODEL = os.environ.get("MODEL", "default")  # llama-server ignores this; Open WebUI/Ollama require it
SYSTEM_PROMPT = os.environ.get(
    "SYSTEM_PROMPT",
    "You are a helpful assistant reachable via Signal. "
    "Keep answers concise and conversational; this is a chat, not a document.",
)
HISTORY_TURNS = int(os.environ.get("HISTORY_TURNS", "20"))
MAX_TOKENS = int(os.environ.get("MAX_TOKENS", "1024"))
TEMPERATURE = float(os.environ.get("TEMPERATURE", "0.7"))
GROUP_TRIGGER = os.environ.get("GROUP_TRIGGER", "!ai")  # empty string = answer every group message
RECEIVE_MODE = os.environ.get("RECEIVE_MODE", "auto")  # auto | websocket | poll
TEXT_MODE = os.environ.get("TEXT_MODE", "styled")  # styled = render *italic* **bold** `mono`
MAX_MESSAGE_CHARS = int(os.environ.get("MAX_MESSAGE_CHARS", "1900"))  # Signal rejects ~2000+; longer replies are split
NOTE_TO_SELF = os.environ.get("NOTE_TO_SELF", "true").lower() == "true"

log = logging.getLogger("bridge")

histories: dict[str, deque] = defaultdict(lambda: deque(maxlen=HISTORY_TURNS * 2))
chat_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


def parse_envelope(raw: str):
    """Return (chat_id, sender_name, text) for messages we should answer, else None."""
    envelope = json.loads(raw).get("envelope") or {}
    sender = envelope.get("sourceNumber") or envelope.get("sourceUuid") or envelope.get("source")
    name = envelope.get("sourceName") or sender or "?"
    data = envelope.get("dataMessage")

    if not data:
        # "Note to Self" from your phone arrives as a sync message, handy for testing.
        sent = (envelope.get("syncMessage") or {}).get("sentMessage") or {}
        if (
            NOTE_TO_SELF
            and sent.get("message")
            and not sent.get("groupInfo")
            and sent.get("destinationNumber") == SIGNAL_NUMBER
        ):
            return SIGNAL_NUMBER, "me", sent["message"]
        return None  # receipts, typing events, reactions, ...

    text = data.get("message")
    if not text:
        return None  # attachment-only, reaction, remote delete, ...

    group_id = (data.get("groupInfo") or {}).get("groupId")
    if group_id:
        # Received groupId is the internal id; sending needs "group." + base64(internal id).
        chat_id = "group." + base64.b64encode(group_id.encode()).decode()
        if GROUP_TRIGGER:
            if not text.lower().startswith(GROUP_TRIGGER.lower()):
                return None
            text = text[len(GROUP_TRIGGER):].strip()
            if not text:
                return None
        return chat_id, name, text

    if not sender or sender == SIGNAL_NUMBER:
        return None
    return sender, name, text


async def send_message(client: httpx.AsyncClient, recipient: str, text: str):
    r = await client.post(
        f"{SIGNAL_API}/v2/send",
        json={
            "number": SIGNAL_NUMBER,
            "recipients": [recipient],
            "message": text,
            "text_mode": TEXT_MODE,
        },
    )
    if r.is_error:
        log.error("send to %s failed (%s): %s", recipient, r.status_code, r.text[:500])
    r.raise_for_status()


def chunk_text(text: str, limit: int) -> list[str]:
    """Split into <=limit chunks, preferring newline, then word boundaries."""
    chunks = []
    while len(text) > limit:
        cut = text.rfind("\n", limit // 2, limit)
        if cut == -1:
            cut = text.rfind(" ", limit // 2, limit)
        if cut == -1:
            cut = limit
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        chunks.append(text)
    return chunks


async def send_reply(client: httpx.AsyncClient, recipient: str, text: str):
    """Send text in Signal-sized chunks; log failures instead of raising."""
    try:
        for chunk in chunk_text(text, MAX_MESSAGE_CHARS):
            await send_message(client, recipient, chunk)
    except httpx.HTTPError:
        log.exception("sending reply to %s failed", recipient)


async def set_typing(client: httpx.AsyncClient, recipient: str, on: bool):
    try:
        await client.request(
            "PUT" if on else "DELETE",
            f"{SIGNAL_API}/v1/typing-indicator/{SIGNAL_NUMBER}",
            json={"recipient": recipient},
        )
    except httpx.HTTPError:
        pass  # cosmetic only; not supported for every recipient type


async def complete(client: httpx.AsyncClient, messages: list[dict]) -> str:
    headers = {"Authorization": f"Bearer {LLM_API_KEY}"} if LLM_API_KEY else {}
    r = await client.post(
        f"{LLM_API}{CHAT_PATH}",
        headers=headers,
        json={
            "model": MODEL,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *messages],
            "max_tokens": MAX_TOKENS,
            "temperature": TEMPERATURE,
            **EXTRA_BODY,
        },
        timeout=httpx.Timeout(600, connect=10),
    )
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()


async def handle(client: httpx.AsyncClient, chat_id: str, name: str, text: str):
    if text.strip().lower() == "!reset":
        histories.pop(chat_id, None)
        await send_reply(client, chat_id, "History cleared.")
        return

    async with chat_locks[chat_id]:
        history = histories[chat_id]
        is_group = chat_id.startswith("group.")
        history.append({"role": "user", "content": f"{name}: {text}" if is_group else text})
        await set_typing(client, chat_id, True)
        try:
            reply = await complete(client, list(history))
        except Exception as e:
            log.exception("LLM request failed")
            history.pop()
            await set_typing(client, chat_id, False)
            await send_reply(client, chat_id, f"[error] model request failed: {e}")
            return
        if not reply:
            reply = "[the model returned an empty reply]"
        history.append({"role": "assistant", "content": reply})
        await set_typing(client, chat_id, False)
        await send_reply(client, chat_id, reply)


def dispatch(client: httpx.AsyncClient, raw: str):
    try:
        parsed = parse_envelope(raw)
    except Exception:
        log.exception("unparseable envelope: %.200s", raw)
        return
    if not parsed:
        return
    chat_id, name, text = parsed
    log.info("[%s] %s: %.120s", chat_id, name, text)
    asyncio.create_task(handle(client, chat_id, name, text))


async def receive_websocket(client: httpx.AsyncClient):
    url = SIGNAL_API.replace("http", "ws", 1) + f"/v1/receive/{SIGNAL_NUMBER}"
    log.info("receiving via websocket %s", url)
    # Iterating websockets.connect() reconnects on transient errors and
    # raises on fatal ones (e.g. HTTP 400 when the server isn't in json-rpc mode).
    async for ws in websockets.connect(url, ping_interval=30, max_size=2**24):
        try:
            log.info("websocket connected")
            async for raw in ws:
                dispatch(client, raw)
        except websockets.ConnectionClosed:
            log.warning("websocket closed, reconnecting in 3s")
            await asyncio.sleep(3)


async def receive_poll(client: httpx.AsyncClient):
    log.info("receiving via HTTP polling %s/v1/receive/%s", SIGNAL_API, SIGNAL_NUMBER)
    while True:
        try:
            r = await client.get(
                f"{SIGNAL_API}/v1/receive/{SIGNAL_NUMBER}",
                params={"timeout": 20},
                timeout=60,
            )
            r.raise_for_status()
            for item in r.json():
                dispatch(client, item if isinstance(item, str) else json.dumps(item))
        except Exception:
            log.exception("receive poll failed, retrying in 5s")
            await asyncio.sleep(5)
        await asyncio.sleep(1)


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    async with httpx.AsyncClient(timeout=30) as client:
        if RECEIVE_MODE == "poll":
            await receive_poll(client)
        elif RECEIVE_MODE == "websocket":
            await receive_websocket(client)
        else:
            try:
                await receive_websocket(client)
            except Exception as e:
                log.warning(
                    "websocket receive unavailable (%s); falling back to polling. "
                    "Run signal-cli-rest-api with MODE=json-rpc for websocket receive.",
                    e,
                )
                await receive_poll(client)


if __name__ == "__main__":
    asyncio.run(main())

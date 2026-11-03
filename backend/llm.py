"""Thin client for the local Ollama server (chat + embeddings)."""
import json
import re

import httpx
import numpy as np

import config
import models

_THINK_RE = re.compile(r"<think>.*?</think>", re.S)


def _payload(messages, model, json_mode, num_ctx, temperature, stream, max_tokens):
    s = config.get()
    model = model or s["llm_model"]
    models.wait_ready(model)  # just chosen in Ajustes and still downloading
    payload = {
        "model": model,
        "messages": messages,
        "stream": stream,
        "think": False,
        "keep_alive": "10m",
        # A token cap + repeat penalty stop the model from looping forever (seen in JSON mode).
        "options": {"num_ctx": num_ctx or s["llm_ctx"], "temperature": temperature,
                    "num_predict": max_tokens, "repeat_penalty": 1.15},
    }
    if json_mode:
        payload["format"] = "json"
    return s["ollama_url"], payload


def chat(messages, model=None, json_mode=False, num_ctx=None, temperature=0.3, timeout=600, max_tokens=2048):
    """In json_mode returns a dict; unparseable (e.g. truncated) output comes back as {"_raw": text}."""
    url, payload = _payload(messages, model, json_mode, num_ctx, temperature, False, max_tokens)
    r = httpx.post(f"{url}/api/chat", json=payload, timeout=timeout)
    r.raise_for_status()
    content = _THINK_RE.sub("", r.json()["message"]["content"]).strip()
    if json_mode:
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            m = re.search(r"\{.*\}", content, re.S)
            try:
                return json.loads(m.group(0)) if m else {"_raw": content}
            except json.JSONDecodeError:
                return {"_raw": content}
    return content


def chat_stream(messages, on_delta, model=None, num_ctx=None, temperature=0.3, timeout=900, max_tokens=4096):
    """Streams tokens to on_delta(text) and returns the full response."""
    url, payload = _payload(messages, model, False, num_ctx, temperature, True, max_tokens)
    out = []
    with httpx.stream("POST", f"{url}/api/chat", json=payload, timeout=timeout) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line:
                continue
            msg = json.loads(line)
            delta = msg.get("message", {}).get("content", "")
            if delta:
                out.append(delta)
                on_delta(delta)
            if msg.get("done"):
                break
    return _THINK_RE.sub("", "".join(out)).strip()


def stream(messages, model=None, num_ctx=None, temperature=0.3, timeout=900, max_tokens=2048):
    """Generator of text deltas (for HTTP streaming)."""
    url, payload = _payload(messages, model, False, num_ctx, temperature, True, max_tokens)
    with httpx.stream("POST", f"{url}/api/chat", json=payload, timeout=timeout) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line:
                continue
            msg = json.loads(line)
            delta = msg.get("message", {}).get("content", "")
            if delta:
                yield delta
            if msg.get("done"):
                break


def embed(texts):
    """Returns an L2-normalized float32 matrix, one row per text."""
    if not texts:
        return np.zeros((0, 0), dtype=np.float32)
    s = config.get()
    models.wait_ready(s["embed_model"])
    r = httpx.post(f"{s['ollama_url']}/api/embed", json={"model": s["embed_model"], "input": texts}, timeout=300)
    r.raise_for_status()
    m = np.asarray(r.json()["embeddings"], dtype=np.float32)
    m /= np.linalg.norm(m, axis=1, keepdims=True) + 1e-9
    return m


def available():
    try:
        r = httpx.get(f"{config.get()['ollama_url']}/api/tags", timeout=3)
        return [m["name"] for m in r.json().get("models", [])]
    except Exception:
        return None

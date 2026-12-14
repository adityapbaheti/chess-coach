"""Free LLM access: Groq free tier first, local Ollama as fallback. Never raises to callers:
`ask()` returns None when no model is available so the app can fall back to templates."""
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / "data" / "config.json"
DEFAULTS = {
    "groq_key": "",
    "groq_model": "openai/gpt-oss-120b",
    "ollama_url": "http://localhost:11434",
    "ollama_model": "gemma3:4b",
}

_groq_cooldown_until = 0.0  # set after a 429 so we don't hammer the free tier


def config():
    cfg = dict(DEFAULTS)
    if CONFIG.exists():
        try:
            cfg.update(json.loads(CONFIG.read_text()))
        except json.JSONDecodeError:
            pass
    if os.environ.get("GROQ_API_KEY"):
        cfg["groq_key"] = os.environ["GROQ_API_KEY"]
    return cfg


def save_config(**changes):
    cfg = config()
    cfg.update({k: v for k, v in changes.items() if k in DEFAULTS})
    CONFIG.parent.mkdir(exist_ok=True)
    CONFIG.write_text(json.dumps(cfg, indent=2))
    CONFIG.chmod(0o600)


def _post(url, payload, headers, timeout):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "chess-coach/0.1", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _groq(messages, want_json, cfg, effort="low"):
    global _groq_cooldown_until
    if not cfg["groq_key"] or time.time() < _groq_cooldown_until:
        return None
    payload = {"model": cfg["groq_model"], "messages": messages, "temperature": 0.5,
               "max_completion_tokens": 3000, "reasoning_effort": effort}
    if want_json:
        payload["response_format"] = {"type": "json_object"}
    headers = {"Authorization": "Bearer " + cfg["groq_key"]}
    for attempt in range(2):
        try:
            out = _post("https://api.groq.com/openai/v1/chat/completions", payload, headers, 60)
            return out["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as e:
            if e.code == 429:
                retry = e.headers.get("retry-after")
                _groq_cooldown_until = time.time() + (float(retry) if retry and retry.replace(".", "").isdigit() else 60)
                return None
            if e.code == 400 and attempt == 0:
                # model may not accept one of the optional knobs; retry plain
                payload.pop("reasoning_effort", None)
                payload.pop("response_format", None)
                continue
            return None
        except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError):
            return None
    return None


def _ollama(messages, want_json, cfg, effort=None):
    payload = {"model": cfg["ollama_model"], "messages": messages, "stream": False,
               "options": {"temperature": 0.5, "num_ctx": 8192}}
    if want_json:
        payload["format"] = "json"
    try:
        out = _post(cfg["ollama_url"].rstrip("/") + "/api/chat", payload, {}, 180)
        return out["message"]["content"]
    except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError, ConnectionError):
        return None


def parse_json(text):
    if text is None:
        return None
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, flags=re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                return None
    return None


def ask(system, user, want_json=False, history=None, effort="low"):
    """Returns (text_or_obj, provider) or (None, None)."""
    cfg = config()
    messages = [{"role": "system", "content": system}] + (history or []) + [{"role": "user", "content": user}]
    for name, fn in (("groq", _groq), ("ollama", _ollama)):
        text = fn(messages, want_json, cfg, effort)
        if text is None:
            continue
        if want_json:
            obj = parse_json(text)
            if obj is not None:
                return obj, name
            continue
        return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip(), name
    return None, None


def status():
    cfg = config()
    groq = bool(cfg["groq_key"])
    ollama, models = False, []
    try:
        with urllib.request.urlopen(cfg["ollama_url"].rstrip("/") + "/api/tags", timeout=2) as r:
            models = [m["name"] for m in json.loads(r.read().decode()).get("models", [])]
            ollama = True
    except Exception:
        pass
    return {
        "groq": groq,
        "groq_cooling_down": time.time() < _groq_cooldown_until,
        "ollama": ollama,
        "ollama_model": cfg["ollama_model"],
        "ollama_model_ready": any(m.split(":")[0] == cfg["ollama_model"].split(":")[0] and
                                  (":" not in cfg["ollama_model"] or m == cfg["ollama_model"]) for m in models),
    }

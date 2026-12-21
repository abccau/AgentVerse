import httpx
from typing import Optional

_cached_available_model: Optional[str] = None


async def get_available_ollama_model(client: httpx.AsyncClient, url: str) -> Optional[str]:
    """Auto-detects the first available model installed in local Ollama."""
    global _cached_available_model
    if _cached_available_model:
        return _cached_available_model
    try:
        resp = await client.get(f"{url}/api/tags", timeout=5.0)
        if resp.status_code == 200:
            models = resp.json().get("models", [])
            if models:
                _cached_available_model = models[0].get("name")
                print(f"[Ollama] Auto-detected installed model: {_cached_available_model}")
                return _cached_available_model
    except Exception:
        pass
    return None


async def generate(
    prompt: str,
    model: str = "qwen3:8b",
    options: Optional[dict] = None,
    json_mode: bool = False,
    url: str = "http://localhost:11434",
    raise_on_error: bool = False,
    think: Optional[bool] = None,
) -> str:
    """
    Sends a generation request to Ollama.
    If the requested model is not found, falls back to an installed model.
    Disables extended thinking by default on qwen3 models for responsive local latency.
    When raise_on_error=True, raises exceptions instead of returning mock text.
    """
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
    }
    if options:
        payload["options"] = options
    if json_mode:
        payload["format"] = "json"
    if think is not None:
        payload["think"] = think
    elif model.lower().startswith("qwen3"):
        payload["think"] = False

    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(f"{url}/api/generate", json=payload, timeout=300)

            # Retry without 'think' if an older Ollama version or model rejects it
            if resp.status_code == 400 and "think" in payload:
                payload.pop("think", None)
                resp = await client.post(f"{url}/api/generate", json=payload, timeout=300)

            # If the requested model doesn't exist, try auto-detected installed model
            if resp.status_code == 404:
                installed_model = await get_available_ollama_model(client, url)
                if installed_model and installed_model != model:
                    payload["model"] = installed_model
                    resp = await client.post(f"{url}/api/generate", json=payload, timeout=300)

            resp.raise_for_status()
            return resp.json().get("response", "").strip()
    except Exception as e:
        if raise_on_error:
            raise RuntimeError(f"LLM generation failed ({url}): {e}") from e
        # Fallback for legacy worker testing without actual Ollama running
        return f"[MOCK LLM] response for: {prompt[:30]}... (Error: {str(e)[:40]})"

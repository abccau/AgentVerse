"""Async LLM generation service using locally hosted Ollama (no mock or cloud fallback)."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import httpx

from .prompt_templates import RAG_SYSTEM_PROMPT, build_grounded_prompt

logger = logging.getLogger("agentverse.rag.generation")


class LLMServiceError(RuntimeError):
    """Raised when local LLM generation fails."""

    def __init__(self, message: str, status_code: int = 503):
        super().__init__(message)
        self.status_code = status_code


class LLMService:
    """Generates strictly grounded answers via a local Ollama instance."""

    def __init__(
        self,
        ollama_url: str,
        model: str = "qwen3:8b",
        timeout_s: float = 120.0,
        temperature: float = 0.1,
        max_tokens: int = 1024,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        think: Optional[bool] = None,
    ):
        self.ollama_url = ollama_url.rstrip("/")
        self.model = model.strip()
        self.timeout_s = timeout_s
        self.temperature = temperature
        self.max_tokens = max_tokens
        self._transport = transport
        self.think = think

    def _client(self, timeout: Optional[float] = None) -> httpx.AsyncClient:
        total = timeout or self.timeout_s
        return httpx.AsyncClient(
            timeout=httpx.Timeout(timeout=total, connect=min(5.0, total)),
            transport=self._transport,
            trust_env=False,  # Keep private LAN traffic off external proxies
        )

    @staticmethod
    def _model_is_present(installed: List[str], target: str) -> bool:
        t = target.strip().lower()
        t_base = t.split(":", 1)[0]
        for m in installed:
            ml = m.strip().lower()
            if ml == t:
                return True
            if ":" not in t and ml == f"{t_base}:latest":
                return True
        return False

    async def check_health(self) -> Dict[str, Any]:
        """Check Ollama connectivity and whether the configured generation model is installed."""
        try:
            async with self._client(timeout=5.0) as client:
                resp = await client.get(f"{self.ollama_url}/api/tags")
                resp.raise_for_status()
                models = [m.get("name", "") for m in resp.json().get("models", [])]
                return {
                    "reachable": True,
                    "url": self.ollama_url,
                    "model": self.model,
                    "model_available": self._model_is_present(models, self.model),
                    "installed_models": models,
                }
        except httpx.TimeoutException:
            return {
                "reachable": False,
                "url": self.ollama_url,
                "model": self.model,
                "model_available": False,
                "error": f"Timed out connecting to Ollama at {self.ollama_url}",
            }
        except Exception as exc:
            return {
                "reachable": False,
                "url": self.ollama_url,
                "model": self.model,
                "model_available": False,
                "error": f"Cannot reach Ollama at {self.ollama_url}: {exc}",
            }

    async def generate_grounded_answer(
        self,
        query: str,
        formatted_context: str,
        system_prompt: str = RAG_SYSTEM_PROMPT,
        memory_block: str = "",
    ) -> str:
        """Generate an answer grounded strictly in formatted_context via Ollama."""
        if not formatted_context or not formatted_context.strip():
            raise LLMServiceError("Cannot generate grounded answer without retrieved context.", status_code=400)

        user_prompt = build_grounded_prompt(query=query, formatted_context=formatted_context)
        if memory_block and memory_block.strip():
            user_prompt = (
                "Conversation history (for resolving pronouns/follow-ups ONLY — NOT authoritative "
                "evidence for document facts):\n"
                f"{memory_block.strip()}\n\n"
                f"{user_prompt}"
            )
        options = {
            "temperature": self.temperature,
            "num_predict": self.max_tokens,
        }

        chat_payload: Dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "options": options,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if self.think is not None:
            chat_payload["think"] = self.think
        elif self.model.lower().startswith("qwen3"):
            chat_payload["think"] = False

        async with self._client() as client:
            try:
                resp = await client.post(
                    f"{self.ollama_url}/api/chat",
                    json=chat_payload,
                )
                if resp.status_code == 400 and "think" in chat_payload:
                    chat_payload.pop("think", None)
                    resp = await client.post(
                        f"{self.ollama_url}/api/chat",
                        json=chat_payload,
                    )
                if resp.status_code == 404:
                    body_lower = (resp.text or "").lower()
                    if "model" in body_lower and "not found" in body_lower:
                        raise LLMServiceError(
                            f"Generation model '{self.model}' is not installed in Ollama at {self.ollama_url}. "
                            f"Run: ollama pull {self.model}",
                            status_code=503,
                        )
                    return await self._generate_fallback_endpoint(client, system_prompt, user_prompt, options)

                if resp.status_code == 500 and (
                    "cuda error" in (resp.text or "").lower()
                    or "0xc0000409" in (resp.text or "").lower()
                    or "out of memory" in (resp.text or "").lower()
                ):
                    logger.warning(
                        "Ollama CUDA/memory crash for model '%s'; retrying on CPU (num_gpu=0).",
                        self.model,
                    )
                    cpu_payload = dict(chat_payload)
                    cpu_payload["options"] = {**options, "num_gpu": 0}
                    resp = await client.post(f"{self.ollama_url}/api/chat", json=cpu_payload)

                if resp.status_code >= 400:
                    raise LLMServiceError(
                        f"Ollama generation request failed (HTTP {resp.status_code}): {resp.text[:300]}",
                        status_code=503,
                    )

                data = resp.json()
                answer = (data.get("message", {}) or {}).get("content", "")
                answer = (answer or "").strip()
                if not answer:
                    raise LLMServiceError(
                        f"Ollama model '{self.model}' returned an empty response.",
                        status_code=502,
                    )
                return answer
            except LLMServiceError:
                raise
            except httpx.TimeoutException as exc:
                raise LLMServiceError(
                    f"Timed out waiting for Ollama model '{self.model}' at {self.ollama_url}.",
                    status_code=504,
                ) from exc
            except httpx.ConnectError as exc:
                raise LLMServiceError(
                    f"Unable to connect to Ollama at {self.ollama_url}. Ensure Ollama is running on the private LAN.",
                    status_code=503,
                ) from exc
            except Exception as exc:
                raise LLMServiceError(f"LLM generation error: {exc}", status_code=502) from exc

    async def _generate_fallback_endpoint(
        self,
        client: httpx.AsyncClient,
        system_prompt: str,
        user_prompt: str,
        options: Dict[str, Any],
    ) -> str:
        """Fallback to Ollama /api/generate if /api/chat is unavailable."""
        resp = await client.post(
            f"{self.ollama_url}/api/generate",
            json={
                "model": self.model,
                "system": system_prompt,
                "prompt": user_prompt,
                "stream": False,
                "options": options,
            },
        )
        if resp.status_code == 404:
            raise LLMServiceError(
                f"Generation model '{self.model}' is not installed in Ollama at {self.ollama_url}. "
                f"Run: ollama pull {self.model}",
                status_code=503,
            )
        if resp.status_code >= 400:
            raise LLMServiceError(
                f"Ollama /api/generate failed (HTTP {resp.status_code}): {resp.text[:300]}",
                status_code=503,
            )
        answer = (resp.json().get("response") or "").strip()
        if not answer:
            raise LLMServiceError(f"Ollama model '{self.model}' returned an empty response.", status_code=502)
        return answer

"""Async embedding generation via locally hosted Ollama (nomic-embed-text)."""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, List, Optional

import httpx

logger = logging.getLogger("agentverse.rag.embeddings")


class EmbeddingServiceError(RuntimeError):
    """Raised when local embedding generation fails or returns invalid vectors."""

    def __init__(self, message: str, status_code: int = 503):
        super().__init__(message)
        self.status_code = status_code


def validate_embedding(vector: Any, expected_dim: Optional[int] = None) -> List[float]:
    """Validate that an embedding is a non-empty list of finite numeric values."""
    if not isinstance(vector, list) or not vector:
        raise EmbeddingServiceError("Embedding model returned an empty or non-list vector.", status_code=502)

    cleaned: List[float] = []
    for val in vector:
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise EmbeddingServiceError("Embedding vector contains non-numeric values.", status_code=502)
        fval = float(val)
        if not math.isfinite(fval):
            raise EmbeddingServiceError("Embedding vector contains NaN or infinite values.", status_code=502)
        cleaned.append(fval)

    if expected_dim is not None and len(cleaned) != expected_dim:
        raise EmbeddingServiceError(
            f"Embedding dimension mismatch: expected {expected_dim}, received {len(cleaned)}.",
            status_code=502,
        )

    # Reject all-zero degenerate vectors
    if all(v == 0.0 for v in cleaned):
        raise EmbeddingServiceError("Embedding model returned a zero vector.", status_code=502)

    return cleaned


class EmbeddingService:
    """Generates validated vector embeddings using a local Ollama instance."""

    def __init__(
        self,
        ollama_url: str,
        model: str = "nomic-embed-text",
        timeout_s: float = 60.0,
        batch_size: int = 16,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.ollama_url = ollama_url.rstrip("/")
        self.model = model.strip()
        self.timeout_s = timeout_s
        self.batch_size = max(1, batch_size)
        self._transport = transport
        self._detected_dim: Optional[int] = None

    @property
    def detected_dimension(self) -> Optional[int]:
        return self._detected_dim

    def _client(self, timeout: Optional[float] = None) -> httpx.AsyncClient:
        total = timeout or self.timeout_s
        return httpx.AsyncClient(
            timeout=httpx.Timeout(timeout=total, connect=min(5.0, total)),
            transport=self._transport,
            trust_env=False,  # Never route private LAN payloads through HTTP proxies
        )

    async def check_health(self) -> Dict[str, Any]:
        """Check Ollama connectivity and whether the configured embedding model is installed."""
        try:
            async with self._client(timeout=5.0) as client:
                resp = await client.get(f"{self.ollama_url}/api/tags")
                resp.raise_for_status()
                models = [m.get("name", "") for m in resp.json().get("models", [])]
                available = self._model_is_present(models, self.model)
                return {
                    "reachable": True,
                    "url": self.ollama_url,
                    "model": self.model,
                    "model_available": available,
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

    async def embed_texts(self, texts: List[str]) -> List[List[float]]:
        """Generate embeddings for a list of non-empty texts in batches."""
        if not texts:
            return []
        for idx, t in enumerate(texts):
            if not isinstance(t, str) or not t.strip():
                raise EmbeddingServiceError(f"Cannot embed empty text at batch index {idx}.", status_code=400)

        all_vectors: List[List[float]] = []
        async with self._client() as client:
            for start in range(0, len(texts), self.batch_size):
                batch = texts[start : start + self.batch_size]
                is_last_batch = (start + self.batch_size) >= len(texts)
                # Unload the embedding model after the final batch so small GPUs
                # (e.g. 6 GB VRAM) have headroom to load the answer LLM next.
                batch_vectors = await self._embed_batch(
                    client, batch, keep_alive=0 if is_last_batch else None
                )
                for vec in batch_vectors:
                    validated = validate_embedding(vec, expected_dim=self._detected_dim)
                    if self._detected_dim is None:
                        self._detected_dim = len(validated)
                        logger.info(
                            "Detected embedding dimension %d for model '%s'",
                            self._detected_dim,
                            self.model,
                        )
                    all_vectors.append(validated)

        return all_vectors

    async def embed_query(self, query: str) -> List[float]:
        """Generate a single validated embedding vector for a user query."""
        if not query or not query.strip():
            raise EmbeddingServiceError("Query text cannot be empty.", status_code=400)
        vectors = await self.embed_texts([query.strip()])
        return vectors[0]

    async def _embed_batch(
        self,
        client: httpx.AsyncClient,
        batch: List[str],
        keep_alive: Optional[int] = None,
    ) -> List[Any]:
        """Call Ollama /api/embed (preferred) with fallback to legacy /api/embeddings."""
        try:
            payload: Dict[str, Any] = {"model": self.model, "input": batch}
            if keep_alive is not None:
                payload["keep_alive"] = keep_alive
            resp = await client.post(
                f"{self.ollama_url}/api/embed",
                json=payload,
            )
            if resp.status_code == 404:
                body_text = (resp.text or "").lower()
                # Older Ollama versions don't have /api/embed; missing model also returns 404
                if "model" in body_text and "not found" in body_text:
                    raise EmbeddingServiceError(
                        f"Embedding model '{self.model}' is not installed in Ollama at {self.ollama_url}. "
                        f"Run: ollama pull {self.model}",
                        status_code=503,
                    )
                return await self._embed_legacy_sequential(client, batch)

            if resp.status_code >= 400:
                raise EmbeddingServiceError(
                    f"Ollama embedding request failed (HTTP {resp.status_code}): {resp.text[:300]}",
                    status_code=503,
                )

            data = resp.json()
            embeddings = data.get("embeddings")
            if not isinstance(embeddings, list) or len(embeddings) != len(batch):
                raise EmbeddingServiceError(
                    f"Ollama returned invalid embeddings payload (expected {len(batch)} vectors).",
                    status_code=502,
                )
            return embeddings
        except EmbeddingServiceError:
            raise
        except httpx.TimeoutException as exc:
            raise EmbeddingServiceError(
                f"Timed out waiting for Ollama embedding model '{self.model}' at {self.ollama_url}.",
                status_code=504,
            ) from exc
        except httpx.ConnectError as exc:
            raise EmbeddingServiceError(
                f"Unable to connect to Ollama at {self.ollama_url}. Ensure Ollama is running on the private LAN.",
                status_code=503,
            ) from exc
        except Exception as exc:
            raise EmbeddingServiceError(f"Embedding generation error: {exc}", status_code=502) from exc

    async def _embed_legacy_sequential(self, client: httpx.AsyncClient, batch: List[str]) -> List[Any]:
        """Fallback for older Ollama versions exposing only POST /api/embeddings."""
        results: List[Any] = []
        for text in batch:
            resp = await client.post(
                f"{self.ollama_url}/api/embeddings",
                json={"model": self.model, "prompt": text},
            )
            if resp.status_code == 404:
                raise EmbeddingServiceError(
                    f"Embedding model '{self.model}' is not installed in Ollama at {self.ollama_url}. "
                    f"Run: ollama pull {self.model}",
                    status_code=503,
                )
            if resp.status_code >= 400:
                raise EmbeddingServiceError(
                    f"Ollama /api/embeddings failed (HTTP {resp.status_code}): {resp.text[:300]}",
                    status_code=503,
                )
            vec = resp.json().get("embedding")
            results.append(vec)
        return results

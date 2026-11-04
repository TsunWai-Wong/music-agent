"""Turn memories and queries into vectors.

EmbeddingGemma picks its behaviour from a text prefix, so queries and documents
must use different prompts. Sharing one hurts ranking without any error.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from ..monitoring import get_tracer

if TYPE_CHECKING:
    from src.config import Settings

logger = logging.getLogger(__name__)
tracer = get_tracer(__name__)

QUERY_PROMPT = "task: search result | query: {}"
DOCUMENT_PROMPT = "title: none | text: {}"


class Embedder:
    """The ONNX model, loaded once and reused."""

    def __init__(self, path: Path, max_tokens: int) -> None:
        """Load the model.

        Args:
            path: The folder holding model.onnx and tokenizer.json.
            max_tokens: Longer input is cut to this many tokens.
        """
        # Imported here because onnxruntime is slow to import.
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=max_tokens)
        self.session = ort.InferenceSession(
            str(path / "model.onnx"), providers=["CPUExecutionProvider"]
        )
        self.input_names = {inp.name for inp in self.session.get_inputs()}

    def encode_text(self, text: str, prompt: str = QUERY_PROMPT) -> np.ndarray:
        """Embed one string.

        Args:
            text: The text to embed.
            prompt: QUERY_PROMPT or DOCUMENT_PROMPT.

        Returns:
            The normalized vector.
        """
        with tracer.start_as_current_span(
            "embed_memory", openinference_span_kind="embedding"
        ) as span:
            span.set_input(text)
            encoded = self.tokenizer.encode(prompt.format(text))

            feed = {}
            if "input_ids" in self.input_names:
                feed["input_ids"] = np.array([encoded.ids], dtype=np.int64)
            if "attention_mask" in self.input_names:
                feed["attention_mask"] = np.array(
                    [encoded.attention_mask], dtype=np.int64
                )

            # Output 1 is the sentence embedding. Do not pool output 0 by hand.
            vector = self.session.run(None, feed)[1][0]
            return vector / np.linalg.norm(vector)


def format_pgvector(vector: Iterable[float]) -> str:
    """Render a vector as a pgvector literal."""
    return "[" + ",".join(str(float(x)) for x in vector) + "]"


def load_embedder(settings: Settings) -> Embedder | None:
    """Load the model, or return None if it is missing.

    Args:
        settings: Application settings.

    Returns:
        The embedder, or None. Memory still works without vector search.
    """
    path = settings.embedding_model_path
    try:
        return Embedder(path, settings.embedding_max_tokens)
    except Exception as error:
        logger.warning(
            "Memory embedder unavailable (%s: %s); falling back to keyword "
            "retrieval. Expected model files under %s",
            type(error).__name__,
            error,
            path,
        )
        return None

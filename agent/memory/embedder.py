"""Turning memories and queries into vectors.

The one subtlety: EmbeddingGemma selects its retrieval behaviour from a text
prefix rather than a task id, so a query and a stored document must NOT share
one. Embedding both sides under the same prompt degrades ranking quietly instead
of failing, which is why the caller picks the prompt at every call site.

Loading is deferred and failure is survivable: `load_embedder()` returns None
when the model files are absent and the store falls back to keyword retrieval.
A machine without the 1.2GB download still records and recalls memories.
"""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

from ..monitoring import get_tracer

logger = logging.getLogger(__name__)
tracer = get_tracer(__name__)

# Changing the model means changing vector(768) in schema.sql too, plus
# re-embedding every stored row — which is what embedding_model is for.
MODEL_NAME = "embeddinggemma-300m"

DEFAULT_MODEL_PATH = (
    Path(__file__).resolve().parent
    / "models"
    / "onnx-community"
    / "embeddinggemma-300m-ONNX"
)

MAX_TOKENS = 2048

QUERY_PROMPT = "task: search result | query: {}"
DOCUMENT_PROMPT = "title: none | text: {}"


class Embedder:
    """The ONNX model, loaded once and reused."""

    def __init__(self, path: str | Path = DEFAULT_MODEL_PATH) -> None:
        # Imported here, not at module scope: onnxruntime costs a noticeable
        # fraction of a second to import, and nothing that merely reads
        # memories should pay it.
        import onnxruntime as ort
        from tokenizers import Tokenizer

        path = Path(path)
        self.tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=MAX_TOKENS)
        self.session = ort.InferenceSession(
            str(path / "model.onnx"), providers=["CPUExecutionProvider"]
        )
        self.input_names = {inp.name for inp in self.session.get_inputs()}

    def encode_text(self, text: str, prompt: str = QUERY_PROMPT):
        """Embed one string. `prompt` selects the query or the document side."""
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

            # Output 1 is the model's own sentence embedding, taken after its
            # dense projection head — which is why it matches none of mean, CLS
            # or last-token pooling of output 0, and why pooling by hand would
            # be wrong. It already comes out L2-normalised.
            vector = self.session.run(None, feed)[1][0]
            return vector / np.linalg.norm(vector)


def format_pgvector(vector) -> str:
    """Render a vector in pgvector's literal form, for casting server-side.

    A string rather than a bound array, so nothing beyond psycopg is needed.
    """
    return "[" + ",".join(str(float(x)) for x in vector) + "]"


def load_embedder(path: str | Path = DEFAULT_MODEL_PATH) -> Embedder | None:
    """Load the model if it is present, and say so plainly if it is not.

    Returns None rather than raising: semantic search is an upgrade to memory
    retrieval, not a precondition for it.
    """
    try:
        return Embedder(path)
    except Exception as error:
        logger.warning(
            "Memory embedder unavailable (%s: %s); falling back to keyword "
            "retrieval. Expected model files under %s",
            type(error).__name__,
            error,
            path,
        )
        return None

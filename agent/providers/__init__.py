"""Model providers: neutral types, adapters and the fallback chain."""

from .base import (
    Attachment,
    ChatResponse,
    Message,
    Provider,
    ToolCall,
    ToolResult,
    UnsupportedFile,
    Usage,
)
from .errors import ErrorClass, classify_error
from .fallback import (
    AllModelsFailed,
    CooldownRecord,
    ModelChoice,
    ProviderUnavailable,
    load_chain,
)
from .gemini_provider import GeminiProvider
from .model_registry import ModelProviderRegistry, build_registry
from .openai_provider import OpenAIProvider

__all__ = [
    "AllModelsFailed",
    "Attachment",
    "ChatResponse",
    "CooldownRecord",
    "ErrorClass",
    "Message",
    "GeminiProvider",
    "ModelChoice",
    "ModelProviderRegistry",
    "OpenAIProvider",
    "Provider",
    "ProviderUnavailable",
    "ToolCall",
    "ToolResult",
    "UnsupportedFile",
    "Usage",
    "build_registry",
    "classify_error",
    "load_chain",
]

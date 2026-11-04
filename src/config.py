"""Load and validate settings from .env and config.toml."""

from enum import StrEnum
from pathlib import Path
from typing import Annotated

from pydantic import (
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    SecretStr,
    StringConstraints,
)
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

NonBlankStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class DeciderApi(StrEnum):
    """How a decider endpoint is addressed and its response wrapped."""

    SYSTEMONE = "systemone"
    CLOUDFLARE = "cloudflare"


class Settings(BaseSettings):
    """All application settings, typed and validated."""

    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parent.parent / ".env",
        toml_file=Path(__file__).resolve().parent.parent / "config.toml",
        env_ignore_empty=True,
        extra="ignore",
        frozen=True,
    )

    # From .env
    llm_provider: NonBlankStr
    llm_model: str | None = None
    llm_chain: list[dict[str, str | int | float | None]] | None = None
    openai_base_url: NonBlankStr
    openai_api_key: SecretStr
    openai_model: NonBlankStr
    gemini_api_key: SecretStr | None = None
    gemini_model: NonBlankStr
    embedding_model_name: NonBlankStr
    embedding_model_path: Path
    database_url: SecretStr | None = None
    phoenix_collector_endpoint: NonBlankStr
    server_model_id: NonBlankStr
    server_host: NonBlankStr
    server_port: PositiveInt
    server_max_kv_size: PositiveInt
    decider_url: str | None = None
    decider_api_key: SecretStr | None = None
    decider_api: DeciderApi
    decider_gateway_id: str | None = None
    evaluator_model: str | None = None

    # From config.toml
    agent_max_turns: PositiveInt
    context_keep_last_turns: NonNegativeInt
    context_compress_threshold: PositiveFloat
    context_skills_max_chars: PositiveInt
    context_skill_docs_max_chars: PositiveInt
    context_memories_max_chars: PositiveInt
    context_pins_max_chars: PositiveInt
    llm_max_attempts: PositiveInt
    llm_timeout_seconds: PositiveFloat
    llm_token_budget: PositiveInt
    llm_backoff_seconds: NonNegativeFloat
    llm_unavailable_rest_seconds: NonNegativeFloat
    llm_exhausted_rest_seconds: NonNegativeFloat
    skills_dir: Path
    skill_doc_max_chars: PositiveInt
    tool_output_max_chars: PositiveInt
    attempt_budget_max: PositiveInt
    attempt_budget_min: NonNegativeInt
    review_agent_name: NonBlankStr
    review_max_rounds: NonNegativeInt
    review_fail_open: bool
    subagent_max_turns: PositiveInt
    subagent_max_depth: NonNegativeInt
    subagent_max_workers: PositiveInt
    subagent_join_timeout_seconds: PositiveFloat
    browser_headless: bool
    browser_viewport_width: PositiveInt
    browser_viewport_height: PositiveInt
    browser_action_timeout_ms: PositiveInt
    browser_action_wait_ms: NonNegativeInt
    browser_input_wait_ms: NonNegativeInt
    browser_scroll_pixels: PositiveInt
    browser_page_text_chars: PositiveInt
    browser_element_name_chars: PositiveInt
    sandbox_image: NonBlankStr
    sandbox_user: NonBlankStr
    sandbox_timeout_seconds: PositiveInt
    sandbox_memory_limit: NonBlankStr
    sandbox_cpus: NonBlankStr
    sandbox_pids_limit: PositiveInt
    sandbox_tmpfs_size: NonBlankStr
    sandbox_network: bool
    sandbox_stdout_chars: PositiveInt
    sandbox_stderr_chars: PositiveInt
    memory_enabled: bool
    memory_default_user_id: NonBlankStr
    memory_search_limit: PositiveInt
    memory_neighbour_limit: PositiveInt
    memory_neighbour_threshold: NonNegativeFloat
    memory_max_candidates: PositiveInt
    memory_flush_every_turns: PositiveInt
    memory_max_age_seconds: PositiveFloat
    memory_max_events_per_flush: PositiveInt
    memory_max_text_chars: PositiveInt
    memory_injected_types: list[str]
    memory_min_inject_confidence: PositiveInt
    memory_ttl_days: dict[str, PositiveInt]
    memory_inferred_ttl_days: PositiveInt
    embedding_max_tokens: PositiveInt
    evaluator_timeout_seconds: PositiveFloat
    evaluator_max_attempts: PositiveInt
    evaluator_backoff_seconds: NonNegativeFloat
    tracing_project_name: NonBlankStr
    server_max_tokens: PositiveInt
    server_chat_temp: NonNegativeFloat
    server_chat_top_p: PositiveFloat
    server_chat_top_k: PositiveInt
    server_structured_temp: NonNegativeFloat
    server_tool_probes: list[str]

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Add config.toml as the lowest-priority source.

        Args:
            settings_cls: The settings class being loaded.
            init_settings: Values passed to the constructor.
            env_settings: Values from the process environment.
            dotenv_settings: Values from .env.
            file_secret_settings: Values from secret files, which are unused.

        Returns:
            The sources to read, highest priority first.
        """
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            TomlConfigSettingsSource(settings_cls),
        )

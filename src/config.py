"""Load and validate settings from .env and config.toml."""

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    Field,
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
KeyProfile = Annotated[list[PositiveFloat], Field(min_length=12, max_length=12)]
Fraction = Annotated[float, Field(ge=0, le=1)]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]
ImageKind = Literal["artist", "album", "song", "event", "other"]


class DeciderApi(StrEnum):
    """How a decider endpoint is addressed and its response wrapped."""

    SYSTEMONE = "systemone"
    CLOUDFLARE = "cloudflare"


class SkillScriptBackend(StrEnum):
    """Where skill scripts run."""

    HOST = "host"
    DOCKER = "docker"


class ToolRule(BaseModel):
    """A regex for tool calls, and why a match matters."""

    pattern: NonBlankStr
    reason: NonBlankStr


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
    openai_reasoning_effort: NonBlankStr | None = None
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
    skill_script_backend: SkillScriptBackend
    sandbox_proxy_url: NonBlankStr
    app_user_agent: NonBlankStr
    lastfm_api_key: SecretStr | None = None
    youtube_api_key: SecretStr | None = None
    spotify_client_id: str | None = None
    spotify_client_secret: SecretStr | None = None
    ticketmaster_api_key: SecretStr | None = None
    brave_search_api_key: SecretStr | None = None
    newsapi_key: SecretStr | None = None
    musicbrainz_base_url: NonBlankStr
    musicbrainz_web_url: NonBlankStr
    wikidata_sparql_url: NonBlankStr
    wiki_commons_api_url: NonBlankStr
    lastfm_base_url: NonBlankStr
    youtube_base_url: NonBlankStr
    youtube_watch_url: NonBlankStr
    ticketmaster_base_url: NonBlankStr
    brave_base_url: NonBlankStr
    newsapi_base_url: NonBlankStr
    itunes_base_url: NonBlankStr
    ffmpeg_path: NonBlankStr
    spotify_token_url: NonBlankStr
    spotify_api_url: NonBlankStr
    scheduler_webhook_url: str | None = None
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None
    telegram_api_url: NonBlankStr
    resend_api_key: SecretStr | None = None
    resend_from: str | None = None
    resend_to: str | None = None
    resend_api_url: NonBlankStr

    # From config.toml
    agent_max_steps: PositiveInt
    context_keep_last_runs: NonNegativeInt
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
    skill_script_commands: dict[
        NonBlankStr, Annotated[list[NonBlankStr], Field(min_length=1)]
    ]
    skill_script_timeout_seconds: PositiveInt
    skill_script_output_max_chars: PositiveInt
    skill_output_dir: Path
    user_env_dir: Path
    skill_script_base_env: list[NonBlankStr]
    skill_script_env: dict[str, list[NonBlankStr]]
    skill_script_network: list[NonBlankStr]
    prompts_dir: Path
    tool_output_max_chars: PositiveInt
    step_budget_max: PositiveInt
    step_budget_min: NonNegativeInt
    review_agent_name: NonBlankStr
    review_max_rounds: NonNegativeInt
    review_fail_open: bool
    tool_blocked_rules: list[ToolRule]
    tool_approval_rules: list[ToolRule]
    guard_enabled: bool
    guard_injection_threshold: Fraction
    guard_off_topic_threshold: Fraction
    guard_context_max_chars: PositiveInt
    grounding_pass_threshold: Fraction
    grounding_result_max_chars: PositiveInt
    grounding_enforce: bool
    grounding_max_rounds: NonNegativeInt
    subagent_max_steps: PositiveInt
    subagent_max_depth: NonNegativeInt
    subagent_max_workers: PositiveInt
    subagent_join_timeout_seconds: PositiveFloat
    appreciation_agent_name: NonBlankStr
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
    sandbox_script_commands: dict[
        NonBlankStr, Annotated[list[NonBlankStr], Field(min_length=1)]
    ]
    sandbox_run_dir: Path
    sandbox_max_runs: PositiveInt
    sandbox_uid_base: PositiveInt
    sandbox_memory_limit: NonBlankStr
    sandbox_cpus: NonBlankStr
    sandbox_pids_limit: PositiveInt
    sandbox_tmpfs_size: NonBlankStr
    sandbox_network_prefix: NonBlankStr
    memory_enabled: bool
    memory_default_user_id: NonBlankStr
    memory_search_limit: PositiveInt
    memory_search_threshold: NonNegativeFloat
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
    tracing_probe_timeout_s: PositiveFloat
    server_max_tokens: PositiveInt
    server_chat_temp: NonNegativeFloat
    server_chat_top_p: PositiveFloat
    server_chat_top_k: PositiveInt
    server_structured_temp: NonNegativeFloat
    server_tool_probes: list[str]
    http_timeout_s: PositiveFloat
    http_retries: NonNegativeInt
    http_backoff_s: NonNegativeFloat
    http_max_retry_wait_s: NonNegativeFloat
    cache_dir: Path
    cache_ttl_musicbrainz_s: NonNegativeInt
    cache_ttl_wikidata_s: NonNegativeInt
    cache_ttl_wiki_commons_s: NonNegativeInt
    cache_ttl_youtube_s: NonNegativeInt
    cache_ttl_lastfm_s: NonNegativeInt
    cache_ttl_ticketmaster_s: NonNegativeInt
    cache_ttl_brave_s: NonNegativeInt
    cache_ttl_newsapi_s: NonNegativeInt
    cache_ttl_itunes_s: NonNegativeInt
    rate_interval_musicbrainz_s: NonNegativeFloat
    rate_interval_wikidata_s: NonNegativeFloat
    rate_interval_wiki_commons_s: NonNegativeFloat
    rate_interval_youtube_s: NonNegativeFloat
    rate_interval_lastfm_s: NonNegativeFloat
    rate_interval_ticketmaster_s: NonNegativeFloat
    rate_interval_brave_s: NonNegativeFloat
    rate_interval_newsapi_s: NonNegativeFloat
    rate_interval_itunes_s: NonNegativeFloat
    rate_interval_web_s: NonNegativeFloat
    youtube_live_keywords: list[str]
    youtube_cover_keywords: list[str]
    youtube_official_keywords: list[str]
    youtube_other_keywords: list[str]
    wikidata_language: NonBlankStr
    wiki_commons_thumb_width: PositiveInt
    ticketmaster_page_size: PositiveInt
    search_music_type: NonBlankStr
    search_music_limit: PositiveInt
    credits_max_recordings: NonNegativeInt
    musicbrainz_page_size: Annotated[int, Field(ge=1, le=100)]
    spotify_page_size: Annotated[int, Field(ge=1, le=50)]
    spotify_items_per_call: Annotated[int, Field(ge=1, le=100)]
    spotify_search_limit: Annotated[int, Field(ge=1, le=10)]
    itunes_country: NonBlankStr
    itunes_search_limit: Annotated[int, Field(ge=1, le=200)]
    itunes_artwork_size: PositiveInt
    audio_low_cutoff_hz: PositiveFloat
    audio_mfcc_count: PositiveInt
    audio_key_major_profile: KeyProfile
    audio_key_minor_profile: KeyProfile
    audio_round_digits: NonNegativeInt
    audio_max_seconds: PositiveFloat
    audio_sample_rate: PositiveInt
    audio_analysis_version: NonBlankStr
    chart_scope: NonBlankStr
    chart_kind: NonBlankStr
    chart_limit: PositiveInt
    live_limit: PositiveInt
    live_query_word: NonBlankStr
    live_query_word_han: NonBlankStr
    covers_limit: PositiveInt
    cover_query_word: NonBlankStr
    covers_recording_checks: PositiveInt
    covers_max_recordings: NonNegativeInt
    concerts_limit: PositiveInt
    news_days: PositiveInt
    news_language: NonBlankStr
    news_limit: PositiveInt
    web_limit: PositiveInt
    image_limit: PositiveInt
    image_sources: dict[ImageKind, Annotated[list[NonBlankStr], Field(min_length=1)]]
    playback_queue_limit: PositiveInt
    playlist_songs_max: PositiveInt
    playlist_public: bool
    result_limit_max: PositiveInt
    youtube_fetch_size: PositiveInt
    news_fetch_size: PositiveInt
    news_source_trust: dict[str, NonNegativeInt]
    webpage_user_agent: NonBlankStr
    webpage_text_max_chars: PositiveInt
    fetch_webpage_max_chars: PositiveInt
    url_tracking_params: list[NonBlankStr]
    scheduler_tick_seconds: PositiveFloat
    scheduler_max_workers: PositiveInt
    scheduler_run_deadline_seconds: PositiveInt
    scheduler_lease_seconds: PositiveInt
    scheduler_tasks_path: Path
    scheduler_log_level: LogLevel
    scheduler_recent_messages: NonNegativeInt
    scheduler_recent_message_max_chars: PositiveInt
    scheduler_webpage_diff_context_lines: NonNegativeInt
    scheduler_webpage_diff_max_chars: PositiveInt
    scheduler_novelty_threshold: Fraction
    telegram_max_chars: PositiveInt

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

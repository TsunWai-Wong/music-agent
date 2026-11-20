"""Tests for the Telegram and Resend channels. Nothing is really sent."""

import pytest
from pydantic import SecretStr

from scheduler import ResendChannel, TelegramChannel, delivery
from src.config import Settings

Post = tuple[str, dict[str, str | list[str]], dict[str, str]]


@pytest.fixture
def posts(monkeypatch: pytest.MonkeyPatch) -> list[Post]:
    """Keep every post instead of sending it.

    Args:
        monkeypatch: Replaces the channels' post function.

    Returns:
        The posts, as (url, payload, headers), filled as channels send.
    """
    kept: list[Post] = []

    def _keep_post(
        url: str,
        payload: dict[str, str | list[str]],
        headers: dict[str, str],
        timeout: float,
    ) -> None:
        """Keep one post.

        Args:
            url: Where it would go.
            payload: The JSON body.
            headers: The headers.
            timeout: Ignored.
        """
        kept.append((url, payload, headers))

    monkeypatch.setattr(delivery, "_post_json", _keep_post)
    return kept


@pytest.fixture
def settings() -> Settings:
    """Return settings with a Telegram bot and a Resend account.

    Returns:
        The settings.
    """
    return Settings().model_copy(
        update={
            "telegram_bot_token": SecretStr("tok"),
            "telegram_chat_id": "42",
            "telegram_max_chars": 20,
            "resend_api_key": SecretStr("key"),
            "resend_from": "agent@example.com",
            "resend_to": "fan@example.com",
        }
    )


@pytest.mark.parametrize(
    ("body", "text"),
    [
        ("Top 10", "chart\n\nTop 10"),
        ("x" * 100, "chart\n\n" + "x" * 12 + "…"),
    ],
)
def test_telegram_sends_and_cuts_long_text(
    settings: Settings, posts: list[Post], body: str, text: str
) -> None:
    """Telegram gets the chat and the text, cut to telegram_max_chars.

    Args:
        settings: Settings with a bot.
        posts: The kept posts.
        body: The message text.
        text: The text Telegram should get.
    """
    TelegramChannel(settings).send_message("chart", body)

    [(url, payload, _)] = posts
    assert url == f"{settings.telegram_api_url}/bottok/sendMessage"
    assert payload == {"chat_id": "42", "text": text}


def test_resend_sends_email(settings: Settings, posts: list[Post]) -> None:
    """Resend gets the email and the API key.

    Args:
        settings: Settings with a Resend account.
        posts: The kept posts.
    """
    ResendChannel(settings).send_message("chart", "Top 10")

    [(url, payload, headers)] = posts
    assert url == settings.resend_api_url
    assert payload == {
        "from": "agent@example.com",
        "to": ["fan@example.com"],
        "subject": "chart",
        "text": "Top 10",
    }
    assert headers["Authorization"] == "Bearer key"


@pytest.mark.parametrize(
    ("channel", "field"),
    [
        (TelegramChannel, "telegram_bot_token"),
        (TelegramChannel, "telegram_chat_id"),
        (ResendChannel, "resend_api_key"),
        (ResendChannel, "resend_to"),
    ],
)
def test_missing_setting_fails_at_start(
    settings: Settings, channel: type[TelegramChannel | ResendChannel], field: str
) -> None:
    """A channel without one of its .env values fails when it is built.

    Args:
        settings: Settings with every value.
        channel: The channel class.
        field: The setting to remove.
    """
    with pytest.raises(ValueError, match="must be set"):
        channel(settings.model_copy(update={field: None}))

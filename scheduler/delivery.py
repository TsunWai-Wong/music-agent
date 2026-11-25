"""Where a delivered run's message goes."""

import json
import urllib.request
from collections.abc import Mapping, Sequence
from typing import Protocol

from src.config import Settings


class Channel(Protocol):
    """Sends one message somewhere."""

    def send_message(self, subject: str, body: str) -> None:
        """Send one message.

        Args:
            subject: The message subject.
            body: The message text.

        Raises:
            Exception: Sending failed. The runner logs it and goes on.
        """


class ConsoleChannel:
    """Prints messages. Use it for development and tests."""

    def send_message(self, subject: str, body: str) -> None:
        """Print one message.

        Args:
            subject: The message subject.
            body: The message text.
        """
        print(f"\n=== {subject} ===\n{body}\n", flush=True)


class WebhookChannel:
    """Posts {"text": ...} to a Slack-style webhook."""

    def __init__(self, settings: Settings) -> None:
        """Read the webhook URL now, so a missing one fails at start.

        Args:
            settings: Application settings.

        Raises:
            ValueError: SCHEDULER_WEBHOOK_URL is not set.
        """
        if not settings.scheduler_webhook_url:
            raise ValueError("SCHEDULER_WEBHOOK_URL is not set")
        self._url = settings.scheduler_webhook_url
        self._headers = {"User-Agent": settings.app_user_agent}
        self._timeout = settings.http_timeout_s

    def send_message(self, subject: str, body: str) -> None:
        """Post one message.

        Args:
            subject: The message subject.
            body: The message text.

        Raises:
            urllib.error.URLError: The request failed.
        """
        payload = {"text": f"*{subject}*\n{body}"}
        _post_json(self._url, payload, self._headers, self._timeout)


class TelegramChannel:
    """Sends messages from a Telegram bot. Long ones are cut short."""

    def __init__(self, settings: Settings) -> None:
        """Read the bot settings now, so a missing one fails at start.

        Args:
            settings: Application settings.

        Raises:
            ValueError: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is not set.
        """
        token = settings.telegram_bot_token
        if token is None or not settings.telegram_chat_id:
            raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set")
        self._url = (
            f"{settings.telegram_api_url}/bot{token.get_secret_value()}/sendMessage"
        )
        self._chat_id = settings.telegram_chat_id
        self._max_chars = settings.telegram_max_chars
        self._headers = {"User-Agent": settings.app_user_agent}
        self._timeout = settings.http_timeout_s

    def send_message(self, subject: str, body: str) -> None:
        """Send one message, cut to telegram_max_chars.

        Args:
            subject: The message subject.
            body: The message text.

        Raises:
            urllib.error.URLError: The request failed.
        """
        text = f"{subject}\n\n{body}"
        if len(text) > self._max_chars:
            text = text[: self._max_chars - 1] + "…"
        payload = {"chat_id": self._chat_id, "text": text}
        _post_json(self._url, payload, self._headers, self._timeout)


class ResendChannel:
    """Sends messages as plain-text email through Resend."""

    def __init__(self, settings: Settings) -> None:
        """Read the Resend settings now, so a missing one fails at start.

        Args:
            settings: Application settings.

        Raises:
            ValueError: RESEND_API_KEY, RESEND_FROM or RESEND_TO is not set.
        """
        key = settings.resend_api_key
        if key is None or not settings.resend_from or not settings.resend_to:
            raise ValueError("RESEND_API_KEY, RESEND_FROM and RESEND_TO must be set")
        self._url = settings.resend_api_url
        self._sender = settings.resend_from
        self._to = settings.resend_to
        self._headers = {
            "User-Agent": settings.app_user_agent,
            "Authorization": f"Bearer {key.get_secret_value()}",
        }
        self._timeout = settings.http_timeout_s

    def send_message(self, subject: str, body: str) -> None:
        """Send one email.

        Args:
            subject: The email subject.
            body: The email text.

        Raises:
            urllib.error.URLError: The request failed.
        """
        payload = {
            "from": self._sender,
            "to": [self._to],
            "subject": subject,
            "text": body,
        }
        _post_json(self._url, payload, self._headers, self._timeout)


def _post_json(
    url: str,
    payload: Mapping[str, str | Sequence[str]],
    headers: dict[str, str],
    timeout: float,
) -> None:
    """Post a JSON body and read the reply.

    Args:
        url: Where to post.
        payload: The JSON body.
        headers: Headers to send besides Content-Type.
        timeout: Seconds to wait.

    Raises:
        urllib.error.URLError: The request failed.
    """
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **headers},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        response.read()

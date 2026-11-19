"""Where a delivered run's message goes."""

import json
import urllib.request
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
        self._timeout = settings.http_timeout_s

    def send_message(self, subject: str, body: str) -> None:
        """Post one message.

        Args:
            subject: The message subject.
            body: The message text.

        Raises:
            urllib.error.URLError: The request failed.
        """
        payload = json.dumps({"text": f"*{subject}*\n{body}"}).encode()
        request = urllib.request.Request(
            self._url, data=payload, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=self._timeout) as response:
            response.read()

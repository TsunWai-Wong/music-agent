"""The HTTP client every adapter uses."""

import datetime as dt
import json
import logging
import time
from collections.abc import Callable, Mapping

import httpx

from src.core.cache import DiskCache, Fetched
from src.core.errors import ProviderError
from src.core.rate_limit import RateLimiter
from src.core.schema import JsonObject, parse_int

ParamValue = str | int | None


class HttpClient:
    """Calls one API with a timeout, retries, rate limit and disk cache."""

    def __init__(
        self,
        source: str,
        base_url: str,
        timeout_s: float,
        retries: int,
        backoff_s: float,
        max_retry_wait_s: float,
        limiter: RateLimiter,
        cache: DiskCache,
        ttl_s: int,
        headers: Mapping[str, str] | None = None,
        auth_params: Mapping[str, str] | None = None,
        blocked_reason: str | None = None,
        error_field: str | None = None,
        check_request: Callable[[httpx.Request], None] | None = None,
    ) -> None:
        """Set up the client.

        Args:
            source: The API's name, used in items, errors and the cache.
            base_url: The start of every request URL.
            timeout_s: The timeout of one attempt.
            retries: How many times to retry after the first attempt.
            backoff_s: The first wait between attempts. It doubles each time.
            max_retry_wait_s: The longest Retry-After to wait through. Past
                this, calls fail fast until the wait is over.
            limiter: Spaces out this API's requests.
            cache: Where responses are stored.
            ttl_s: How long responses stay fresh. 0 turns caching off.
            headers: Headers for every request, including any key.
            auth_params: Secret query values. Kept out of cache keys.
            blocked_reason: Set when the API can't be used, such as no key.
            error_field: A body field that marks an error sent with HTTP 200.
            check_request: Runs before every request, redirects included.
                It raises ProviderError to stop one.
        """
        self.source = source
        self._base_url = base_url.rstrip("/")
        self._retries = retries
        self._backoff_s = backoff_s
        self._max_retry_wait_s = max_retry_wait_s
        self._error_field = error_field
        self._paused_until = 0.0
        self._limiter = limiter
        self._cache = cache
        self._ttl_s = ttl_s
        self._auth_params = dict(auth_params or {})
        self._blocked_reason = blocked_reason
        self._client = httpx.Client(
            timeout=timeout_s,
            headers=dict(headers or {}),
            follow_redirects=True,
            event_hooks={"request": [check_request]} if check_request else None,
        )
        # httpx logs full URLs at INFO, and some URLs hold API keys.
        logging.getLogger("httpx").setLevel(logging.WARNING)

    def get_json(
        self, path: str, params: Mapping[str, ParamValue] | None = None
    ) -> Fetched:
        """Fetch a JSON object, from the cache if it is fresh.

        Args:
            path: The path after the base URL. May be empty.
            params: Query values. None values are left out.

        Returns:
            The response and when it was fetched.

        Raises:
            ProviderError: The call failed after all retries.
        """
        if self._blocked_reason:
            raise ProviderError(self.source, self._blocked_reason)

        url = f"{self._base_url}/{path}" if path else self._base_url
        query = {k: v for k, v in (params or {}).items() if v is not None}
        key = json.dumps([url, sorted(query.items())])

        if self._ttl_s:
            cached = self._cache.read_entry(self.source, key, self._ttl_s)
            if cached:
                return cached

        reply = self._send_request(url, {**query, **self._auth_params})
        response = Fetched(self._read_object(reply), dt.datetime.now(dt.UTC))
        if self._ttl_s:
            self._cache.write_entry(self.source, key, response)
        return response

    def get_bytes(self, url: str) -> bytes:
        """Download a file. Nothing is cached.

        Sends the client's headers, but not its auth params.

        Args:
            url: The file's full URL. It may be on another host.

        Returns:
            The file's bytes.

        Raises:
            ProviderError: The download failed after all retries.
        """
        if self._blocked_reason:
            raise ProviderError(self.source, self._blocked_reason)
        return self._send_request(url, {}).content

    def get_text(self, url: str) -> str:
        """Download a page as text. Nothing is cached.

        Sends the client's headers, but not its auth params.

        Args:
            url: The page's full URL. It may be on any host.

        Returns:
            The body, decoded with the charset the server names.

        Raises:
            ProviderError: The download failed after all retries.
        """
        if self._blocked_reason:
            raise ProviderError(self.source, self._blocked_reason)
        return self._send_request(url, {}).text

    def _send_request(self, url: str, query: Mapping[str, str | int]) -> httpx.Response:
        """Send a request, retrying on timeouts, 429 and 5xx responses.

        Errors never quote httpx's message, because it can hold the URL.
        """
        reason = ""
        wait_s = 0.0
        for attempt in range(self._retries + 1):
            remaining = self._paused_until - time.monotonic()
            if remaining > 0:
                raise ProviderError(
                    self.source, f"rate limited, retry in {remaining:.0f}s"
                )
            if attempt:
                time.sleep(max(wait_s, self._backoff_s * 2 ** (attempt - 1)))
            self._limiter.wait_turn()
            try:
                response = self._client.get(url, params=query)
            except httpx.TimeoutException:
                reason = "timeout"
                continue
            except httpx.TransportError:
                reason = "network error"
                continue
            if response.status_code == 429 or response.status_code >= 500:
                reason = f"HTTP {response.status_code}"
                wait_s = parse_int(response.headers.get("Retry-After")) or 0.0
                if wait_s > self._max_retry_wait_s:
                    self._paused_until = time.monotonic() + wait_s
                continue
            if not response.is_success:
                raise ProviderError(self.source, f"HTTP {response.status_code}")
            return response
        raise ProviderError(self.source, reason)

    def _read_object(self, response: httpx.Response) -> JsonObject:
        """Parse a response body that must be a JSON object."""
        try:
            data = response.json()
        except ValueError:
            raise ProviderError(self.source, "response was not JSON") from None
        if not isinstance(data, dict):
            raise ProviderError(self.source, "response was not a JSON object")
        if self._error_field and self._error_field in data:
            message = data.get("message") or data[self._error_field]
            raise ProviderError(self.source, f"API error: {message}")
        return data

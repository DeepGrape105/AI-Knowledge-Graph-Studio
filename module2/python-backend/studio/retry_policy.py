from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from random import uniform

import httpx
from pydantic import ValidationError


@dataclass(frozen=True)
class StepFailure:
    code: str
    retryable: bool = False
    retry_after: str | None = None


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    initial_delay: float = 1
    max_delay: float = 30
    max_retry_after: float = 300

    def classify(self, error):
        if isinstance(error, httpx.HTTPStatusError):
            response = error.response
            status = response.status_code
            retry_after = response.headers.get("Retry-After")
            if status == 429 and not retry_after:
                retry_after = rate_limit_hint(response)
            return StepFailure(f"HTTP_{status}", status in {408, 429} or 500 <= status < 600, retry_after)
        if isinstance(error, (TimeoutError, httpx.TimeoutException)):
            return StepFailure("TIMEOUT", True)
        if isinstance(error, (httpx.NetworkError, httpx.RemoteProtocolError)):
            return StepFailure("NETWORK_ERROR", True)
        if isinstance(error, ValidationError):
            return StepFailure("INVALID_SCHEMA")
        if isinstance(error, ValueError):
            return StepFailure("INVALID_RESULT")
        if isinstance(error, httpx.HTTPError):
            return StepFailure("PROVIDER_REQUEST_ERROR")
        return StepFailure("UNEXPECTED_ERROR")

    def delay(self, failure, attempt_count, now):
        if not failure.retryable or attempt_count >= self.max_attempts:
            return None
        ceiling = min(self.max_delay, self.initial_delay * 2 ** max(0, attempt_count - 1))
        if failure.code == "HTTP_429" and not failure.retry_after:
            base = min(self.max_delay, 5 * 3 ** (attempt_count - 1))
            return uniform(base, min(self.max_delay, base * 1.4))
        return max(uniform(0, ceiling), self.retry_after_seconds(failure.retry_after, now))

    def retry_after_seconds(self, value, now):
        if not value:
            return 0
        value = value.strip()
        try:
            if value.isascii() and value.isdigit():
                seconds = int(value)
            else:
                date = parsedate_to_datetime(value)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                seconds = (date - now).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return 0
        return max(0, min(self.max_retry_after, seconds))


DOCUMENT_RETRY = RetryPolicy()


def rate_limit_hint(response):
    # A confirmed minute quota cannot recover on sub-second retries.
    if response.is_stream_consumed and any(marker in response.content.lower() for marker in
            (b"tpm limit", b"rpm limit", b"tokens per minute", b"requests per minute")):
        return "61"
    return None

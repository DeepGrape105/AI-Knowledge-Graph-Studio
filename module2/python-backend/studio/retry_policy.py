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
            if (status == 429 and not retry_after and (error.request.url.host == "api.siliconflow.cn"
                    or (response.is_stream_consumed and b"tpm limit reached" in response.content.lower()))):
                # A per-minute token limit cannot recover on sub-second retries.
                retry_after = "61"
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

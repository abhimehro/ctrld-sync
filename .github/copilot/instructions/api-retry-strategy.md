# API Retry Strategy Guide

## Performance Context

Control D API has strict rate limits. The sync tool retries failed requests with
exponential backoff to handle transient failures (network issues, temporary
server errors) while respecting API constraints.

## Current Implementation

**Location:** `api_client.py` — `_retry_request()`, `retry_with_jitter()`, and
`_handle_rate_limit()` for HTTP 429.

**Key characteristics:**

- Max retries: 10 attempts (configurable via `MAX_RETRIES`)
- Base delay: 1 second (configurable via `RETRY_DELAY`)
- Exponential backoff with **full jitter** via `retry_with_jitter()`: delay drawn
  uniformly from `[0, min(delay * 2^attempt, MAX_RETRY_DELAY))`
- On 429: honors integer `Retry-After` seconds when present; otherwise falls
  back to jittered backoff
- Smart error handling: Don't retry 4xx errors except 429 (rate limit)
- Security-aware: Sanitizes error messages in logs

## Jitter Pattern

**Why jitter matters:** When multiple requests fail simultaneously (e.g., API
outage), synchronized retries create "thundering herd" - all clients retry at
exact same time, overwhelming the recovering server. Jitter randomizes retry
timing to spread load.

**Maintainer rationale (from discussion #219):**

> "API rate limits are non-negotiable. Serial processing exists because I got
> burned by 429s and zombie states in production. Any retry improvement needs
> rock-solid rate limit awareness."

## Testing Approach

**Unit tests:**

- Verify jitter stays within bounds (0 to capped exponential window)
- Confirm 4xx errors (except 429) still don't retry
- Check max retries still respected
- Cover `Retry-After` on 429 when the header is present

**Integration tests:**

- Simulate transient failures (mock server returning 500s)
- Measure retry timing distribution (should show variance)
- Confirm eventual success after transient errors

**Performance validation:** No performance degradation expected - jitter adds
microseconds of `random()` overhead per retry, negligible compared to network
I/O.

## Common Pitfalls

1. **Don't add jitter to initial request** - only to retries. First attempt
   should be immediate.
2. **Don't exceed max backoff** - cap total wait time to prevent indefinite
   delays.
3. **Honor `Retry-After` on 429** - when the header is a valid integer, sleep that
   many seconds instead of jittered backoff.
4. **Don't break existing behavior** - ensure 4xx non-retryable errors still
   fail fast.

## Future Improvements

- **Circuit breaker:** Stop retrying after consecutive failures to prevent
  cascading failures
- **Per-endpoint tracking:** Different backoff strategies for read vs. write
  operations
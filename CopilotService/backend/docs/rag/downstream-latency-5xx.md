# Runbook: High Latency or 5xx on the Gateway → Service A → Service B Chain

Sample. Replace every `<...>` value and verify each metric and log field against your running stack before trusting it.

## Scope and symptoms (latency / 5xx, chain: User → Gateway → A → B)

Use when any of these happen on route `<route-id>`:

- 5xx error rate above 5% over 1 minute (at least 20 requests in the window)
- P99 latency above 1000 ms over 1 minute (at least 20 requests)
- Gateway circuit breaker for the route is `OPEN`
- Clients report 502, 503, 504 or timeouts

Severity: **SEV1** if most requests fail or the breaker stays open over 5 minutes. **SEV2** if errors or latency are partial.

Assumptions: the gateway is Spring Cloud Gateway with Resilience4j. Service A calls Service B synchronously. A and B write JSON logs that carry the gateway's `X-Request-Id`.

## Step 1: Confirm impact at the gateway (latency / 5xx)

5xx ratio per route:

```promql
sum by (routeId) (rate(spring_cloud_gateway_requests_seconds_count{httpStatusCode=~"5.."}[1m]))
/
sum by (routeId) (rate(spring_cloud_gateway_requests_seconds_count[1m]))
```

P99 per route (needs histogram buckets enabled):

```promql
histogram_quantile(0.99,
  sum by (le, routeId) (rate(spring_cloud_gateway_requests_seconds_bucket[1m])))
```

Record the start time, route and status codes. If traffic is near zero or metrics are missing, the result is **unknown**, not healthy.

## Step 2: Check circuit breaker and retries (latency / 5xx)

```promql
resilience4j_circuitbreaker_state{state="open"} == 1
sum by (name) (rate(resilience4j_circuitbreaker_not_permitted_calls_total[1m]))
sum by (name, kind) (rate(resilience4j_retry_calls_total[1m]))
```

- Breaker `OPEN`: the gateway is rejecting calls. This is a symptom. Find what failed before it opened.
- No retry data: the gateway's built-in `Retry` filter does not emit Resilience4j retry metrics. Check logs instead.
- Retries rising: retries may be multiplying load on a struggling service.

## Step 3: Trace failing requests through A and B (5xx / timeout)

Find failing requests at the gateway:

```logql
{container="<gateway-container>"} | json | status >= 500
```

Prerequisite: A and B must propagate `X-Request-Id`, including on the A → B call, and their logs must be shipped to Loki. Without both, this step and Step 4 cannot work.

Take 3 to 5 request IDs and follow each one through all services:

```logql
{container=~"<gateway-container>|<service-a-container>|<service-b-container>"} |= "<request-id>"
```

## Step 4: Decide which hop is at fault (A vs B)

| Evidence | Likely cause |
|---|---|
| B logs errors or slow responses, A logs a failed or slow call to B | Service B or its dependency |
| A is slow or errors, but its call to B is fast and successful | Service A |
| A logs a timeout calling B, B has no log for that request | Network, DNS, B down, or B's threads or connections exhausted |
| Gateway times out, A later logs success | Gateway timeout is shorter than A's real response time |
| Gateway logs errors, A has no log for that request | Gateway to A connectivity, A down, or breaker open |

If none match, or A and B logs are missing, report **insufficient evidence**. Do not guess from gateway data alone.

## Step 5: Check service health (A and B)

```bash
docker compose ps
docker compose logs --since 10m <service-a>
docker compose logs --since 10m <service-b>
docker stats --no-stream
```

Look for restarts, `OutOfMemoryError`, connection pool acquire timeouts, and in WebFlux services, blocking calls on event loop threads (`reactor-http-*`).

## Mitigation (human operator only, the copilot is read-only)

1. If a recent deployment matches the start time, roll it back.
2. If one instance is down or stuck, save its logs, then restart it: `docker compose restart <service>`.
3. If B is at fault, have A return a fallback or fail fast, if that is implemented.
4. If retries are amplifying load, reduce them. Never retry non-idempotent requests such as POST without an idempotency key.
5. Do not raise timeouts or force the breaker closed to silence the alert.

Timeout rule: the gateway timeout must be longer than A's total time budget, including every A → B attempt.

## Recovery check and escalation (latency / 5xx)

Recovered only when all of these hold for 4 consecutive checks with real traffic:

- 5xx ratio below 5% and P99 below 1000 ms
- Breaker `CLOSED`
- No new matching errors in gateway, A or B logs

Escalate to `<owner>` if not mitigated within 15 minutes. Include the time window, route, request IDs, graphs, log lines and actions taken.

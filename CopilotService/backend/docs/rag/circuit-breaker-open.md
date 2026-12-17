# Runbook: Circuit Breaker Open (CIRCUIT-BREAKER)

Use this runbook when the gateway circuit breaker `CIRCUIT-BREAKER` (mapped to route `SERVICE-A`) trips to `OPEN` or `FORCED_OPEN`. The AI Copilot is read-only; mitigation commands are for human operators only.

## Symptoms and Trigger Conditions (Circuit Breaker Open)

- **Copilot detector rule (`circuit_breaker`, `SEV1`)**: `resilience4j_circuitbreaker_state{name="CIRCUIT-BREAKER",state="open"} == 1` (or `FORCED_OPEN`) for `3` consecutive `15s` checks.
- **Client impact**: Calls to `/service-a/**` are short-circuited and forwarded to `forward:/fallback/message` (`FallbackController`). `GET` requests receive HTTP `503` `"The service is currently unavailable. Please try again later."`; non-`GET` requests hit HTTP `405` because `FallbackController` only defines `@GetMapping("/message")`.
- **Trip thresholds (`CircuitBreakerConfig.java`)**: `slidingWindowSize=100`, `failureRateThreshold=80` (80% failures), `waitDurationInOpenState=2s`, `permittedNumberOfCallsInHalfOpenState=10`, and `TimeLimiterConfig.timeoutDuration=2s` (downstream calls exceeding `2s` count as failures).

## Diagnostic Checks in Prometheus and Loki (Circuit Breaker Open)

An `OPEN` breaker is a symptom of upstream failures or timeouts. Inspect both current breaker rejection volume and the failures immediately preceding the state change.

Prometheus checks:

```promql
resilience4j_circuitbreaker_state{name="CIRCUIT-BREAKER"} == 1
sum by (name) (rate(resilience4j_circuitbreaker_not_permitted_calls_total{name="CIRCUIT-BREAKER"}[1m]))
sum by (routeId) (rate(spring_cloud_gateway_requests_seconds_count{routeId="SERVICE-A",httpStatusCode=~"5.."}[1m]))
  / sum by (routeId) (rate(spring_cloud_gateway_requests_seconds_count{routeId="SERVICE-A"}[1m]))
histogram_quantile(0.99, sum by (le, routeId) (rate(spring_cloud_gateway_requests_seconds_bucket{routeId="SERVICE-A"}[1m])))
```

Loki checks (remember `grafana-alloy` only ships `api-gateway` logs):

```logql
{container="api-gateway"} | json | __error__="" | route="SERVICE-A" | status>=500
{container="api-gateway"} | json | __error__="" | route="SERVICE-A" | latencyMs >= 2000
```

Look at `targetUri`, `path`, `status`, `latencyMs`, and `requestId` in logs right before the breaker opened to distinguish slow responses (`>= 2000ms` hitting `TimeLimiter`) from fast `500`/`502`/`503` responses (such as `/service-a/500Error`).

## Isolating Root Cause Across Service A, Service B, and Eureka (Circuit Breaker Open)

Because `service-a`, `service-b`, and `discovery-service` logs are not in Loki, inspect container state, Eureka registration, and service logs directly:

```bash
docker compose ps
curl -s http://localhost:8761/eureka/apps | grep -E "<app>|<status>"
curl -s http://localhost:8081/actuator/health
docker compose logs --since 10m service-a service-b
```

Check these failure patterns:

- **`SERVICE-A` missing or `DOWN` in Eureka**: `api-gateway` cannot resolve `lb://SERVICE-A` and trips `CIRCUIT-BREAKER`.
- **`service-a` throwing errors (e.g., `/500Error`) or exhausting threads/heap**: `service-a` logs stack traces while `service-b` shows no corresponding failures.
- **`service-a` -> `service-b` failure on `/data`**: Check `service-a` `/actuator/health` for the Feign breaker `ServiceBInterfacegetData` (`slidingWindowSize=10`, `minimumNumberOfCalls=5`, `failureRateThreshold=50`, `waitDurationInOpenState=10s`). Note that `ServiceBFallback` returns HTTP `200` (`"Service B is currently down. Returning default system data."`), so a `service-b` outage alone does not trip `CIRCUIT-BREAKER` unless `service-a` itself blocks or throws before fallback runs.
- **Gateway retries multiplying load**: `SERVICE-A` retries `GET`/`PUT` up to `3` times on `502`/`503`/`504` (`100ms`–`1s` backoff), accelerating failure accumulation in the 100-call sliding window.

## Mitigation and Recovery Verification (Circuit Breaker Open)

Human operator actions only:

1. If a bad deployment caused `service-a` errors or slowness, roll it back.
2. If `service-a` is hung or crashed, capture logs (`docker compose logs --since 10m service-a`) and restart it (`docker compose restart service-a`).
3. If `SERVICE-A` is absent from `http://localhost:8761/eureka/apps`, check `discovery-service` health and `EUREKA_CLIENT_SERVICE-URL_DEFAULTZONE`.
4. Do **not** force the breaker `CLOSED` (`FORCED_OPEN`/state overrides) or raise `TimeLimiter` arbitrarily; fix the underlying `service-a` error or latency first.

Recovery is confirmed only when `resilience4j_circuitbreaker_state{name="CIRCUIT-BREAKER",state="closed"} == 1`, `SERVICE-A` 5xx rate is `< 5%`, and P99 latency is `< 1000ms` for `4` consecutive Copilot checks (`60s`) with real traffic (`>= 20` requests/min).

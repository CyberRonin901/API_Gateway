# Runbook: 5xx Error Spike and ERROR Log Burst

Use this runbook when gateway 5xx error rates exceed `5%` or `ERROR` logs spike in Loki. The AI Copilot is read-only; mitigation commands are for human operators only.

## Symptoms and Trigger Conditions (5xx Spike)

- **Copilot `error_rate` rule (`SEV1`)**: 5xx ratio `> 0.05` (5%) over a `1m` window with at least `20` requests on that route.
- **Copilot `error_logs` rule (`SEV2`, or `SEV1` if combined)**: More than `10` `ERROR` log lines for a route in Loki over `1m`.
- **Gateway logging behavior (`GlobalLoggingFilter.java`)**: Any response with `status >= 500` logs at `level="ERROR"` with `event="gateway_5xx_error"`. Unhandled filter/routing exceptions inside the gateway itself log at `level="ERROR"` with `event="gateway_exception"` and return HTTP `500` JSON (`{"error":"Gateway Error","requestId":...,"details":...}`).

## Diagnostic Checks in Prometheus and Loki (5xx Spike)

Break down 5xx error ratio and exact status codes (`500`, `502`, `503`, `504`) per route in Prometheus:

```promql
sum by (routeId) (rate(spring_cloud_gateway_requests_seconds_count{httpStatusCode=~"5.."}[1m]))
  / sum by (routeId) (rate(spring_cloud_gateway_requests_seconds_count[1m]))
sum by (routeId, httpStatusCode) (rate(spring_cloud_gateway_requests_seconds_count{httpStatusCode=~"5.."}[1m]))
```

Inspect error logs in Loki (note that `grafana-alloy` only ships `api-gateway` logs):

```logql
{container="api-gateway"} | json | __error__="" | level="ERROR"
{container="api-gateway"} | json | __error__="" | event="gateway_exception"
{container="api-gateway"} | json | __error__="" | status>=500
```

Record `route`, `path`, `status`, `latencyMs`, `targetUri`, `requestId`, and `serviceError` (`X-Service-Error` header if present). Take 3–5 `requestId` values to correlate against downstream container logs.

## Differentiating 500, 502, 503, and 504 Failure Modes (5xx Spike)

| Status | Likely Cause in `API_Gateway` | Where to Verify |
|---|---|---|
| `500` (Downstream) | Unhandled exception in `service-a` (e.g., `GET /500Error` throws `RuntimeException`) or `auth-service` (`GlobalExceptionHandler` returns `500` ProblemDetail on R2DBC/DB errors). | `targetUri` is populated; check `service-a` or `auth-service` logs for stack traces. |
| `500` (Gateway `gateway_exception`) | Internal gateway filter failure: `perJWTKeyResolver` throws `IllegalStateException("X-User-Id missing before JWT rate limiting")` if `X-User-Id` is missing, or `api-gateway-redis` is unreachable/auth-failed during `RequestRateLimiter`. | Loki `event="gateway_exception"`; check `api-gateway` logs and `api-gateway-redis` health. |
| `502` | Upstream connection reset, premature close, or malformed response from `service-a` or `auth-service`. | `docker compose logs --since 10m` on target service for OOM/restarts. |
| `503` | `CIRCUIT-BREAKER` is `OPEN` (returns `FallbackController` `503` on `GET`), or `LoadBalancerClient` found no healthy instance in Eureka (`discovery-service`). | `resilience4j_circuitbreaker_state` and `http://localhost:8761/eureka/apps`. |
| `504` | Downstream response exceeded gateway `TimeLimiter` (`2s` on `CIRCUIT-BREAKER`) or Netty response timeout. | Loki `latencyMs >= 2000` on `SERVICE-A`; check `service-a` and `service-b` latency. |

## Cross-Service Verification and Mitigation (5xx Spike)

Because Loki only contains `api-gateway` logs, check downstream containers directly via Docker and Actuator:

```bash
docker compose ps
docker compose logs --since 10m api-gateway service-a service-b auth-service
docker compose logs --since 10m api-gateway-postgres api-gateway-redis
curl -s http://localhost:8761/eureka/apps
curl -s http://localhost:8081/actuator/health
```

Human operator mitigation steps:

1. If a recent code or config change coincides with the spike, roll it back.
2. If `api-gateway-redis` or `api-gateway-postgres` is down or rejecting auth, restore the dependency first (`docker compose restart api-gateway-redis` / `api-gateway-postgres`).
3. If `service-a` or `auth-service` is unhealthy or OOM-looping, save logs and restart the failing service (`docker compose restart service-a`).
4. If non-`GET` requests on `SERVICE-A` return `405` during a `503` fallback, note `FallbackController` only maps `@GetMapping("/message")`.

Recovery is confirmed only when `error_rate` is `< 5%`, `error_logs` is `<= 10` per `1m`, and `CIRCUIT-BREAKER` is `CLOSED` for `4` consecutive Copilot checks (`60s`) under real traffic (`>= 20` requests/min).

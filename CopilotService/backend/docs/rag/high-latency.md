# Runbook: High Gateway Latency (P99 > 1000ms)

Use this runbook when gateway P99 response latency exceeds `1000ms` on any route (`SERVICE-A`, `Auth-Public-Service`, or `Auth-Admin-Service`). The AI Copilot is read-only; mitigation steps are for human operators only.

## Symptoms and Trigger Conditions (High Latency)

- **Copilot detector rule (`p99_latency`)**: `histogram_quantile(0.99, ...)` exceeds `1000` ms over a `1m` window with at least `20` requests on that route (`SEV2`, or `SEV1` if combined with another rule such as `error_rate` or `circuit_breaker`).
- **Histogram configuration (`APIGatewayService` `application.yaml`)**: `spring.cloud.gateway.requests` histogram buckets span `5ms` to `10s`.
- **Timeout interaction on `SERVICE-A`**: `CircuitBreakerConfig.java` sets `TimeLimiterConfig.timeoutDuration=2s` (`2000ms`) for `CIRCUIT-BREAKER`. Once downstream calls exceed `2000ms`, the gateway aborts them and counts failures toward the `80%` breaker threshold, turning high latency into `503`/`504` errors.

## Diagnostic Checks in Prometheus and Loki (High Latency)

Compare P95 vs P99 and request throughput per route in Prometheus to determine whether latency is tail-only or affects most requests:

```promql
histogram_quantile(0.99, sum(rate(spring_cloud_gateway_requests_seconds_bucket[1m])) by (routeId, le))
histogram_quantile(0.95, sum(rate(spring_cloud_gateway_requests_seconds_bucket[1m])) by (routeId, le))
sum(rate(spring_cloud_gateway_requests_seconds_count[1m])) by (routeId)
```

Query slow requests in Loki (`GlobalLoggingFilter` records `latencyMs` in milliseconds):

```logql
{container="api-gateway"} | json | __error__="" | latencyMs > 1000
{container="api-gateway"} | json | __error__="" | route="SERVICE-A" | latencyMs > 1000
```

Inspect `route`, `path`, `method`, `status`, `latencyMs`, `targetUri`, and `requestId` to see whether latency is isolated to one endpoint (e.g., `/service-a/data` vs `/service-a/hello` or `/auth/login`) or affects all routes.

## Isolating Latency Bottlenecks by Route and Dependency (High Latency)

Check downstream services and infrastructure according to the affected `route`:

- **`SERVICE-A` (`/service-a/**`)**:
  - Compare `/service-a/hello` (local to `service-a`) vs `/service-a/data` (`service-a` calls `service-b` `GET /data` via OpenFeign).
  - Check retry amplification: `FilterChainConfig.java` retries `GET`/`PUT` up to `3` times on `502`/`503`/`504` (`100ms` initial backoff, factor `2`, max `1s`). Three retries add up to ~`1.4s` of gateway wait on top of upstream latency.
  - Check `service-a` and `service-b` container logs and resource usage (`docker compose logs --since 10m service-a service-b` and `docker stats --no-stream`).
- **`Auth-Public-Service` (`/auth/**`) & `Auth-Admin-Service` (`/auth/admin/**`)**:
  - `/auth/login` and `/auth/user/register` perform BCrypt password hashing in `auth-service` (CPU-bound) and R2DBC Postgres queries against `api-gateway-postgres:5432/AuthServiceDB`. Check `docker stats --no-stream auth-service api-gateway-postgres` and `docker compose logs --since 10m auth-service api-gateway-postgres`.
- **Gateway-wide latency across all routes**:
  - Check `api-gateway-redis` health (`docker exec api-gateway-redis redis-cli -a "$REDIS_PASSWORD" ping`); slow Redis responses stall `RequestRateLimiter` on `SERVICE-A` and `Auth-Public-Service`.
  - Check `api-gateway` CPU/memory (`docker stats --no-stream api-gateway`) and WebFlux event-loop blocking warnings in `docker compose logs --since 10m api-gateway`.

## Mitigation and Recovery Verification (High Latency)

Human operator actions only:

1. If latency started right after a deployment, roll back the change.
2. If `service-a`, `service-b`, or `auth-service` shows CPU saturation, GC pauses, or thread/connection exhaustion, capture logs and restart the affected container (`docker compose restart service-b`).
3. If retries on `SERVICE-A` are amplifying tail latency during a partial outage, reduce `setRetries(3)` in `FilterChainConfig.java` and redeploy `api-gateway`.
4. Maintain the timeout budget rule: gateway `TimeLimiter` (`2s`) must remain longer than the intended downstream response budget (including `service-a` -> `service-b` Feign calls); do not blindly raise timeouts without fixing downstream slowness.

Recovery is confirmed when `p99_latency` stays below `1000ms` for `4` consecutive Copilot checks (`60s`) with real traffic (`>= 20` requests/min) and no `CIRCUIT-BREAKER` trip.

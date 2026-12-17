# Runbook: Rate Limit Rejections (HTTP 429)

Use this runbook when clients receive HTTP `429 Too Many Requests` or `rate_limit_rejected` events spike in Loki. The AI Copilot is read-only; configuration changes are for human operators only.

## Symptoms and Rate Limiter Configuration (HTTP 429)

- **Gateway behavior**: Spring Cloud Gateway's `RequestRateLimiter` uses Redis Token Bucket (`api-gateway-redis:6379`) and returns HTTP `429`. `GlobalLoggingFilter` logs `429` responses at `level="WARN"` with `event="rate_limit_rejected"`.
- **No automatic Copilot incident**: The 4 Copilot detector rules monitor 5xx `error_rate`, `p99_latency`, `circuit_breaker`, and `ERROR` logs. Because `429` logs at `WARN` and is a `4xx` status, rate-limit spikes do **not** open an incident by themselves.
- **Configured limits (`FilterChainConfig.java`, `RateLimiterConfig.java`, `application.yaml`)**:
  - `SERVICE-A` (`/service-a/**`): Uses `perJWTKeyResolver` (bucket key `USER:{X-User-Id}`), `replenishRate=5` req/s, `burstCapacity=5` (configured via `RedisRateLimiter(5, 5)` bean).
  - `Auth-Public-Service` (`/auth/**` excluding `/auth/admin/**`): Uses `perIPKeyResolver` (bucket key is the first IP in `X-Forwarded-For`, falling back to `remoteAddress`), `replenishRate=3` req/s, `burstCapacity=3`.
  - `Auth-Admin-Service` (`/auth/admin/**`): No `RequestRateLimiter` filter configured.

## Diagnostic Checks in Prometheus and Loki (HTTP 429)

Check 429 volume per route in Prometheus using `spring_cloud_gateway_requests_seconds_count`:

```promql
sum by (routeId) (rate(spring_cloud_gateway_requests_seconds_count{httpStatusCode="429"}[1m]))
sum by (routeId) (increase(spring_cloud_gateway_requests_seconds_count{httpStatusCode="429"}[5m]))
```

Note on `gateway_ratelimit_rejected_total`: `CopilotService` (`app/core/config.py`) configures `gateway_ratelimit_rejected_total` for `/api/metrics/overview`, but `APIGatewayService` currently does not increment a custom Micrometer counter on `429`. An empty `gateway_ratelimit_rejected_total` series does **not** mean zero 429s—always verify `spring_cloud_gateway_requests_seconds_count{httpStatusCode="429"}` and Loki.

Check rejected requests in Loki:

```logql
{container="api-gateway"} | json | __error__="" | event="rate_limit_rejected"
{container="api-gateway"} | json | __error__="" | status="429"
```

Inspect `route`, `path`, `clientIp`, `method`, and `requestId` to identify which endpoint and client(s) are hitting the bucket limit.

## Distinguishing Traffic Spikes, Abuse, and Redis Failures (HTTP 429)

Evaluate the Loki log fields (`route`, `path`, `clientIp`) to classify the cause:

- **Brute-force or credential stuffing on `Auth-Public-Service`**: High `429` volume on `POST /auth/login` or `POST /auth/user/register` from one or a few `clientIp` values. The `3` req/s limit is protecting `auth-service` and BCrypt CPU.
- **Shared NAT / reverse-proxy IP collision**: Many distinct users behind one corporate NAT or misconfigured proxy share the same `X-Forwarded-For` header, colliding in a single `perIPKeyResolver` bucket on `Auth-Public-Service`.
- **Single-user burst on `SERVICE-A`**: One authenticated user exceeding `5` req/s (`burstCapacity=5`) on `/service-a/**` (for example, tight polling or client retry loops).
- **Redis failure vs rate limiting**: If `api-gateway-redis` is down, unreachable, or has a mismatched `REDIS_PASSWORD`, `RequestRateLimiter` fails with HTTP **`500`** (`event="gateway_exception"`), **not** HTTP `429`. Verify Redis directly if 500s appear alongside rate-limit concerns:

```bash
docker exec api-gateway-redis redis-cli -a "$REDIS_PASSWORD" ping
```

## Mitigation and Tuning Guidance (HTTP 429)

Human operator actions only:

1. **If abusive traffic on `/auth/login` or `/auth/user/register`**: Keep `replenishRate=3` and `burstCapacity=3` intact; block abusive source IPs at the upstream firewall or edge proxy. Do not raise public auth limits during an attack.
2. **If legitimate shared-proxy collisions on `Auth-Public-Service`**: Ensure any upstream load balancer/proxy forwards the real client IP in `X-Forwarded-For` (stripping spoofed client headers first).
3. **If legitimate authenticated traffic exceeds `SERVICE-A` capacity**: Tune `new RedisRateLimiter(replenishRate, burstCapacity)` in `APIGatewayService/src/main/java/com/cyberronin/apigatewayservice/config/RateLimiterConfig.java` (or route args in `application.yaml`), rebuild `api-gateway`, and verify `service-a` and `service-b` can absorb the higher rate.
4. **Client-side fix**: Configure legitimate callers to respect `429` responses with exponential backoff rather than tight immediate retries.

Confirm recovery when `rate(spring_cloud_gateway_requests_seconds_count{httpStatusCode="429"}[1m])` returns to baseline and no `gateway_exception` errors occur in Loki.

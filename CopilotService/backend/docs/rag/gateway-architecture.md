# API Gateway Architecture and Telemetry Reference

Reference for the reactive `API_Gateway` microservices stack and the `CopilotService` observability pipeline. The AI Copilot is strictly read-only; only human operators apply configuration or container changes.

## System Topology and Core Services

All containers communicate over the Docker bridge network `api-gateway-network`:

| Service | Container | Port(s) | Role & Dependencies |
|---|---|---|---|
| `APIGatewayService` | `api-gateway` | `8080` (`SERVER_PORT_GATEWAY`) | Spring Boot 4.0.5 / Spring Cloud Gateway (WebFlux, Java 25). Exposes `/actuator/health`, `/actuator/metrics`, `/actuator/prometheus`, `/actuator/info` on `8080`. Depends on `api-gateway-redis`, `discovery-service`, `auth-service`. |
| `DiscoveryService` | `discovery-service` | `8761` (`SERVER_PORT_DISCOVERY`) | Standalone Eureka Server (`fetch-registry=false`, `register-with-eureka=false`, `enable-self-preservation=false`). |
| `AuthService` | `auth-service` | `8100` (`SERVER_PORT_AUTH`) | WebFlux auth service using R2DBC Postgres (`api-gateway-postgres:5432/AuthServiceDB`), BCrypt, and JWT (`POST /auth/user/register`, `POST /auth/admin/register`, `POST /auth/login`). |
| `ServiceA` | `service-a` | `8081` (`SERVER_PORT_SERVICE_A`) | Spring Web + OpenFeign client (`SERVICE-B`, `ServiceBInterfacegetData`). Endpoints: `GET /hello`, `GET /data`, `GET /500Error`. |
| `ServiceB` | `service-b` | `8090` (`SERVER_PORT_SERVICE_B`) | Downstream service exposing `GET /data`. |
| `AdminServer` | `admin-server` | `9090` (`SERVER_PORT_ADMIN`) | Spring Boot Admin discovering Eureka services (`SPRING_BOOT_ADMIN_DISCOVERY_SERVICES=*`). |
| PostgreSQL (Auth) | `api-gateway-postgres` | `5432` | `postgres:17-alpine` hosting `AuthServiceDB`. |
| Redis | `api-gateway-redis` | `6379` | `redis:7-alpine` (`--requirepass`) backing gateway Token Bucket rate limiting. |
| Grafana Alloy | `grafana-alloy` | `12345` (`SERVER_PORT_ALLOY`) | Scrapes `api-gateway` metrics and tails `api-gateway` Docker stdout logs. |
| Prometheus | `prometheus` | `9091` (`SERVER_PORT_PROMETHEUS`) | Metrics store (`--web.enable-remote-write-receiver`). |
| Loki | `loki` | `3100` (`SERVER_PORT_LOKI`) | Log store receiving pushes from Grafana Alloy. |
| `CopilotService` | `copilot-service` | `8090` (`APP_PORT`) | FastAPI ops copilot backed by `copilot-postgres` (`pgvector/pgvector:pg17-trixie`, DB `copilot`). |

## Gateway Routes and Filter Chain

`GlobalLoggingFilter` runs first (`Ordered.HIGHEST_PRECEDENCE`) on every request. It reads or generates `X-Request-Id`, forwards it downstream, returns it in the response header, catches unhandled exceptions (`event="gateway_exception"`, `level="ERROR"`, HTTP `500`), and logs Logstash JSON on stdout with fields: `event`, `requestId`, `route` (or `"unmatched"`), `method`, `path`, `status`, `latencyMs`, `clientIp`, `targetUri`, and optional `serviceError` (`X-Service-Error` header). Log levels map by status: `429` -> `WARN` (`event="rate_limit_rejected"`), `>=500` -> `ERROR` (`event="gateway_5xx_error"`), other `4xx` -> `WARN` (`event="gateway_request"`), `2xx`/`3xx` -> `INFO` (`event="gateway_request"`).

Configured routes and filter execution order:

1. `SERVICE-A` (`Path=/service-a/**` -> `lb://SERVICE-A`): `rewritePath("/service-a/(?<segment>.*)", "/${segment}")` -> `AuthenticationFilter` -> `RoleFilter` (`ROLE_USER`, with `ROLE_ADMIN` global bypass) -> `RequestRateLimiter` (`perJWTKeyResolver`) -> `Retry` -> `CircuitBreaker` (`CIRCUIT-BREAKER`).
2. `Auth-Admin-Service` (`Path=/auth/admin/**` -> `lb://AUTH-SERVICE`): `AuthenticationFilter` -> `RoleFilter` (`ROLE_ADMIN`). No rate limiter, retry, or circuit breaker.
3. `Auth-Public-Service` (`Path=/auth/**` -> `lb://AUTH-SERVICE`): `RequestRateLimiter` (`perIPKeyResolver`). No retry or circuit breaker.

`RouteValidator` exempts `/auth/user/register`, `/auth/login`, and `/eureka` from JWT checks. On secured routes, `AuthenticationFilter` validates the `Bearer` JWT, strips incoming `X-User-Id`, `X-User-Name`, `X-User-Role`, and `Authorization` headers to prevent spoofing, and injects verified `X-User-*` headers (`401` on failure; `RoleFilter` returns `403` on insufficient role).

## Resilience and Rate Limiting Configuration

- **Gateway Circuit Breaker (`CIRCUIT-BREAKER`)**: Configured in `CircuitBreakerConfig.java` with `slidingWindowSize=100`, `failureRateThreshold=80` (80%), `waitDurationInOpenState=2s`, `permittedNumberOfCallsInHalfOpenState=10`, and `TimeLimiterConfig.timeoutDuration=2s`. Open or timed-out calls forward to `/fallback/message` (`FallbackController`, `@GetMapping("/message")`), returning `503` `"The service is currently unavailable. Please try again later."` for `GET` requests (non-`GET` fallbacks hit HTTP `405` because only `GET` is mapped).
- **Gateway Retry (`SERVICE-A` only)**: Retries `3` times on `GET` and `PUT` for `502`, `503`, and `504` responses using exponential backoff (`100ms` initial, `1s` max, factor `2`, `basedOnPreviousDelay=true`).
- **Downstream Feign Circuit Breaker (`ServiceA` -> `ServiceB`)**: `ServiceBInterface` (`contextId="ServiceBInterfacegetData"`) uses `slidingWindowSize=10`, `minimumNumberOfCalls=5`, `failureRateThreshold=50`, `waitDurationInOpenState=10s`, and `ServiceBFallback` (returns `200` `"Service B is currently down. Returning default system data."`).
- **Redis Rate Limiting (`RateLimiterConfig.java` & `application.yaml`)**: `SERVICE-A` uses `perJWTKeyResolver` (`USER:{X-User-Id}`, `replenishRate=5`, `burstCapacity=5`). `Auth-Public-Service` uses `perIPKeyResolver` (first `X-Forwarded-For` IP or remote address, `replenishRate=3`, `burstCapacity=3`).

## Telemetry Pipeline and Copilot Detection Rules

`grafana-alloy` (`config.alloy`) scrapes `api-gateway:8080/actuator/prometheus` every `15s` (`job="api-gateway"`) and remote-writes metrics to `prometheus`. It also collects Docker stdout logs **only from container `/api-gateway`** (`container="api-gateway"`) and pushes them to `loki`. Downstream logs from `service-a`, `service-b`, `auth-service`, `api-gateway-postgres`, and `api-gateway-redis` are **not** in Loki and must be read with `docker compose logs`.

`IncidentDetector` (`app/services/detector.py`) evaluates telemetry every `15s` over a `1m` window (opens after `3` consecutive breaches, auto-resolves after `4` consecutive healthy checks; `unknown` never resolves):

| Rule | Threshold & Window | Severity | Notes |
|---|---|---|---|
| `error_rate` | 5xx ratio `> 0.05` (5%) over `1m` | `SEV1` | Requires `>= 20` requests (`unknown` otherwise). |
| `p99_latency` | P99 `> 1000` ms over `1m` | `SEV2` (`SEV1` if combined) | Requires `>= 20` requests; histogram bounds `5ms`–`10s`. |
| `circuit_breaker` | `resilience4j_circuitbreaker_state{state="open"} == 1` | `SEV1` | Maps `CIRCUIT-BREAKER` -> `SERVICE-A`. |
| `error_logs` | `> 10` `ERROR` logs per route in Loki over `1m` | `SEV2` (`SEV1` if combined) | Queries `{container="api-gateway"} \| json` by `route`. |

If `up{job="api-gateway"} != 1`, the sample age exceeds `60s`, or Loki is unreachable, Copilot emits a `telemetry.missing` alert without calling the LLM.

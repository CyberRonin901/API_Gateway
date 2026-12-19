# API Gateway Microservices — Complete Technical & Interview Guide

This guide explains the architecture, technology choices, code-level request flows, and design trade-offs of the **Spring Cloud API Gateway** microservices project. It is written so you can read it end-to-end and confidently explain every component in an intern or fresher backend/Java interview.

---

## 1. Elevator Pitch & High-Level Architecture

### 30–60 Second Interview Pitch

> "I built a reactive, containerized **API Gateway microservices platform** using **Java 25, Spring Boot 4, and Spring Cloud**. Instead of making every microservice handle security, rate limiting, retries, circuit breaking, and logging on its own, I centralized those cross-cutting concerns at the gateway edge using **Spring Cloud Gateway (WebFlux + Netty)**.
>
> Services register dynamically with **Netflix Eureka**, so the gateway routes traffic with `lb://` and client-side load balancing instead of hardcoded IPs. An **Auth Service** built on **WebFlux + R2DBC + PostgreSQL** handles user registration (BCrypt) and issues signed **JWTs**, which the gateway validates statelessly, strips spoofable identity headers, enforces role-based access control, and applies **Redis-backed Token Bucket rate limiting**. To prevent cascading failures, the gateway adds idempotent retries with exponential backoff and a **Resilience4j circuit breaker**, and `ServiceA` uses **OpenFeign + Resilience4j** for resilient service-to-service calls to `ServiceB`. For observability, I wired structured Logstash JSON logging with `X-Request-Id` correlation IDs, **Micrometer**, **Spring Boot Admin**, **Grafana Alloy**, **Prometheus**, and **Loki**, all orchestrated via a multi-stage **Docker Compose** setup."

### System Architecture Diagram

```mermaid
flowchart LR
    Client["Client (Browser / Postman / curl)"]

    subgraph Edge["Gateway Edge"]
        GW["api-gateway (:8080)<br/>Spring Cloud Gateway (WebFlux / Netty)"]
    end

    subgraph Core["Core Services & Infrastructure"]
        EUREKA["discovery-service (:8761)<br/>Netflix Eureka Server"]
        REDIS[("redis (internal :6379)<br/>Redis 7 - Rate Limit State")]
        AUTH["auth-service (internal :8100)<br/>WebFlux + Spring Security + R2DBC"]
        PG[("postgres (internal :5432)<br/>PostgreSQL 17 - users")]
    end

    subgraph Downstream["Business Microservices"]
        SVCA["service-a (:8081)<br/>WebMVC + OpenFeign + Resilience4j"]
        SVCB["service-b (:8090)<br/>WebMVC"]
    end

    subgraph Obs["Observability & Monitoring"]
        ADMIN["admin-server (:9090)<br/>Spring Boot Admin"]
        ALLOY["grafana-alloy (:12345)<br/>Metrics & Log Collector"]
        PROM[("prometheus (:9091)<br/>Time-Series Metrics")]
        LOKI[("loki (:3100)<br/>Log Aggregation")]
    end

    Client -- "HTTP / Bearer JWT" --> GW
    GW -- "Register & resolve lb://" --> EUREKA
    GW -- "Token Bucket (reactive)" --> REDIS
    GW -- "/auth/**" --> AUTH
    AUTH -- "Reactive SQL (R2DBC)" --> PG
    GW -- "/service-a/**" --> SVCA
    SVCA -- "OpenFeign lb://SERVICE-B" --> SVCB

    AUTH -. "Eureka Client" .-> EUREKA
    SVCA -. "Eureka Client" .-> EUREKA
    SVCB -. "Eureka Client" .-> EUREKA
    ADMIN -. "Discover all services" .-> EUREKA

    ALLOY -- "Scrape /actuator/prometheus" --> GW
    ALLOY -- "Tail Docker JSON logs" --> GW
    ALLOY -- "remote_write" --> PROM
    ALLOY -- "push logs" --> LOKI
```

### Services & Ports Summary

| Container Name | Spring Application Name | Host Port (`example.env`) | Default Local Port | Web Stack | Responsibility |
| --- | --- | --- | --- | --- | --- |
| `api-gateway` | `api-gateway` (`API-Gateway-Service` in YAML) | `8080` | `8000` | Reactive (WebFlux / Netty) | Single entry point: routing, path rewrite, JWT auth, RBAC, Redis rate limiting, retry, circuit breaker, structured logging, metrics |
| `discovery-service` | `discovery-service` | `8761` | `8761` | Servlet (Eureka Server) | Service registry for dynamic discovery and client-side load balancing |
| `auth-service` | `auth-service` | Internal only (`8100`) | `8100` | Reactive (WebFlux + R2DBC) | User/admin registration, BCrypt password hashing, login & JWT issuance |
| `api-gateway-postgres` | — | Internal only (`5432`) | `5432` | PostgreSQL 17 Alpine | Persistent `AuthServiceDB` database storing the `users` table |
| `api-gateway-redis` | — | Internal only (`6379`) | `6379` | Redis 7 Alpine | Distributed Token Bucket counters shared across gateway instances |
| `service-a` | `service-a` | `8081` | `8081` | Servlet (Spring WebMVC) | Downstream service calling `ServiceB` via OpenFeign with Resilience4j circuit breaking & fallback |
| `service-b` | `service-b` | `8090` | `8090` | Servlet (Spring WebMVC) | Downstream leaf service demonstrating multi-hop service-to-service communication |
| `admin-server` | `admin-server` | `9090` | `8080` | Servlet (Spring Boot Admin) | Centralized Actuator UI discovering all registered services via Eureka |
| `prometheus` | — | `9091` | `9090` | Prometheus | Stores scraped gateway and circuit-breaker metrics (remote write enabled) |
| `loki` | — | `3100` | `3100` | Grafana Loki | Stores and indexes structured JSON logs shipped from `api-gateway` |
| `grafana-alloy` | — | `12345` | `12345` | Grafana Alloy | Scrapes `/actuator/prometheus` and collects Docker container logs for `api-gateway` |

> **Why are `postgres`, `redis`, and `auth-service` internal only?** In `docker-compose.yml`, they have no `ports:` mapping to the host machine. They communicate strictly over the isolated `api-gateway-network` bridge network, reducing attack surface so external clients must go through `api-gateway`.

---

## 2. Tech Stack — What Is Used & Why

Interviews often care more about **why** you picked a tool than the list of names.

| Technology | Where Used | Why It Was Chosen (and Alternative Considered) |
| --- | --- | --- |
| **Java 25, Spring Boot 4.0.5, Spring Cloud 2025.1.1** | All 6 Java services | Modern LTS/latest runtime with Java `record` DTOs, strong ecosystem support for gateways, service discovery, and resilience patterns. *(Note: `AuthService/pom.xml` sets `<source>21</source>`/`<target>21</target>` in the compiler plugin while building on JDK 25.)* |
| **Spring Cloud Gateway (WebFlux + Project Reactor + Netty)** | `APIGatewayService` | An API Gateway is **I/O-bound**: it spends almost all its time waiting for downstream HTTP responses and Redis. A traditional servlet server (Spring MVC / Tomcat) assigns one thread per request, which wastes memory and blocks under high concurrency. Netty uses a small **event-loop** thread pool with non-blocking I/O (`Mono`/`Flux`), letting it handle far more concurrent connections with fewer resources. |
| **Reactive Edge vs. Imperative Downstream** | Edge: `APIGatewayService`, `AuthService`<br/>Downstream: `ServiceA`, `ServiceB` | Edge services handle high fan-in and I/O waits, so reactive WebFlux shines there. Downstream business services use familiar Spring WebMVC + OpenFeign, which keeps business code simple and demonstrates that a reactive gateway cleanly fronts servlet-based microservices. |
| **Spring Data R2DBC + PostgreSQL 17** | `AuthService` | **Never mix blocking JDBC/JPA into a WebFlux event loop**, because a single slow DB query freezes a Netty thread shared by hundreds of requests. R2DBC (`r2dbc-postgresql`) is a fully non-blocking reactive driver, keeping the entire `AuthService` pipeline end-to-end asynchronous. PostgreSQL gives strong relational integrity (like `UNIQUE` constraint on `username`). |
| **Netflix Eureka + Spring Cloud LoadBalancer (`lb://`)** | `DiscoveryService` + all Spring clients | Containers scale and restart with dynamic IPs. Hardcoding URLs breaks immediately. Eureka maintains a live registry via heartbeats, and `lb://SERVICE-NAME` resolves healthy instances dynamically with client-side Round-Robin load balancing. |
| **JWT (`jjwt` 0.13.0, HMAC-SHA256) + BCrypt** | `AuthService` (sign) & `APIGatewayService` (verify) | **Stateless authentication**: once `AuthService` verifies the password against its BCrypt hash and signs a JWT, the gateway verifies the token locally using the shared secret (`JWT_SECRET`) with zero database or network hop per request. BCrypt adds per-user salt and adaptive cost to resist brute-force/rainbow-table attacks. |
| **Redis 7 (Reactive) + `RedisRateLimiter`** | `APIGatewayService` | An in-memory `HashMap` or Bucket4j instance only works for **one** gateway replica. If you run 3 gateway instances, a user gets 3× the limit. Storing Token Bucket state in Redis makes rate limiting **distributed and atomic** across replicas (Spring Cloud Gateway executes Redis Lua scripts). |
| **Resilience4j (Circuit Breaker + TimeLimiter) + Gateway Retry** | `APIGatewayService` & `ServiceA` | When a downstream service hangs or crashes, retrying blindly or waiting indefinitely exhausts connections and causes **cascading failures** across the whole system. Timeouts cut slow calls, bounded retries handle brief blips on idempotent methods, and circuit breakers fail fast to protect both callers and recovering services. |
| **OpenFeign** | `ServiceA` → `ServiceB` | Replaces verbose `RestTemplate` boilerplate with a declarative Java interface (`@FeignClient`). Integrates seamlessly with Eureka (`name = "SERVICE-B"`) and Resilience4j circuit-breaker fallbacks (`fallback = ServiceBFallback.class`). |
| **Actuator, Micrometer, Prometheus, Logstash JSON, Grafana Alloy, Loki, Spring Boot Admin** | Gateway + Observability stack | Gives the three pillars you need in production: **health/inspection** (Actuator + Spring Boot Admin), **metrics** (Micrometer → Alloy → Prometheus, including histograms for latency percentiles and Resilience4j breaker states), and **structured logs** (Logstash JSON → Alloy → Loki with `X-Request-Id` correlation). |
| **Docker & Multi-Stage Build** | `Dockerfile`, `docker-compose.yml` | A single parameterized Dockerfile builds all 6 Java services using a shared Maven cache mount (`--mount=type=cache`) and ships only a lightweight `eclipse-temurin:25-jre-noble` runtime image (no JDK or source code). `docker-compose.yml` wires healthcheck-gated startup ordering and network isolation. |

---

## 3. Deep Dive Into Every Service

### 3.1 API Gateway Service (`APIGatewayService`)

This is the centerpiece of the project. Every external request enters through `api-gateway`.

#### Internal Spring Cloud Gateway (WebFlux) Pipeline

When an HTTP request arrives at port `8080`:

1. **Netty Server** accepts the TCP connection on an event-loop thread without blocking.
2. **`HttpWebHandlerAdapter`** converts the raw Netty request/response into Spring's reactive `ServerWebExchange`.
3. **`RoutePredicateHandlerMapping`** checks configured route predicates (such as `Path=/auth/admin/**` or `Path=/service-a/**`) in order to find the matching route.
4. **`FilteringWebHandler`** builds an ordered chain combining `GlobalFilter`s (like `GlobalLoggingFilter`) and route-specific filters.
5. **Pre-Filters execute in order**: logging setup → path rewrite → auth → role check → rate limiter → retry → circuit breaker. If any filter rejects the request (e.g., `401`, `403`, `429`), the chain stops immediately and never touches downstream services.
6. **`NettyRoutingFilter`** resolves `lb://SERVICE-NAME` through Spring Cloud LoadBalancer (using Eureka's registry) and asynchronously forwards the request to the chosen instance.
7. **Post-Filters execute in reverse order** once the response returns (logging status, latency, target URI, and returning `X-Request-Id`).

#### Route Definitions (YAML + Java DSL)

The project intentionally uses both Spring Cloud Gateway configuration styles:

**1. YAML Routes (`APIGatewayService/src/main/resources/application.yaml`)**

| Route ID | Predicate | Target URI | Filters | Why Ordered This Way |
| --- | --- | --- | --- | --- |
| `Auth-Admin-Service` | `Path=/auth/admin/**` | `lb://AUTH-SERVICE` | `AuthenticationFilter` → `RoleFilter(ROLE_ADMIN)` | **Must come before `/auth/**`!** Routes are matched top-to-bottom. If `Auth-Public-Service` appeared first, `/auth/admin/register` would match `/auth/**` and bypass authentication and admin role checks. |
| `Auth-Public-Service` | `Path=/auth/**` | `lb://AUTH-SERVICE` | `RequestRateLimiter` (`perIPKeyResolver`, `replenishRate=3`, `burstCapacity=3`) | Protects public login/registration endpoints from brute-force and spam attacks using client IP since the caller does not have a JWT yet. |

**2. Java DSL Route (`FilterChainConfig.java`)**

`SERVICE-A` matches `/service-a/**` and forwards to `lb://SERVICE-A` through a 6-step filter pipeline:

```text
Incoming Request: GET /service-a/data
  │
  ▼  GlobalLoggingFilter (Ordered.HIGHEST_PRECEDENCE — runs on ALL routes)
  │    - Reads or generates X-Request-Id, attaches to request & response
  │    - Starts System.nanoTime() timer
  ▼
  1. rewritePath("/service-a/(?<segment>.*)", "/${segment}")
       → /service-a/data becomes /data before hitting ServiceA
  ▼
  2. AuthenticationFilter
       → Checks RouteValidator.isSecured (bypasses /auth/user/register, /auth/login, /eureka)
       → Extracts & validates "Authorization: Bearer <jwt>" using JwtUtil
       → STRIPS incoming X-User-Id, X-User-Name, X-User-Role, and Authorization
       → INJECTS trusted X-User-Id, X-User-Name, X-User-Role from verified JWT claims
       → Returns 401 Unauthorized on missing/invalid/expired token
  ▼
  3. RoleFilter (requiredRole = "ROLE_USER")
       → Reads trusted X-User-Role header
       → Allows if X-User-Role equals requiredRole OR equals "ROLE_ADMIN" (admin override)
       → Returns 403 Forbidden otherwise
  ▼
  4. RequestRateLimiter (RedisRateLimiter(5, 5) + perJWTKeyResolver)
       → Key = "USER:" + X-User-Id
       → Replenish rate: 5 tokens/sec | Burst capacity: 5 tokens
       → Returns 429 Too Many Requests when bucket is empty
  ▼
  5. Retry
       → Up to 3 retries
       → Only idempotent methods: GET, PUT
       → Only transient statuses: 502 (Bad Gateway), 503 (Service Unavailable), 504 (Gateway Timeout)
       → Exponential backoff: firstBackoff=100ms, maxBackoff=1s, factor=2, basedOnPreviousDelay=true
  ▼
  6. CircuitBreaker ("CIRCUIT-BREAKER")
       → Sliding window: 100 calls
       → Failure rate threshold: 80%
       → Open state wait duration: 2s
       → Half-open permitted calls: 10
       → TimeLimiter timeout: 2s
       → Fallback URI: forward:/fallback/message (FallbackController → 503 Service Unavailable)
  ▼
Downstream: lb://SERVICE-A/data
```

> **Why must `AuthenticationFilter` run BEFORE `perJWTKeyResolver` rate limiting?**
> Look at `RateLimiterConfig.java`: `perJWTKeyResolver()` reads the `X-User-Id` header and returns `Mono.error(new IllegalStateException("X-User-Id missing before JWT rate limiting"))` if it is blank. That header only exists after `AuthenticationFilter` verifies the JWT and injects it.

#### Deep Dive on Key Gateway Components

- **`AuthenticationFilter.java` + `JwtUtil.java` + `RouteValidator.java`**
  - `RouteValidator.openApiEndpoints` defines `/auth/user/register`, `/auth/login`, and `/eureka` as public bypass paths.
  - `JwtUtil` initializes an HMAC secret key via `Keys.hmacShaKeyFor(...)` using `JWT_SECRET` from environment variables. `parseSignedClaims(token)` validates both the cryptographic signature and token expiration (`exp`).
  - **Security detail (Header Spoofing Prevention):** Before adding verified identity headers, the filter explicitly calls `httpHeaders.remove("X-User-Id")`, `remove("X-User-Name")`, `remove("X-User-Role")`, and `remove(HttpHeaders.AUTHORIZATION)`. Removing `X-User-*` prevents a malicious client from sending a forged `X-User-Role: ROLE_ADMIN` header, and removing `Authorization` applies least privilege so downstream services never see the raw bearer token.

- **`RoleFilter.java`**
  - Implements fine-grained RBAC using the gateway-injected `X-User-Role` header.
  - Grants `ROLE_ADMIN` a global override so admins can access `ROLE_USER` routes without duplicating role rules.

- **`RateLimiterConfig.java`**
  - **`perIPKeyResolver` (`@Primary`)**: Checks `X-Forwarded-For` first (taking the leftmost IP if behind a reverse proxy/load balancer) and falls back to `exchange.getRequest().getRemoteAddress()`. Used on public `/auth/**` routes.
  - **`perJWTKeyResolver`**: Keys on `"USER:" + X-User-Id`. Used on authenticated `/service-a/**` routes so users behind the same office/university NAT IP do not throttle each other.
  - **`redisRateLimiter()`**: Default bean configured with `new RedisRateLimiter(5, 5)` (5 req/s sustained, burst of 5). The public `/auth/**` YAML route overrides this to `3` replenish / `3` burst.

- **`CircuitBreakerConfig.java` + `FallbackController.java`**
  - Registers a `Customizer<ReactiveResilience4JCircuitBreakerFactory>` targeting the named breaker `"CIRCUIT-BREAKER"`.
  - Actual runtime configuration:
    - `slidingWindowSize = 100`
    - `failureRateThreshold = 80` (trips OPEN when ≥ 80% of recorded calls fail/time out)
    - `waitDurationInOpenState = 2s`
    - `permittedNumberOfCallsInHalfOpenState = 10`
    - `timeoutDuration = 2s` (via `TimeLimiterConfig`)
  - When open or timed out, the gateway forwards internally to `FallbackController` (`GET /fallback/message`), which returns HTTP `503 Service Unavailable` with `"The service is currently unavailable. Please try again later."`.

- **`GlobalLoggingFilter.java` + `logback-spring.xml`**
  - Runs at `Ordered.HIGHEST_PRECEDENCE` so it wraps every request—including ones rejected by auth, role, or rate-limit filters.
  - Propagates or generates a UUID **`X-Request-Id`** on both the forwarded downstream request and the outgoing response so a client or engineer can trace a single request across logs.
  - Uses `System.nanoTime()` (monotonic clock, immune to NTP wall-clock jumps) to compute `latencyMs`.
  - Emits structured key-value fields (`event`, `requestId`, `route`, `method`, `path`, `status`, `latencyMs`, `clientIp`, `targetUri`, plus optional `serviceError` from `X-Service-Error` response header).
  - Maps HTTP status to log level for clean filtering:
    - `429` → `WARN` (`event=rate_limit_rejected`)
    - `5xx` → `ERROR` (`event=gateway_5xx_error`)
    - `4xx` → `WARN` (`event=gateway_request`)
    - `2xx`/`3xx` → `INFO` (`event=gateway_request`)
  - `handleGatewayError` catches unhandled reactive exceptions, logs `event=gateway_exception`, and (if the response is not already committed) returns a `500` JSON body containing `error`, `requestId`, and `details`.
  - `logback-spring.xml` uses Spring Boot's `StructuredLogEncoder` with `logstash` JSON formatting on both `Console` (stdout for Docker/Alloy) and a `RollingFileAppender` (`./logs/gw_log.log`, rotating at `10MB`, keeping `7` days, capped at `1GB`).

- **`GatewayRouteMetrics.java` & Micrometer Config**
  - Listens for `ApplicationReadyEvent` and `RefreshRoutesResultEvent` (when `isSuccess()` is true).
  - Synchronizes a custom `gateway.route.info` gauge (`1.0`) tagged with `routeId` and `routeUri`, automatically removing gauges for deleted/updated routes.
  - `application.yaml` enables percentile histograms for `spring.cloud.gateway.requests` and `http.server.requests` (`5ms` to `10s`), exposes `/actuator/prometheus` unrestricted, tags all metrics with `application`, and registers Resilience4j circuit breaker health indicators.

---

### 3.2 Auth Service (`AuthService`)

The Auth Service is the system's **identity provider**. It focuses strictly on registering accounts, verifying passwords, and issuing JWTs.

#### Endpoints (`AuthController.java` & `HelloController.java`)

| Method & Path | Status | Description |
| --- | --- | --- |
| `POST /auth/user/register` | `201 Created` | Registers a new user with role `ROLE_USER` (public via gateway) |
| `POST /auth/admin/register` | `201 Created` | Registers a new admin with role `ROLE_ADMIN` (protected by `ROLE_ADMIN` at gateway) |
| `POST /auth/login` | `200 OK` | Verifies credentials against BCrypt hash and returns `TokenResponseDTO(token, "Bearer", expiresIn)` |
| `GET /user/hello` | `200 OK` | Simple test endpoint (`HelloController`) returning `"Auth Service say hello :)"` |

#### Security Design (`SecurityConfig.java`)

- Disables `csrf` (not needed for stateless Bearer-token REST APIs), `formLogin`, and `httpBasic`.
- Uses `.anyExchange().permitAll()`.
- A `JwtFilter` class exists in the codebase, but it is **intentionally not added** to the security chain because JWT authentication and RBAC are centralized at `api-gateway`, and `auth-service` is not exposed outside the Docker internal network.
- Exposes a `BCryptPasswordEncoder` bean for password hashing and verification.

> **Interview nuance to mention proactively:** Relying purely on the gateway (perimeter security) works for an isolated Docker network, **but** in a production Zero-Trust environment, someone who compromises another internal container could reach `auth-service:8100` directly and call `/auth/admin/register`. In production, you would re-enable internal JWT validation or add **mTLS / service mesh** authentication between services.

#### Persistence, DTOs & Error Handling

- **Schema (`schema.sql`)**: Creates `users (id BIGSERIAL PRIMARY KEY, name VARCHAR(255), username VARCHAR(255) UNIQUE NOT NULL, password VARCHAR(255) NOT NULL, role VARCHAR(20) DEFAULT 'ROLE_USER')`. Mounted into Postgres `/docker-entrypoint-initdb.d/schema.sql` and also configured via `spring.sql.init.mode=always` for local runs.
- **Reactive Repository (`UserRepo.java`)**: Extends `R2dbcRepository<User, Long>` with `Mono<User> findUserByUsername(String username)`.
- **Password & Token Logic (`AuthService.java`, `JwtUtil.java`)**:
  - Registration hashes the raw password with BCrypt, saves reactively, and translates the PostgreSQL unique-constraint violation (`users_username_key`) into `UsernameAlreadyExistsException`.
  - Login fetches the user, filters with `passwordEncoder.matches(...)`, issues a JWT containing `sub` (stringified `userId`), `username`, `role`, `iat`, and `exp` (`now + JWT_EXPIRATION`, where `example.env` sets `86400000` ms = 24 hours), or emits `401 Unauthorized` (`"Invalid Credentials"`).
- **DTOs (Java `record`s)**:
  - `UserRequestDTO`: immutable record with Jakarta Validation (`@NotBlank`, `@Size` for `name` 2–50, `username` 4–20, `password` min 8).
  - `UserResponseDTO`: returns `username`, `name`, `role`, and `createdAt` (never exposes `password`!).
  - `TokenResponseDTO`: returns `token`, `type` (`"Bearer"`), and `expiresIn`.
- **RFC 7807 Error Responses (`GlobalExceptionHandler.java`)**:
  - Uses Spring's `ProblemDetail` for consistent JSON errors:
    - `UsernameAlreadyExistsException` → `409 Conflict`
    - `WebExchangeBindException` → `400 Bad Request` with a structured `errors` map of `{ field: message }`
    - Uncaught `Exception` → `500 Internal Server Error` without leaking stack traces

---

### 3.3 Service Discovery (`DiscoveryService`)

- Annotated with `@EnableEurekaServer`.
- Runs in **standalone mode** in Docker Compose:
  - `EUREKA_CLIENT_FETCH_REGISTRY=false`
  - `EUREKA_CLIENT_REGISTER_WITH_EUREKA=false`
  - `EUREKA_SERVER_ENABLE_SELF_PRESERVATION=false` (good for dev/single-node Docker so stopped containers are evicted promptly instead of staying in the registry during self-preservation mode; in production HA clusters, self-preservation is usually kept enabled to survive transient network partitions).
- All client services (`api-gateway`, `auth-service`, `service-a`, `service-b`, `admin-server`) set `EUREKA_INSTANCE_PREFER_IP_ADDRESS=true` so Eureka registers reachable container IPs instead of hostnames that may fail DNS lookup inside certain environments.
- **What happens if Eureka goes down temporarily?** Each Eureka client caches the registry locally and keeps refreshing periodically, so existing services continue routing traffic to known instances until the registry recovers (though brand-new instances cannot be discovered during the outage).

---

### 3.4 Downstream Microservices (`ServiceA` & `ServiceB`)

Both are Spring WebMVC (`spring-boot-starter-webmvc`) services registered with Eureka.

#### `ServiceA` (`:8081`)

- Annotated with `@SpringBootApplication`, `@EnableDiscoveryClient`, and `@EnableFeignClients`.
- Genuine business/demo endpoints:
  - `GET /hello` → returns `"Hello this is Service A"`.
  - `GET /data` → calls `serviceB_interface.getData()` via OpenFeign and returns `"Data from Service A | " + data`.
- **Declarative Client (`ServiceBInterface.java`)**:
  ```java
  @FeignClient(
      name = "SERVICE-B",
      contextId = "ServiceBInterfacegetData",
      fallback = ServiceBFallback.class
  )
  public interface ServiceBInterface {
      @GetMapping("/data")
      String getData();
  }
  ```
- **Graceful Degradation (`ServiceBFallback.java`)**:
  - Returns `"Service B is currently down. Returning default system data."` whenever the OpenFeign call fails or its circuit breaker is open.
- **Circuit Breaker Configuration (`ServiceA/src/main/resources/application.yaml`)**:
  - `spring.cloud.openfeign.circuitbreaker.enabled: true`
  - Breaker instance `ServiceBInterfacegetData`:
    - `slidingWindowSize: 10`
    - `minimumNumberOfCalls: 5`
    - `failureRateThreshold: 50` (trips OPEN if ≥ 50% of calls fail after at least 5 calls)
    - `waitDurationInOpenState: 10s`
    - `registerHealthIndicator: true` & `allowHealthIndicatorToFail: true`

#### `ServiceB` (`:8090`)

- Simple downstream leaf service exposing `GET /data` → `"this is data from Service B"`.
- Exists to demonstrate multi-hop service-to-service communication (`Client → API Gateway → Service A → Service B`) using Eureka service discovery without hardcoded URLs.

---

### 3.5 Observability & Monitoring

The project uses a clean separation between **health inspection**, **metrics**, and **logs**:

1. **Spring Boot Admin (`AdminServer`, `:9090`)**
   - `@EnableAdminServer` + `@EnableDiscoveryClient`.
   - Configured with `SPRING_BOOT_ADMIN_DISCOVERY_SERVICES=*` so any service registered with Eureka automatically appears in the Admin dashboard.
   - Polls each service's Actuator endpoints to display up/down health, environment properties, JVM metrics, and Resilience4j circuit breaker states (`show-details: always` on `AuthService`, `ServiceA`, `ServiceB`).

2. **Grafana Alloy (`:12345`) → Prometheus (`:9091`) & Loki (`:3100`)**
   - Configured in `config.alloy`:
     - **Metrics pipeline**: `prometheus.scrape "api_gateway"` scrapes `api-gateway:${SERVER_PORT_GATEWAY}/actuator/prometheus` every `${SCRAPE_INTERVAL_SECONDS:-15}s` and pushes samples via `prometheus.remote_write` to `http://prometheus:${SERVER_PORT_PROMETHEUS}/api/v1/write`. Prometheus runs with `--web.enable-remote-write-receiver` and stores time-series data in the `prometheus_data` volume.
     - **Logs pipeline**: `discovery.docker` reads `/var/run/docker.sock:ro`, filters strictly to container name `/api-gateway`, relabels the name as `container`, and ships structured Logstash JSON stdout logs via `loki.source.docker` to `http://loki:3100/loki/api/v1/push` (persisted in `loki_data`).

---

### 3.6 Docker & Multi-Stage Build (`Dockerfile`, `docker-compose.yml`)

- **Shared Multi-Stage `Dockerfile`**:
  - **Builder stage (`eclipse-temurin:25-jdk-noble`)**: Installs Maven, accepts `ARG SERVICE_PATH`, copies only that service's `pom.xml` and `src/`, and runs `mvn -f ./service/pom.xml clean package -nsu -DskipTests -Dmaven.test.skip=true` using a BuildKit locked cache mount (`--mount=type=cache,target=/root/.m2,sharing=locked`). Sharing `.m2` dramatically speeds up rebuilding 6 Spring Boot services.
  - **Runtime stage (`eclipse-temurin:25-jre-noble`)**: Installs `wget` (used by container healthchecks) and copies only the compiled `app.jar`. Smaller image, faster pulls, and no build tools or source code inside the running container.
- **Healthcheck-Driven Startup Ordering**:
  - `postgres` (`pg_isready`), `redis` (`redis-cli ping`), `discovery-service` (`/eureka/apps`), and `auth-service`, `service-a`, `service-b` (`/actuator/health`) all define Docker healthchecks.
  - `api-gateway` uses `depends_on` with `condition: service_healthy` on `redis`, `discovery-service`, and `auth-service` so it only starts accepting traffic once core dependencies are genuinely ready (not just container-started).
- **Persistent Volumes**: `postgres_data`, `prometheus_data`, `loki_data`, and `alloy_data`.

---

## 4. End-to-End Request Walkthroughs (Whiteboard-Ready)

### Walkthrough 1: User Registration & Login

1. **Register**: Client sends `POST http://localhost:8080/auth/user/register` with `{ "name": "...", "username": "...", "password": "..." }`.
   - `GlobalLoggingFilter` assigns `X-Request-Id` and starts the timer.
   - Gateway matches `Auth-Public-Service` (`Path=/auth/**`).
   - `RequestRateLimiter` checks Redis bucket for client IP (`replenishRate=3`, `burstCapacity=3`). If empty → returns `429`.
   - Gateway resolves `lb://AUTH-SERVICE` from Eureka and forwards to `auth-service:8100`.
   - `AuthService` validates DTO (`@Valid`), hashes password with BCrypt, assigns `ROLE_USER`, inserts into PostgreSQL via R2DBC.
   - Returns `201 Created` with `UserResponseDTO` (or `409 Conflict` `ProblemDetail` if username already exists).
2. **Login**: Client sends `POST http://localhost:8080/auth/login` with credentials.
   - Same public rate-limit and routing path.
   - `AuthService` queries `users` reactively, checks `BCryptPasswordEncoder.matches(...)`, signs a JWT (`HS256`) containing `sub=userId`, `username`, `role`, `iat`, `exp`.
   - Returns `200 OK` with `{ "token": "<jwt>", "type": "Bearer", "expiresIn": 86400000 }`.

### Walkthrough 2: Authenticated Multi-Hop Request (`GET /service-a/data`)

1. Client sends `GET http://localhost:8080/service-a/data` with header `Authorization: Bearer <jwt>`.
2. `GlobalLoggingFilter` attaches `X-Request-Id` and records `startNanos`.
3. Gateway matches route `SERVICE-A` (`Path=/service-a/**`).
4. `rewritePath` transforms `/service-a/data` → `/data`.
5. `AuthenticationFilter` verifies the JWT signature and expiry, strips any client-supplied `X-User-*` and `Authorization` headers, and injects trusted `X-User-Id`, `X-User-Name`, and `X-User-Role`.
6. `RoleFilter` verifies `X-User-Role` is `ROLE_USER` or `ROLE_ADMIN`.
7. `RequestRateLimiter` consumes 1 token from Redis key `"USER:<userId>"` (rate 5/s, burst 5).
8. `Retry` and `CircuitBreaker` (`CIRCUIT-BREAKER`) wrap the outbound call.
9. `NettyRoutingFilter` resolves `lb://SERVICE-A` via Eureka and sends `GET /data` (with `X-Request-Id` and `X-User-*`).
10. `ServiceA` calls `ServiceBInterface.getData()` via OpenFeign (wrapped by `ServiceBInterfacegetData` circuit breaker), resolving `SERVICE-B` from Eureka.
11. `ServiceB` returns `"this is data from Service B"`.
12. `ServiceA` returns `"Data from Service A | this is data from Service B"`.
13. `GlobalLoggingFilter` finishes, writes a structured Logstash JSON line (`status=200`, `route=SERVICE-A`, `latencyMs=...`, `requestId=...`), and returns the response with `X-Request-Id`.

### Walkthrough 3: Failure & Protection Scenarios

| Scenario | Where It Stops | HTTP Response | Why It Matters |
| --- | --- | --- | --- |
| Missing/expired/tampered JWT | `AuthenticationFilter` | `401 Unauthorized` | Downstream services never process unauthenticated traffic |
| Valid `ROLE_USER` JWT calling `/auth/admin/register` | `RoleFilter` | `403 Forbidden` | Enforces least privilege at the edge |
| Rapid burst exceeding bucket on `/auth/**` or `/service-a/**` | `RequestRateLimiter` (Redis) | `429 Too Many Requests` (logged at `WARN`, `event=rate_limit_rejected`) | Stops abuse/brute-force before CPU or DB are hit |
| `ServiceB` is down while `ServiceA` is healthy | `ServiceA` Feign CB → `ServiceBFallback` | `200 OK` with `"Data from Service A \| Service B is currently down. Returning default system data."` | **Graceful degradation** — partial outage doesn't break the whole response |
| `ServiceA` times out (> 2s) or returns `502`/`503`/`504` | Gateway `Retry` → `CircuitBreaker` → `FallbackController` | `503 Service Unavailable` (`"The service is currently unavailable. Please try again later."`) | Prevents hanging connections and gives recovering instances breathing room |

---

## 5. Interview Preparation Guide (Intern / Fresher Role)

### Frequently Asked Questions & Strong Answers

#### 1. Why did you use Spring Cloud Gateway (WebFlux) instead of Spring MVC?
> Spring MVC runs on a thread-per-request servlet model (Tomcat). Because an API Gateway is almost purely I/O-bound (waiting on network calls to downstream services and Redis), threads sit idle waiting for responses, limiting concurrency and increasing memory overhead. Spring Cloud Gateway runs on **WebFlux + Netty**, using non-blocking event-loop I/O so a small pool of threads can serve thousands of concurrent requests.

#### 2. Why does `AuthService` use R2DBC instead of standard JPA/Hibernate?
> `AuthService` is built on WebFlux. If you used blocking JDBC/JPA on a Netty event-loop thread, a slow query would block that thread and stall every other request sharing it. **R2DBC** (`r2dbc-postgresql`) keeps database I/O non-blocking end to end so the reactive pipeline stays efficient.

#### 3. How does your rate limiter work, and why Redis instead of an in-memory map?
> It uses the **Token Bucket algorithm** via Spring Cloud Gateway's `RedisRateLimiter`. Each key (IP or User ID) has a bucket with a `burstCapacity` and a `replenishRate` (tokens added per second). Each request takes one token; if the bucket is empty, the gateway rejects it with `429 Too Many Requests`. Storing buckets in **Redis** ensures state is shared atomically across multiple gateway instances—an in-memory map would multiply the effective limit by the number of replicas.

#### 4. Why do you strip `X-User-Id`, `X-User-Name`, `X-User-Role`, and `Authorization` in `AuthenticationFilter`?
> Two reasons: **preventing header spoofing** and **least privilege**. If a client manually sends `X-User-Role: ROLE_ADMIN` in their request and we only appended headers without removing existing ones, a downstream service could read the spoofed header first and grant admin access. Removing the raw `Authorization` header also ensures downstream services don't receive sensitive bearer tokens they don't need.

#### 5. Why use IP-based rate limiting on `/auth/**` and JWT-based rate limiting on `/service-a/**`?
> On public endpoints like `/auth/login` and `/auth/user/register`, the caller doesn't have a JWT yet, so IP is the only reasonable identifier (protecting against brute force). On authenticated endpoints, keying by `"USER:" + X-User-Id` is fairer and more accurate: multiple legitimate users sharing a college or corporate NAT IP won't exhaust each other's quota, and a single abusive user can't bypass limits simply by switching networks.

#### 6. What is the difference between `401 Unauthorized` and `403 Forbidden`?
> **`401 Unauthorized`** means *authentication failed* — we don't know who you are (missing, malformed, expired, or invalid JWT in `AuthenticationFilter`). **`403 Forbidden`** means *authorization failed* — we verified who you are, but your role doesn't allow this resource (checked in `RoleFilter`).

#### 7. Why does your Retry filter only retry `GET` and `PUT` on `502`/`503`/`504`?
> `GET` and `PUT` are **idempotent** — repeating them leaves the system in the same state as doing them once. Retrying a `POST` (like creating a user or charging a card) could cause duplicate side effects. Similarly, we only retry transient upstream errors (`502`, `503`, `504`), never client errors like `400`/`401`/`403`/`404`. Exponential backoff (`100ms` → `1s`, factor `2`) prevents a retry storm from hammering a recovering service.

#### 8. Explain the Circuit Breaker states and why you have circuit breakers in TWO places.
> A circuit breaker has three states:
> - **Closed**: Requests flow normally; failures are counted in a sliding window.
> - **Open**: Failure rate crossed the threshold, so requests fail fast straight to the fallback without hitting the struggling service.
> - **Half-Open**: After `waitDurationInOpenState`, a limited number of trial requests go through. If they succeed, it closes; if they fail, it opens again.
>
> I have breakers at **two layers**: (1) on the **Gateway** (`CIRCUIT-BREAKER`: 100 calls, 80% threshold, 2s wait, 2s timeout) to protect the edge from an unresponsive `ServiceA`, and (2) inside **`ServiceA`** (`ServiceBInterfacegetData`: 10 calls, min 5 calls, 50% threshold, 10s wait) around OpenFeign calls to `ServiceB` so `ServiceA` can degrade gracefully via `ServiceBFallback` instead of failing the whole request.

#### 9. How does `lb://SERVICE-A` work, and what happens if Eureka goes down temporarily?
> The `lb://` scheme tells Spring Cloud LoadBalancer to look up healthy instances registered under `SERVICE-A` in Eureka and choose one (default Round-Robin). Because Eureka clients cache the registry locally, existing traffic keeps flowing to already-discovered instances during a brief Eureka outage—only new instances or removals won't be reflected until Eureka returns.

#### 10. Why does `AuthService` have `.anyExchange().permitAll()` in `SecurityConfig`?
> Because authentication and RBAC are centralized at `api-gateway`, and `auth-service` has no host port exposed in Docker Compose (it's only reachable on the internal bridge network). That said, I recognize the limitation: if another internal service were compromised, it could bypass the gateway. In production Zero-Trust setups, I would enforce service-to-service auth (mTLS) or re-enable JWT validation inside `AuthService`.

#### 11. What is the trade-off between symmetric (`HS256`) and asymmetric (`RS256`) JWT signing?
> Right now, both `AuthService` and `APIGatewayService` share one HMAC secret (`JWT_SECRET`). It's fast and simple, but any service that needs to *verify* tokens also possesses the secret that can *mint* tokens. With **asymmetric signing (`RS256`)**, only `AuthService` holds the private key, and the gateway (or any service) verifies using a public key exposed via a **JWKS** endpoint.

#### 12. How would you implement JWT logout or revocation?
> JWTs are stateless, so you can't "delete" one from the server by default. Common approaches are: (1) short-lived access tokens (e.g., 15 minutes) paired with revocable refresh tokens stored in PostgreSQL/Redis, and/or (2) a **Redis denylist** storing revoked token `jti` IDs with a TTL equal to the token's remaining lifetime.

#### 13. Why bother with `X-Request-Id` and structured Logstash JSON logs?
> In microservices, a single user call hops across multiple containers. Generating or propagating **`X-Request-Id`** lets you grep/query every log line for that single request across services. Structured **JSON logs** let Loki index and query fields (`route`, `status`, `latencyMs`, `event`) reliably instead of fragile regex parsing over plain text.

---

### Known Trade-offs & Production Improvements (Bonus Points!)

Mentioning these proactively shows mature engineering judgment:

1. **Separate `LoginRequestDTO` from `UserRequestDTO`**: Currently `AuthController.login()` reuses `UserRequestDTO`, which validates `@NotBlank name` even though login only needs `username` and `password`. Splitting out a dedicated `LoginRequestDTO` cleans up the API contract.
2. **Asymmetric JWT (`RS256` + JWKS) & Refresh Tokens**: Move away from a single shared HMAC secret and short-circuit token theft with short-lived access tokens + refresh token rotation + Redis denylist.
3. **Zero-Trust Internal Security**: Add mTLS or service-level authentication (and re-enable `JwtFilter` / Spring Security rules inside `AuthService`) so internal services don't rely solely on gateway perimeter trust.
4. **High Availability (HA)**: Run multiple replicas of `api-gateway`, peer-replicated Eureka servers, Redis Sentinel/Cluster, and managed PostgreSQL replication instead of single containers.
5. **Distributed Tracing**: Add OpenTelemetry / Micrometer Tracing with trace IDs exported to Tempo or Jaeger for full latency waterfall visibility across `api-gateway → ServiceA → ServiceB`.
6. **Consistent Gateway Route Port & Naming**: Align local defaults (`8000` in `application.properties` vs `8080` in `example.env`) and note that `application.yaml` sets `API-Gateway-Service` while Docker overrides `SPRING_APPLICATION_NAME=api-gateway`.
7. **Automated Testing & CI**: Add unit/integration tests covering `AuthenticationFilter` header stripping, `RoleFilter`, `RedisRateLimiter` (via Testcontainers), and `CircuitBreaker` fallbacks, and run them in CI rather than skipping tests during the Docker build.

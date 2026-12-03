package com.cyberronin.apigatewayservice.filter;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.event.Level;
import org.springframework.cloud.gateway.filter.GatewayFilterChain;
import org.springframework.cloud.gateway.filter.GlobalFilter;
import org.springframework.cloud.gateway.route.Route;
import org.springframework.cloud.gateway.support.ServerWebExchangeUtils;
import org.springframework.core.Ordered;
import org.springframework.http.HttpStatus;
import org.springframework.http.HttpStatusCode;
import org.springframework.http.MediaType;
import org.springframework.http.server.reactive.ServerHttpRequest;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ServerWebExchange;
import reactor.core.publisher.Mono;

import java.net.InetSocketAddress;
import java.net.URI;
import java.util.HashMap;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.TimeUnit;

@Component
public class GlobalLoggingFilter implements GlobalFilter, Ordered {

    private static final Logger logger = LoggerFactory.getLogger(GlobalLoggingFilter.class);
    private static final String REQUEST_ID_HEADER = "X-Request-Id";
    private final ObjectMapper objectMapper;

    public GlobalLoggingFilter(ObjectMapper objectMapper) {
        this.objectMapper = objectMapper;
    }

    @Override
    public Mono<Void> filter(ServerWebExchange exchange, GatewayFilterChain chain) {
        long startNanos = System.nanoTime();

        // Read incoming X-Request-Id or generate a new one
        String incomingId = exchange.getRequest().getHeaders().getFirst(REQUEST_ID_HEADER);
        String requestId = (incomingId != null && !incomingId.isBlank())
                ? incomingId
                : UUID.randomUUID().toString();

        // Forward X-Request-Id downstream and return it in response headers
        ServerHttpRequest mutatedRequest = exchange.getRequest().mutate()
                .header(REQUEST_ID_HEADER, requestId)
                .build();
        exchange.getResponse().getHeaders().set(REQUEST_ID_HEADER, requestId);

        ServerWebExchange mutatedExchange = exchange.mutate().request(mutatedRequest).build();
        String path = mutatedRequest.getURI().getPath();
        String method = mutatedRequest.getMethod().name();
        String clientIp = extractClientIp(mutatedRequest);

        return chain.filter(mutatedExchange)
                .onErrorResume(ex -> handleGatewayError(mutatedExchange, requestId, ex))
                .doFinally(signalType -> logRequestSummary(mutatedExchange, requestId, method, path, clientIp, startNanos));
    }

    private void logRequestSummary(
            ServerWebExchange exchange,
            String requestId,
            String method,
            String path,
            String clientIp,
            long startNanos
    ) {
        long latencyMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - startNanos);

        HttpStatusCode statusCode = exchange.getResponse().getStatusCode();
        int status = (statusCode != null) ? statusCode.value() : 500;

        Route route = exchange.getAttribute(ServerWebExchangeUtils.GATEWAY_ROUTE_ATTR);
        String routeId = (route != null) ? route.getId() : "unmatched";

        URI target = exchange.getAttribute(ServerWebExchangeUtils.GATEWAY_REQUEST_URL_ATTR);
        String targetUri = (target != null) ? target.toString() : "none";

        String serviceError = exchange.getResponse().getHeaders().getFirst("X-Service-Error");

        // Choose log level based on HTTP status so Loki level filters work cleanly
        Level level = Level.INFO;
        String event = "gateway_request";
        if (status == HttpStatus.TOO_MANY_REQUESTS.value()) {
            level = Level.WARN;
            event = "rate_limit_rejected";
        } else if (status >= 500) {
            level = Level.ERROR;
            event = "gateway_5xx_error";
        } else if (status >= 400) {
            level = Level.WARN;
        }

        var logBuilder = logger.atLevel(level)
                .addKeyValue("event", event)
                .addKeyValue("requestId", requestId)
                .addKeyValue("route", routeId)
                .addKeyValue("method", method)
                .addKeyValue("path", path)
                .addKeyValue("status", status)
                .addKeyValue("latencyMs", latencyMs)
                .addKeyValue("clientIp", clientIp)
                .addKeyValue("targetUri", targetUri);

        if (serviceError != null) {
            logBuilder = logBuilder.addKeyValue("serviceError", serviceError);
        }

        logBuilder.log("{} {} -> {} ({} ms)", method, path, status, latencyMs);
    }

    private Mono<Void> handleGatewayError(ServerWebExchange exchange, String requestId, Throwable ex) {
        logger.atError()
                .addKeyValue("event", "gateway_exception")
                .addKeyValue("requestId", requestId)
                .addKeyValue("path", exchange.getRequest().getURI().getPath())
                .setCause(ex)
                .log("Unhandled gateway exception: {}", ex.getMessage());

        var response = exchange.getResponse();
        if (response.isCommitted()) {
            return Mono.empty();
        }

        try {
            response.setStatusCode(HttpStatus.INTERNAL_SERVER_ERROR);
            response.getHeaders().setContentType(MediaType.APPLICATION_JSON);

            Map<String, Object> body = new HashMap<>();
            body.put("error", "Gateway Error");
            body.put("requestId", requestId);
            body.put("details", ex.getMessage());

            byte[] bytes = objectMapper.writeValueAsBytes(body);
            return response.writeWith(Mono.just(response.bufferFactory().wrap(bytes)));
        } catch (Exception e) {
            return response.setComplete();
        }
    }

    private String extractClientIp(ServerHttpRequest request) {
        String forwardedFor = request.getHeaders().getFirst("X-Forwarded-For");
        if (forwardedFor != null && !forwardedFor.isBlank()) {
            return forwardedFor.split(",")[0].trim();
        }
        InetSocketAddress remoteAddress = request.getRemoteAddress();
        if (remoteAddress != null && remoteAddress.getAddress() != null) {
            return remoteAddress.getAddress().getHostAddress();
        }
        return "unknown";
    }

    @Override
    public int getOrder() {
        return Ordered.HIGHEST_PRECEDENCE;
    }
}
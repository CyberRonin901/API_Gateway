package com.cyberronin.servicea;

import com.cyberronin.servicea.feign.ServiceBInterface;
import io.github.resilience4j.circuitbreaker.CircuitBreaker;
import io.github.resilience4j.circuitbreaker.CircuitBreakerRegistry;
import io.github.resilience4j.circuitbreaker.IllegalStateTransitionException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.cloud.circuitbreaker.resilience4j.Resilience4JCircuitBreakerFactory;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.server.ResponseStatusException;

import java.time.Instant;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ThreadLocalRandom;

@RestController
public class DemoController {

    private static final Logger log = LoggerFactory.getLogger(DemoController.class);
    private static final long MAX_DELAY_MS = 30_000L;
    private static final String DEFAULT_BREAKER_NAME = "ServiceBInterfacegetData";
    private static final List<HttpStatus> RETRYABLE_AND_5XX_STATUSES = List.of(
            HttpStatus.INTERNAL_SERVER_ERROR,
            HttpStatus.BAD_GATEWAY,
            HttpStatus.SERVICE_UNAVAILABLE,
            HttpStatus.GATEWAY_TIMEOUT
    );

    @Autowired
    private ServiceBInterface serviceB_interface;

    @Autowired
    private Resilience4JCircuitBreakerFactory circuitBreakerFactory;

    @GetMapping("/hello")
    public String hello(){
        return "Hello this is Service A";
    }

    @GetMapping("/data")
    public String getData(){
       String data = serviceB_interface.getData();
       return "Data from Service A | " + data;
    }

    @GetMapping("/500Error")
    public String throw500Error(){
        log.error("Simulated unhandled 500 error triggered on /500Error");
        throw new RuntimeException("500 Error");
    }

    @GetMapping("/slow")
    public Map<String, Object> slow(@RequestParam(defaultValue = "2000") long ms) {
        long delayMs = clampDelay(ms);
        log.warn("Simulating high latency on /slow for {} ms", delayMs);
        sleepQuietly(delayMs);
        return Map.of(
                "service", "Service-A",
                "delayedMs", delayMs,
                "message", "Delayed response completed",
                "timestamp", Instant.now().toString()
        );
    }

    @GetMapping("/slow/random")
    public Map<String, Object> slowRandom(
            @RequestParam(defaultValue = "500") long minMs,
            @RequestParam(defaultValue = "3500") long maxMs) {
        long clampedMin = clampDelay(minMs);
        long clampedMax = clampDelay(maxMs);
        long low = Math.min(clampedMin, clampedMax);
        long high = Math.max(clampedMin, clampedMax);
        long delayMs = ThreadLocalRandom.current().nextLong(low, high + 1);

        log.warn("Simulating random high latency on /slow/random for {} ms (range {}-{} ms)", delayMs, low, high);
        sleepQuietly(delayMs);
        return Map.of(
                "service", "Service-A",
                "delayedMs", delayMs,
                "minMs", low,
                "maxMs", high,
                "message", "Random delayed response completed",
                "timestamp", Instant.now().toString()
        );
    }

    @GetMapping("/fail")
    public ResponseEntity<Map<String, Object>> fail(@RequestParam(defaultValue = "500") int status) {
        HttpStatus resolved = HttpStatus.resolve(status);
        if (resolved == null || !resolved.is5xxServerError()) {
            resolved = HttpStatus.INTERNAL_SERVER_ERROR;
        }
        return buildError(resolved, "Simulated " + resolved.value() + " failure from Service-A /fail");
    }

    @GetMapping("/fail/flaky")
    public ResponseEntity<Map<String, Object>> failFlaky(@RequestParam(defaultValue = "0.5") double rate) {
        double clampedRate = Math.max(0.0, Math.min(1.0, rate));
        if (ThreadLocalRandom.current().nextDouble() < clampedRate) {
            HttpStatus status = pickRandom5xx();
            return buildError(status, "Simulated flaky " + status.value() + " failure (rate=" + clampedRate + ")");
        }
        return ResponseEntity.ok(Map.of(
                "service", "Service-A",
                "status", HttpStatus.OK.value(),
                "message", "Request succeeded",
                "rate", clampedRate,
                "timestamp", Instant.now().toString()
        ));
    }

    @GetMapping("/cb/states")
    public Map<String, Object> getCircuitBreakerStates() {
        CircuitBreakerRegistry registry = circuitBreakerFactory.getCircuitBreakerRegistry();
        Map<String, String> states = new LinkedHashMap<>();
        for (CircuitBreaker cb : registry.getAllCircuitBreakers()) {
            states.put(cb.getName(), cb.getState().name());
        }
        return Map.of(
                "service", "Service-A",
                "circuitBreakers", states,
                "timestamp", Instant.now().toString()
        );
    }

    @PostMapping("/cb/{state}")
    public ResponseEntity<Map<String, Object>> setCircuitBreakerState(
            @PathVariable String state,
            @RequestParam(defaultValue = DEFAULT_BREAKER_NAME) String name) {
        CircuitBreaker cb = circuitBreakerFactory.getCircuitBreakerRegistry().circuitBreaker(name);
        String previousState = cb.getState().name();
        String action = state.trim().toLowerCase().replace('-', '_');

        try {
            switch (action) {
                case "open" -> cb.transitionToOpenState();
                case "forced_open" -> cb.transitionToForcedOpenState();
                case "closed" -> cb.transitionToClosedState();
                case "half_open" -> cb.transitionToHalfOpenState();
                case "disabled" -> cb.transitionToDisabledState();
                case "metrics_only" -> cb.transitionToMetricsOnlyState();
                case "reset" -> cb.reset();
                default -> {
                    return ResponseEntity.badRequest().body(Map.of(
                            "service", "Service-A",
                            "status", HttpStatus.BAD_REQUEST.value(),
                            "error", HttpStatus.BAD_REQUEST.getReasonPhrase(),
                            "message", "Unsupported state '" + state
                                    + "'. Allowed: open, forced_open, closed, half_open, disabled, metrics_only, reset",
                            "timestamp", Instant.now().toString()
                    ));
                }
            }
        } catch (IllegalStateTransitionException e) {
            return ResponseEntity.status(HttpStatus.CONFLICT).body(Map.of(
                    "service", "Service-A",
                    "status", HttpStatus.CONFLICT.value(),
                    "error", HttpStatus.CONFLICT.getReasonPhrase(),
                    "breaker", name,
                    "currentState", cb.getState().name(),
                    "message", e.getMessage(),
                    "timestamp", Instant.now().toString()
            ));
        }

        String currentState = cb.getState().name();
        log.warn("Circuit breaker '{}' transitioned from {} to {} (action={})", name, previousState, currentState, action);
        return ResponseEntity.ok(Map.of(
                "service", "Service-A",
                "breaker", name,
                "previousState", previousState,
                "currentState", currentState,
                "action", action,
                "timestamp", Instant.now().toString()
        ));
    }

    private long clampDelay(long ms) {
        return Math.max(0L, Math.min(MAX_DELAY_MS, ms));
    }

    private HttpStatus pickRandom5xx() {
        int index = ThreadLocalRandom.current().nextInt(RETRYABLE_AND_5XX_STATUSES.size());
        return RETRYABLE_AND_5XX_STATUSES.get(index);
    }

    private void sleepQuietly(long delayMs) {
        try {
            Thread.sleep(delayMs);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new ResponseStatusException(
                    HttpStatus.INTERNAL_SERVER_ERROR,
                    "Thread interrupted while simulating latency",
                    e
            );
        }
    }

    private ResponseEntity<Map<String, Object>> buildError(HttpStatus status, String message) {
        log.error("Returning simulated {} ({}): {}", status.value(), status.getReasonPhrase(), message);
        return ResponseEntity.status(status).body(Map.of(
                "service", "Service-A",
                "status", status.value(),
                "error", status.getReasonPhrase(),
                "message", message,
                "timestamp", Instant.now().toString()
        ));
    }
}
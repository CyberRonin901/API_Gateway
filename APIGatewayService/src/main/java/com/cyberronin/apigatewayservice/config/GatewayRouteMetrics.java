package com.cyberronin.apigatewayservice.config;

import io.micrometer.core.instrument.Gauge;
import io.micrometer.core.instrument.Meter;
import io.micrometer.core.instrument.MeterRegistry;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.cloud.gateway.event.RefreshRoutesResultEvent;
import org.springframework.cloud.gateway.route.Route;
import org.springframework.cloud.gateway.route.RouteLocator;
import org.springframework.context.event.EventListener;
import org.springframework.stereotype.Component;

import java.util.HashMap;
import java.util.List;
import java.util.Map;

@Component
public class GatewayRouteMetrics {

    private static final Logger logger = LoggerFactory.getLogger(GatewayRouteMetrics.class);
    private static final String METRIC_NAME = "gateway.route.info";

    private record RegisteredRoute(String routeUri, Meter.Id meterId) {}

    private final RouteLocator routeLocator;
    private final MeterRegistry meterRegistry;
    private final Map<String, RegisteredRoute> registered = new HashMap<>();

    public GatewayRouteMetrics(RouteLocator routeLocator, MeterRegistry meterRegistry) {
        this.routeLocator = routeLocator;
        this.meterRegistry = meterRegistry;
    }

    @EventListener(ApplicationReadyEvent.class)
    public void onApplicationReady() {
        refreshRouteGauges();
    }

    @EventListener(RefreshRoutesResultEvent.class)
    public void onRoutesRefreshed(RefreshRoutesResultEvent event) {
        if (event.isSuccess()) {
            refreshRouteGauges();
        }
    }

    private void refreshRouteGauges() {
        routeLocator.getRoutes()
                .collectList()
                .subscribe(
                        this::syncGauges,
                        err -> logger.warn("Failed to synchronize gateway route metrics", err)
                );
    }

    private synchronized void syncGauges(List<Route> routes) {
        Map<String, String> active = new HashMap<>();
        for (Route route : routes) {
            if (route.getId() != null && !route.getId().isBlank()) {
                String uri = route.getUri() != null ? route.getUri().toString() : "unknown";
                active.put(route.getId(), uri);
            }
        }

        var iterator = registered.entrySet().iterator();
        while (iterator.hasNext()) {
            var entry = iterator.next();
            String activeUri = active.get(entry.getKey());
            if (activeUri == null || !activeUri.equals(entry.getValue().routeUri())) {
                meterRegistry.remove(entry.getValue().meterId());
                iterator.remove();
            }
        }

        for (var entry : active.entrySet()) {
            String routeId = entry.getKey();
            String routeUri = entry.getValue();
            if (!registered.containsKey(routeId)) {
                Gauge gauge = Gauge.builder(METRIC_NAME, () -> 1.0)
                        .strongReference(true)
                        .description("Configured API Gateway routes")
                        .tag("routeId", routeId)
                        .tag("routeUri", routeUri)
                        .register(meterRegistry);
                registered.put(routeId, new RegisteredRoute(routeUri, gauge.getId()));
            }
        }
    }
}

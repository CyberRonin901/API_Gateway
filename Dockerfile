# syntax=docker/dockerfile:1
FROM eclipse-temurin:25-jdk-noble AS builder

RUN apt-get update && apt-get install -y maven && rm -rf /var/lib/apt/lists/*

ARG SERVICE_PATH
WORKDIR /build

# Copy pom.xml and source code
COPY ${SERVICE_PATH}/pom.xml ./service/
COPY ${SERVICE_PATH}/src ./service/src

# Mount a shared, lock-safe Maven cache across all microservices
RUN --mount=type=cache,target=/root/.m2,sharing=locked \
    mvn -f ./service/pom.xml clean package -nsu -DskipTests -Dmaven.test.skip=true

FROM eclipse-temurin:25-jre-noble
RUN apt-get update && apt-get install -y wget && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=builder /build/service/target/app.jar app.jar
EXPOSE 8080
ENTRYPOINT ["java", "-jar", "app.jar"]
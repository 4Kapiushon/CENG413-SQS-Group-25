FROM eclipse-temurin:21-jdk-alpine AS builder
WORKDIR /build
COPY pom.xml ./
RUN mvn -B -q dependency:go-offline
COPY src ./src
RUN mvn -B clean package -DskipTests && mv target/*.jar /build/app.jar

FROM eclipse-temurin:21-jre-alpine AS runner
COPY .vibehub/samples/_shared/alpine-apk-upgrade.sh /tmp/vibehub-alpine-upgrade.sh
RUN sh /tmp/vibehub-alpine-upgrade.sh && rm /tmp/vibehub-alpine-upgrade.sh \
 && addgroup -g 1001 -S app && adduser -S -u 1001 -G app app
USER 1001
COPY --from=builder --chown=1001:1001 /build/app.jar /app/app.jar
EXPOSE 8080
HEALTHCHECK --interval=15s CMD wget -qO- http://localhost:8080/healthz | grep -q ok
ENTRYPOINT ["java","-XX:+UseContainerSupport","-jar","/app/app.jar"]

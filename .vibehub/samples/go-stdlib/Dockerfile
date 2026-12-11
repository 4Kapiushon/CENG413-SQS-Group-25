FROM golang:1.26-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
# Sample uses main.go at repo root (not ./cmd/server).
RUN CGO_ENABLED=0 go build -o /server .

FROM alpine:3.21
COPY .vibehub/samples/_shared/alpine-ca-certificates-upgrade.sh /tmp/vibehub-alpine-ca-upgrade.sh
RUN sh /tmp/vibehub-alpine-ca-upgrade.sh && rm /tmp/vibehub-alpine-ca-upgrade.sh
COPY --from=build /server /server
EXPOSE 8080
USER 65532
HEALTHCHECK --interval=30s --timeout=3s CMD wget -qO- http://localhost:8080/healthz || exit 1
ENTRYPOINT ["/server"]

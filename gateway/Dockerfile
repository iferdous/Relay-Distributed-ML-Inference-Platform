FROM golang:1.26.12-bookworm@sha256:3b99e9aac875be108f84977411858dff8155b1ee26f154a4c025139f7b3353ff AS build

ENV CGO_ENABLED=0 GOTOOLCHAIN=local
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY batcher/ batcher/
COPY cmd/ cmd/
COPY gateway/ gateway/
COPY gen/ gen/
COPY routing/ routing/
COPY cluster/ cluster/
RUN go build -trimpath -ldflags="-s -w" -o /relay-gateway ./cmd/relay-gateway

FROM scratch
COPY --from=build /relay-gateway /relay-gateway
USER 10001:10001
EXPOSE 8080 9090
ENTRYPOINT ["/relay-gateway"]

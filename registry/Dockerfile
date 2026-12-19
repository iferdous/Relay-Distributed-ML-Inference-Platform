FROM golang:1.26.12-bookworm@sha256:3b99e9aac875be108f84977411858dff8155b1ee26f154a4c025139f7b3353ff AS build
ENV CGO_ENABLED=0 GOTOOLCHAIN=local
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY batcher/ batcher/
COPY cluster/ cluster/
COPY cmd/relayctl/ cmd/relayctl/
COPY gen/ gen/
COPY registry/ registry/
COPY routing/ routing/
RUN go build -trimpath -ldflags="-s -w" -o /relayctl ./cmd/relayctl

FROM scratch
COPY --from=build /relayctl /relayctl
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
USER 10001:10001
ENTRYPOINT ["/relayctl"]

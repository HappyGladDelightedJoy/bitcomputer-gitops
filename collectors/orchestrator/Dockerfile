FROM gcr.io/distroless/static-debian12:nonroot@sha256:afa5c872c891853ca7fcf1f12c3edb23f7eeef36189728842dd51042ff57f7ab
COPY --chown=65532:65532 .build/dist/otelcol-orchestrator /otelcol-orchestrator
USER 65532:65532
ENTRYPOINT ["/otelcol-orchestrator"]
CMD ["--config=/conf/relay.yaml"]

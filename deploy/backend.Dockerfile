FROM rust:1.96-bookworm AS build
WORKDIR /workspace
COPY backend/Cargo.toml backend/Cargo.lock backend/
COPY backend/src backend/src
COPY backend/migrations backend/migrations
COPY contracts/schemas contracts/schemas
COPY contracts/examples/synthetic-telemetry.json contracts/examples/
RUN cargo build --manifest-path backend/Cargo.toml --locked --release

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/*
RUN install -d -o 65534 -g 65534 /var/lib/citylens
COPY --from=build /workspace/backend/target/release/citylens-backend /usr/local/bin/
USER 65534:65534
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/citylens-backend"]

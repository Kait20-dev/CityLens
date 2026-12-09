FROM rust:1.96-bookworm AS build
WORKDIR /workspace
COPY backend/Cargo.toml backend/Cargo.lock backend/
COPY backend/src backend/src
COPY contracts/examples/synthetic-telemetry.json contracts/examples/
RUN cargo build --manifest-path backend/Cargo.toml --locked --release

FROM debian:bookworm-slim
COPY --from=build /workspace/backend/target/release/citylens-backend /usr/local/bin/
USER 65534:65534
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/citylens-backend"]

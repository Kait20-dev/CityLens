PYTHON ?= python3
BUILD_DIR ?= build/engine

.PHONY: check check-engine check-backend check-frontend check-contracts
check: check-engine check-backend check-frontend check-contracts

check-engine:
	cmake -S . -B "$(BUILD_DIR)" -G Ninja
	cmake --build "$(BUILD_DIR)"
	ctest --test-dir "$(BUILD_DIR)" --output-on-failure

check-backend:
	cargo fmt --manifest-path backend/Cargo.toml -- --check
	cargo clippy --manifest-path backend/Cargo.toml --locked --all-targets -- -D warnings
	cargo test --manifest-path backend/Cargo.toml --locked

check-frontend:
	npm --prefix frontend run lint
	npm --prefix frontend run typecheck
	npm --prefix frontend run build

check-contracts:
	$(PYTHON) scripts/validate_contracts.py

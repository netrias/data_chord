set shell := ["bash", "-cu"]

default:
	@just --list

sync:
	# Security: use the committed lockfile for normal dependency installs.
	uv sync --frozen --all-extras
	npm ci

lint:
	uv run pre-commit run --all-files --show-diff-on-failure

complexity:
	uv run --frozen ruff check --config ruff-complexity.toml --ignore-noqa src backend

dead-code:
	uv run vulture

typecheck:
	npm run typecheck:py

typecheck-ty:
	uv run --frozen --all-extras ty check

test:
	uv run pytest

test-e2e:
	npm run test:e2e

perf-e2e:
	npm run perf:e2e

perf-staging-login base_url="" target="bdf":
	@set -euo pipefail; \
	umask 077; \
	url="{{base_url}}"; \
	if [ -z "$url" ]; then url="${DATA_CHORD_STAGING_URL:-}"; fi; \
	if [ -z "$url" ]; then \
		url="https://$(python3 infra/scripts/environment.py get environments/{{target}}/staging.json {{target}} staging domain_name)"; \
	fi; \
	mkdir -p .auth; \
	echo "Log in, open Stage 1, then close the browser to save private authentication state."; \
	./node_modules/.bin/playwright codegen --save-storage=".auth/{{target}}-staging.json" "$url/stage-1"; \
	chmod 600 ".auth/{{target}}-staging.json"

perf-staging base_url="" target="bdf":
	@set -euo pipefail; \
	url="{{base_url}}"; \
	if [ -z "$url" ]; then url="${DATA_CHORD_STAGING_URL:-}"; fi; \
	if [ -z "$url" ]; then \
		url="https://$(python3 infra/scripts/environment.py get environments/{{target}}/staging.json {{target}} staging domain_name)"; \
	fi; \
	state_path="${PERF_STORAGE_STATE_PATH:-.auth/{{target}}-staging.json}"; \
	echo "Running staging performance journey against $url"; \
	PERF_STORAGE_STATE_PATH="$state_path" PERF_TARGET="{{target}}" PLAYWRIGHT_BASE_URL="$url" npm run perf:staging

e2e-install:
	# Security: npm ci enforces the lockfile and .npmrc package age gate.
	npm ci
	./node_modules/.bin/playwright install

app:
	uv run uvicorn backend.app.main:app --host localhost --port 8000

app-reload:
	DEV_MODE=true uv run uvicorn backend.app.main:app --host localhost --port 8000 --reload --reload-exclude .venv

# Compatibility alias for the isolated container demo.
demo: demo-docker

# Build and run the current working tree in a disposable Docker container.
demo-docker:
	bash scripts/run_demo.sh

# Run the current working tree with reload from the synchronized local environment.
demo-local:
	@if [ ! -x "${UV_PROJECT_ENVIRONMENT:-.venv}/bin/python" ]; then \
		echo "The local demo needs a synchronized environment. Run 'just sync' first." >&2; \
		exit 1; \
	fi
	"${UV_PROJECT_ENVIRONMENT:-.venv}/bin/python" -m scripts.run_demo_local

js-test:
	npm test

# Syntax-check all frontend JavaScript files (catches duplicate declarations, syntax errors)
js-check:
	@echo "Checking JavaScript syntax..."
	@bash scripts/check-js-syntax.sh
	@echo "All JavaScript files pass syntax check"

verify-local-inference-container:
	uv run --extra local-inference python -m scripts.verify_local_inference_container

infra-fmt:
	tofu -chdir=infra fmt -recursive

infra-validate:
	tofu -chdir=infra validate
	tofu -chdir=infra/customer-platform validate
	tofu -chdir=infra/modules/data-plane validate

infra-test:
	tofu -chdir=infra test
	tofu -chdir=infra/customer-platform test
	tofu -chdir=infra/modules/data-plane test
	bash infra/tests/deployment_flow_test.sh
	bash scripts/check-shell-syntax.sh

# Save and show a read-only deployment forecast.
plan target stage:
	infra/scripts/deploy.sh {{target}} {{stage}} plan

# Apply checked saved plans, build the image, and verify health.
deploy target stage:
	infra/scripts/deploy.sh {{target}} {{stage}} deploy

# Save and show a customer-platform forecast from a bootstrap handoff.
customer-plan target stage handoff:
	infra/scripts/customer-platform-deploy.sh {{target}} {{stage}} plan {{handoff}}

# Apply the checked customer-platform data-plane plan.
customer-deploy target stage handoff:
	infra/scripts/customer-platform-deploy.sh {{target}} {{stage}} deploy {{handoff}}

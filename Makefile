# z911empire.com — common tasks. See CLAUDE.md.

AWS_PROFILE ?= cdk
AWS_REGION  ?= us-east-1
CDK         := npx -y aws-cdk@2
TAILWIND_VERSION := v4.3.5

UNAME_S := $(shell uname -s | tr A-Z a-z)
UNAME_M := $(shell uname -m)
TW_OS   := $(if $(filter darwin,$(UNAME_S)),macos,linux)
TW_ARCH := $(if $(filter arm64 aarch64,$(UNAME_M)),arm64,x64)
TAILWIND := bin/tailwindcss-$(TAILWIND_VERSION)

# Game origin hostname for the CloudFront game behaviors. Auto-detected from the
# Z911GameStack `GameOriginDomain` output when that stack exists; override with
# `make deploy-site GAME_ORIGIN=<host>` (or GAME_ORIGIN= to force none).
GAME_ORIGIN ?= $(shell aws cloudformation describe-stacks --stack-name Z911GameStack \
	--profile $(AWS_PROFILE) --region $(AWS_REGION) \
	--query "Stacks[0].Outputs[?OutputKey=='GameOriginDomain'].OutputValue" \
	--output text 2>/dev/null | grep -v '^None$$')

# Local game server (see CLAUDE.md "Game server"). Clerk keys, the host allowlist and the session
# secret come from ./.env (gitignored), which the server loads itself.
MAD_XIX_PORT     ?= 8911
MAD_XIX_DB       ?= mad_xix.db
GAME_ENV := MAD_XIX_PORT=$(MAD_XIX_PORT) MAD_XIX_DB=$(MAD_XIX_DB)

.PHONY: help install lint format typecheck test check css css-watch game-css game-css-watch \
	serve dev seed-demo synth diff-site deploy-site site-url

help:
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

install: ## Install Python deps (uv) and the Tailwind standalone CLI
	uv sync
	@$(MAKE) --no-print-directory $(TAILWIND)

$(TAILWIND):
	mkdir -p bin
	curl -sSfL -o $@ https://github.com/tailwindlabs/tailwindcss/releases/download/$(TAILWIND_VERSION)/tailwindcss-$(TW_OS)-$(TW_ARCH)
	chmod +x $@

lint: ## Ruff lint + format check
	uv run ruff check .
	uv run ruff format --check .

format: ## Auto-fix lint and format
	uv run ruff check --fix .
	uv run ruff format .

typecheck: ## mypy (strict)
	uv run mypy

test: ## Run the pytest suite (game engine)
	uv run pytest

check: lint typecheck test ## Lint + typecheck + tests

css: $(TAILWIND) ## Build site CSS (minified) into site/public/styles.css
	$(TAILWIND) -i site/src/styles.css -o site/public/styles.css --minify

css-watch: $(TAILWIND) ## Rebuild site CSS on change
	$(TAILWIND) -i site/src/styles.css -o site/public/styles.css --watch

game-css: $(TAILWIND) ## Build game CSS (minified) into mad_xix/web/static/game.css
	$(TAILWIND) -i mad_xix/web/src/game.css -o mad_xix/web/static/game.css --minify

game-css-watch: $(TAILWIND) ## Rebuild game CSS on change
	$(TAILWIND) -i mad_xix/web/src/game.css -o mad_xix/web/static/game.css --watch

serve: game-css ## Run the game server locally on :$(MAD_XIX_PORT) (needs ./.env, see CLAUDE.md)
	$(GAME_ENV) uv run python -m mad_xix

dev: game-css ## Like serve, with auto-reload on Python changes
	$(GAME_ENV) uv run uvicorn --factory mad_xix.server:app_from_env \
		--host 127.0.0.1 --port $(MAD_XIX_PORT) --ws-max-size 65536 --reload --reload-dir mad_xix

seed-demo: ## Write a fully-populated "Demo" game into $(MAD_XIX_DB) and make it active (restart the server after)
	MAD_XIX_DB=$(MAD_XIX_DB) uv run python -m mad_xix.demo

synth: css ## Synthesize the CDK app
	cd infra && $(CDK) synth --profile $(AWS_PROFILE) -c game_origin=$(GAME_ORIGIN) >/dev/null

diff-site: css ## Show pending changes to Z911SiteStack
	cd infra && $(CDK) diff Z911SiteStack --profile $(AWS_PROFILE) -c game_origin=$(GAME_ORIGIN)

deploy-site: css ## Build CSS, deploy Z911SiteStack (uploads site + invalidates CloudFront)
	@echo "game_origin=$(if $(GAME_ORIGIN),$(GAME_ORIGIN),<none>)"
	cd infra && $(CDK) deploy Z911SiteStack --profile $(AWS_PROFILE) \
		-c game_origin=$(GAME_ORIGIN) --require-approval never

site-url: ## Print the CloudFront distribution id/domain
	@aws cloudformation describe-stacks --stack-name Z911SiteStack \
		--profile $(AWS_PROFILE) --region $(AWS_REGION) \
		--query "Stacks[0].Outputs[].[OutputKey,OutputValue]" --output text

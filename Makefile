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
	serve dev seed-demo synth diff-site deploy-site site-url \
	game-secrets deploy-game diff-game export-game import-ratings destroy-game seed-demo-game \
	seed-rehearsal-game \
	activate-game smoke-prod game-run game-url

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

css: $(TAILWIND) ## Build site art (art/ -> site/public, see docs/assets.md) + CSS into site/public/styles.css
	uv run python scripts/build_art.py site
	$(TAILWIND) -i site/src/styles.css -o site/public/styles.css --minify

css-watch: $(TAILWIND) ## Rebuild site CSS on change
	uv run python scripts/build_art.py site
	$(TAILWIND) -i site/src/styles.css -o site/public/styles.css --watch

game-css: $(TAILWIND) ## Build game art (art/ -> mad_xix/web/static/art) + CSS into mad_xix/web/static/game.css
	uv run python scripts/build_art.py game
	$(TAILWIND) -i mad_xix/web/src/game.css -o mad_xix/web/static/game.css --minify

game-css-watch: $(TAILWIND) ## Rebuild game CSS on change
	uv run python scripts/build_art.py game
	$(TAILWIND) -i mad_xix/web/src/game.css -o mad_xix/web/static/game.css --watch

serve: game-css ## Run the game server locally on :$(MAD_XIX_PORT) (needs ./.env, see CLAUDE.md)
	$(GAME_ENV) uv run python -m mad_xix

dev: game-css ## Like serve, with auto-reload on Python changes
	$(GAME_ENV) uv run uvicorn --factory mad_xix.server:app_from_env \
		--host 127.0.0.1 --port $(MAD_XIX_PORT) --ws-max-size 65536 --reload --reload-dir mad_xix

seed-demo: ## Write a fully-populated "Rehearsal" game into $(MAD_XIX_DB) and make it active (restart the server after)
	MAD_XIX_DB=$(MAD_XIX_DB) uv run python -m mad_xix.demo

synth: css game-css ## Synthesize the CDK app
	cd infra && $(CDK) synth --profile $(AWS_PROFILE) -c game_origin=$(GAME_ORIGIN) >/dev/null

diff-site: css game-css ## Show pending changes to Z911SiteStack
	cd infra && $(CDK) diff Z911SiteStack --profile $(AWS_PROFILE) -c game_origin=$(GAME_ORIGIN)

deploy-site: css game-css ## Build CSS, deploy Z911SiteStack (uploads site + invalidates CloudFront)
	@echo "game_origin=$(if $(GAME_ORIGIN),$(GAME_ORIGIN),<none>)"
	cd infra && $(CDK) deploy Z911SiteStack --profile $(AWS_PROFILE) \
		-c game_origin=$(GAME_ORIGIN) --require-approval never

site-url: ## Print the CloudFront distribution id/domain
	@aws cloudformation describe-stacks --stack-name Z911SiteStack \
		--profile $(AWS_PROFILE) --region $(AWS_REGION) \
		--query "Stacks[0].Outputs[].[OutputKey,OutputValue]" --output text

# ---- Z911GameStack (EC2 game server; see CLAUDE.md "Z911GameStack") -------------------------
GAME_REMOTE := cd infra && uv run python -m z911_infra.game_remote

game-secrets: ## Copy Clerk/OAuth/allowlist secrets from ./.env to SSM /z911/game/* (prod session secret generated once)
	$(GAME_REMOTE) secrets ../.env

diff-game: game-css ## Show pending changes to Z911GameStack
	cd infra && $(CDK) diff Z911GameStack --profile $(AWS_PROFILE)

deploy-game: game-css ## Deploy/redeploy the game: cdk deploy Z911GameStack, push code + restart via SSM, then deploy-site
	cd infra && $(CDK) deploy Z911GameStack --profile $(AWS_PROFILE) --require-approval never
	$(GAME_REMOTE) deploy
	@$(MAKE) --no-print-directory deploy-site

export-game: ## Save every game (clues + live state/scores) from the instance into exports/
	$(GAME_REMOTE) export ../exports

import-ratings: ## Restore solo clue ratings + taste profile from an export onto the instance: make import-ratings FILE=exports/mad-xix-<ts>.json (idempotent)
	@test -n "$(FILE)" || { echo "usage: make import-ratings FILE=exports/mad-xix-<ts>.json"; exit 1; }
	$(GAME_REMOTE) import-ratings $(abspath $(FILE))

destroy-game: game-css ## export-game, detach the game from CloudFront (deploy-site, no origin), then cdk destroy Z911GameStack. SKIP_EXPORT=1 to skip the export
	$(if $(SKIP_EXPORT),,@$(MAKE) --no-print-directory export-game)
	@# Detach first: once the Elastic IP is released, CloudFront must no longer send cookies/tokens to it.
	@# (cdk deploy waits for the distribution to finish deploying.)
	@$(MAKE) --no-print-directory deploy-site GAME_ORIGIN=
	cd infra && $(CDK) destroy Z911GameStack --profile $(AWS_PROFILE) --force

seed-demo-game: ## Overwrite only the "Rehearsal" game on the instance + make it active (make seed-demo on prod; other games untouched; restarts the service)
	$(GAME_REMOTE) run "systemctl stop madxix && cd /opt/z911/current && sudo -u madxix MAD_XIX_DB=/var/lib/madxix/mad_xix.db .venv/bin/python -m mad_xix.demo; systemctl start madxix"

seed-rehearsal-game: ## Load the placeholder "Demo" game on the instance via the MCP tool code and make it active (restarts the service)
	$(GAME_REMOTE) run "systemctl stop madxix && cd /opt/z911/current && sudo -u madxix MAD_XIX_DB=/var/lib/madxix/mad_xix.db .venv/bin/python -m mad_xix.rehearsal; rc=\$$?; systemctl start madxix; exit \$$rc"

activate-game: ## Fallback for MCP set_active_game: make activate-game GAME='MAD XIX' (restarts the service; no GAME = list games)
	$(GAME_REMOTE) run "systemctl stop madxix && cd /opt/z911/current && sudo -u madxix MAD_XIX_DB=/var/lib/madxix/mad_xix.db .venv/bin/python -m mad_xix.activate $$GAME_NAME; rc=\$$?; systemctl start madxix; exit \$$rc"
activate-game: export GAME_NAME = $(if $(GAME),'$(GAME)')

smoke-prod: ## Play the active Demo game end to end against https://z911empire.com, then reset it (scripts/smoke_prod.py)
	uv run python scripts/smoke_prod.py

game-run: ## Run a shell command as root on the game instance via SSM: make game-run CMD='journalctl -u madxix -n 50'
	$(GAME_REMOTE) run "$$GAME_CMD"
game-run: export GAME_CMD = $(value CMD)

game-url: ## Print Z911GameStack outputs (origin DNS, instance id, Elastic IP)
	@aws cloudformation describe-stacks --stack-name Z911GameStack \
		--profile $(AWS_PROFILE) --region $(AWS_REGION) \
		--query "Stacks[0].Outputs[].[OutputKey,OutputValue]" --output text

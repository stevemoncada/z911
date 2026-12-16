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

.PHONY: help install lint format typecheck test check css css-watch synth diff-site deploy-site site-url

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

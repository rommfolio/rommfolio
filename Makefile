APP_ID := io.github.rommfolio.rommfolio
MANIFEST := packaging/flatpak/$(APP_ID).json
CACHE := $(or $(XDG_CACHE_HOME),$(HOME)/.cache)/rommfolio-flatpak
STATE := $(CACHE)/state

.PHONY: help build bundle run check lint test test-host smoke verify

help:
	@printf '%s\n' \
		'make build      Build and install the Flatpak for this user' \
		'make bundle     Create a standalone Flatpak and SHA256SUMS in dist/' \
		'make run        Launch the installed Flatpak' \
		'make check      Check test prerequisites without starting a display' \
		'make lint       Run Ruff' \
		'make test       Run pytest in the GNOME SDK' \
		'make test-host  Run display-free tests on the host' \
		'make smoke      Smoke-test the installed Flatpak' \
		'make verify     Run lint and the SDK test suite' \
		'' 'Pass pytest options to test or test-host, e.g. make test ARGS="-k navigation"'

build:
	mkdir -p "$(CACHE)"
	flatpak-builder --user --install --install-deps-from=flathub \
		--state-dir="$(STATE)" --force-clean "$(CACHE)/build" $(MANIFEST)

bundle:
	mkdir -p "$(CACHE)" dist
	flatpak-builder --user $(BUILDER_FLAGS) --state-dir="$(STATE)" \
		--force-clean "$(CACHE)/bundle-build" $(MANIFEST)
	flatpak build-export $(EXPORT_FLAGS) "$(CACHE)/bundle-repo" "$(CACHE)/bundle-build" master
	@set -e; \
	version=$$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])'); \
	arch=$$(flatpak --default-arch); \
	bundle="Rommfolio-$$version-$$arch.flatpak"; \
	flatpak build-bundle "$(CACHE)/bundle-repo" "dist/$$bundle" $(APP_ID) master \
		--runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo; \
	cd dist; sha256sum "$$bundle" > SHA256SUMS; \
	printf 'Created dist/%s and dist/SHA256SUMS\n' "$$bundle"

run:
	flatpak run $(APP_ID)

check:
	python3 tests/run_wayland.py --check

lint:
	.venv/bin/ruff check .

test:
	python3 tests/run_wayland.py -q $(ARGS)

test-host:
	.venv/bin/pytest -m "not gtk" $(ARGS)

verify: lint test

smoke:
	python3 tests/run_wayland.py --smoke

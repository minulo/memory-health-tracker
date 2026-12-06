# StorageLens. Every target is read-only with respect to your files, except
# `install`, which copies the app into ~/Applications.
PYTHON ?= python3
VENV   := .venv
APP    := dist/StorageLens.app

.PHONY: help setup test run scan health app install zip icon clean

help:            ## list targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-8s %s\n", $$1, $$2}'

setup:           ## create .venv and install StorageLens + dev tools into it
	$(PYTHON) -m venv $(VENV)
	$(VENV)/bin/python -m pip install --upgrade pip
	$(VENV)/bin/python -m pip install -e '.[dev]'
	@echo "Done. Try: $(VENV)/bin/storagelens serve --open"

test:            ## run the test suite
	$(PYTHON) -m unittest discover -s tests -v

run:             ## open the explorer in your browser (scans your home folder)
	$(PYTHON) -m storagelens serve --open

scan:            ## scan ~ with health checks and write storagelens-report.json
	$(PYTHON) -m storagelens scan ~ --health -o storagelens-report.json

health:          ## run only the read-only health checks
	$(PYTHON) -m storagelens health

app:             ## build dist/StorageLens.app
	./scripts/build_app.sh

install: app     ## build the app and copy it to ~/Applications
	mkdir -p "$(HOME)/Applications"
	rm -rf "$(HOME)/Applications/StorageLens.app"
	cp -R $(APP) "$(HOME)/Applications/"
	@echo "Installed: $(HOME)/Applications/StorageLens.app"

zip: app         ## zip the app for sharing (dist/StorageLens.zip)
	cd dist && /usr/bin/ditto -c -k --keepParent StorageLens.app StorageLens.zip

icon:            ## re-render assets/AppIcon.icns from assets/icon-1024.png (needs Pillow)
	$(PYTHON) scripts/make_icon.py

clean:           ## remove build output
	rm -rf build dist *.egg-info
	find . -name __pycache__ -prune -exec rm -rf {} +

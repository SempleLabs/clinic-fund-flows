# Python used to create the virtual environment. Needs 3.11 or newer.
# Override it if needed: make install PYTHON=python3.12
PYTHON ?= $(shell command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v python3)
# Use the project's .venv when it exists, otherwise whatever python is active (as in CI).
PY := $(if $(wildcard .venv/bin/python),.venv/bin/python,python)

.PHONY: install test demo clean

install:
	@$(PYTHON) -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "Python 3.11+ is required, found " + sys.version.split()[0] + ". Try: make install PYTHON=/path/to/python3.12")'
	$(PYTHON) -m venv .venv
	.venv/bin/python -m pip install --quiet --upgrade pip
	.venv/bin/python -m pip install --quiet -e ".[dev]"

test:
	$(PY) -m pytest -q

demo:
	@$(PY) -m clinic_fund_flows demo

clean:
	rm -rf out/

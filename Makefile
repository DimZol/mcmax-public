# Handy commands. The cross-platform logic lives in scripts/check.py.
PY ?= python3

.PHONY: check test compile build smoke clean

check:            ## Compile + tests (the main command after any change)
	$(PY) scripts/check.py

test:             ## Core tests only (all of tests/)
	$(PY) scripts/check.py tests

compile:          ## Syntax check of every module only (bpy ones included)
	$(PY) -c "import compileall,sys; sys.exit(0 if compileall.compile_dir('mcmax',quiet=1,force=True) else 1)"

build:            ## Build the extension zip into dist/ (Blender if found, else a zip)
	$(PY) scripts/build_extension.py

smoke: build      ## Install the built zip into a clean Blender profile and add assets
	$(PY) scripts/blender_smoke.py --zip $$(ls -t dist/mcmax-*.zip | head -1)

clean:
	rm -rf dist tests/_out_*.obj
	find . -name __pycache__ -type d -prune -exec rm -rf {} +

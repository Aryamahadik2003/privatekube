# Light by design: nothing here starts Docker or Kind except the clearly marked targets.
PY      := .venv/bin/python
PYTEST  := .venv/bin/pytest
RUFF    := .venv/bin/ruff
export PYTHONPATH := src

.PHONY: venv test lint eval bench demo-offline certs image kind-up kind-demo clean

venv:            ## create .venv with runtime + dev deps (small)
	python3 -m venv .venv
	.venv/bin/pip install -q pyyaml pytest ruff

test:            ## full unit + scenario + server tests (a few seconds)
	$(PYTEST)

lint:
	$(RUFF) check src tests

eval:            ## RQ1/RQ3: run the 30-scenario corpus, write results/
	$(PY) -m privacyfw eval

bench:           ## RQ2 light micro-benchmark, write results/
	$(PY) -m privacyfw bench

demo-offline:    ## the demo without a cluster: safe manifests pass, unsafe one is rejected
	-$(PY) -m privacyfw check deploy/demo/safe deploy/demo/unsafe  # last manifest is denied on purpose

certs:           ## throw-away CA + serving cert (needs openssl only)
	scripts/gen_certs.sh deploy/certs

image:           ## HEAVY: docker build
	docker build -t privacyfw:dev .

kind-up:         ## HEAVY: Kind cluster + image + webhook install
	scripts/kind_up.sh

kind-demo:       ## needs kind-up: replay the demo on the cluster
	scripts/demo_cluster.sh

clean:
	rm -rf .pytest_cache .ruff_cache deploy/certs
	find . -name __pycache__ -type d -prune -exec rm -rf {} +

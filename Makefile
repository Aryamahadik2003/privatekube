# Light by design: nothing here starts Docker or Kind except the clearly marked targets.
PY      := .venv/bin/python
PYTEST  := .venv/bin/pytest
RUFF    := .venv/bin/ruff
export PYTHONPATH := src

.PHONY: venv test lint eval bench demo-offline certs image kind-up kind-down kind-demo redeploy \
        live-replay live-race live-mock live-failclosed live-rq2 live-all report clean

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

kind-down:       ## delete the Kind cluster
	kind delete cluster --name pfw

kind-demo:       ## needs kind-up: replay the demo on the cluster
	scripts/demo_cluster.sh

redeploy:        ## HEAVY: rebuild the image, load it into Kind, restart the webhook
	scripts/redeploy.sh

# ---- live experiments on the real cluster (need `make kind-up`) --------------------------------
live-replay:     ## RQ1 live: the 30 scenarios against the real apiserver (+ live baseline)
	$(PY) -m privacyfw live replay --with-baseline

live-race:       ## concurrency limitation: documented behaviour vs the --serialize mitigation
	$(PY) -m privacyfw live race --variant default --env PFW_SERIALIZE=0
	$(PY) -m privacyfw live race --variant serialize --env PFW_SERIALIZE=1

live-mock:       ## possible vs actual exposure with mock services
	$(PY) -m privacyfw live mock

live-failclosed: ## webhook down / unable to read the API: requests are rejected, scope stays narrow
	$(PY) -m privacyfw live failclosed

live-rq2:        ## RQ2 live campaign (~1 h): 2x2 ablation + full sweep; leave the machine idle
	scripts/live_rq2.sh

live-all: kind-up live-replay live-race live-mock live-failclosed live-rq2 report

report:          ## figures + tables from results/ and the PDF (needs matplotlib + pdflatex)
	.venv/bin/pip install -q matplotlib
	$(PY) scripts/make_report.py
	cd report && pdflatex -interaction=nonstopmode report.tex >/dev/null && pdflatex -interaction=nonstopmode report.tex >/dev/null

clean:
	rm -rf .pytest_cache .ruff_cache deploy/certs
	find . -name __pycache__ -type d -prune -exec rm -rf {} +

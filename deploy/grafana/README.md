# Grafana dashboard

`docextract.json` — API, pipeline, queue, LLM providers (calls, latency, spend, tokens, errors, fallbacks, circuit
breakers), webhooks and billing, from the Prometheus metrics every DocExtract process serves on
`DOCEXTRACT_METRICS_PORT` (`/metrics`, ARCHITECTURE.md §15.2, D-028).

Import it in Grafana (Dashboards → New → Import → upload the file) and pick your Prometheus data source. Scrape every
process (`api`, `worker`, `scheduler`, or `all`): on Kubernetes the chart's PodMonitor does it (`podMonitor.enabled`);
with Compose, publish the metrics port privately and add a scrape job. `backend/tests/test_observability.py` checks
that every metric the dashboard queries exists.

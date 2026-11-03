# Simulation context — aps-pool-pagination

Generated 2026-11-02; local APS mock based on the existing orders-list contract. No owner workspace was linked or owner mock pulled; this repository owns the caller and contract under test.

## Purpose

Run the real `js/api-client.js`, pool hydration, table renderer and pager handlers against the synthetic order-list HTTP dependency. The mock returns 1773 synthetic orders across 89 pages at page size 20; it never connects to the APS database or ERP.

## Execution

From the project root:

```sh
postman simulation run integration/postman/pool-pagination/pool-pagination.sim.yaml --port auto --output ndjson --no-history
# Take the bound port from the listening event, then run:
node backend/tests/js/pool_pagination.cjs http://127.0.0.1:<port>/aps/api/v1
# Stop the simulation with Ctrl-C.
```

For deterministic offline regression without the HTTP member, run `python -m pytest backend/tests/test_pool_pagination.py -q`.

## Assumptions

- Synthetic rows cover direct jumps, last-page size, page-size changes, search/lock query propagation and deliberately delayed page-5 responses. They do not prove backend database pagination performance or production authentication. (observed 2026-11-02)
- The test uses the real application functions with a minimal DOM harness; it checks actual pager handlers and row/range HTML but does not validate pixel layout. The offline fixture token is explicitly synthetic. (observed 2026-11-02)

## Observations

<!-- begin:observations -->
2026-11-02: the sole aps member served the real fetch/client path, 14 HTTP requests all returned 200. Jumps to 89 and 5 each made one request; previous/next, jump input and page-size selection passed. Late responses did not replace the newest page. No member stayed silent. Simulation stopped after verification.
<!-- end:observations -->

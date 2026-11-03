# Simulation context — aps-pool-routes

Created 2026-11-02 from the local API contract in `设计与交付/产品工艺与计划池关联说明_20261102.md`. No owner workspace is linked; owner mock discovery was skipped. All fixtures are synthetic.

## Purpose

Exercise the real `api-client.js` and process page in Chrome against the APS HTTP dependency. The mock models only scoped route loading, resources and tooling; unmodeled paths return 501.

## Execution

Start `postman simulation run postman/simulations/aps-pool-routes.sim.yaml --port auto --output ndjson --no-history`. Read its listening port. Run `node postman/simulations/verify-pool-routes.cjs http://localhost:<port>/aps/api/v1` with Playwright available on NODE_PATH (the desktop bundled runtime supplies it) and local Chrome installed. The runner closes its browser and temporary harness server. Stop the simulation with SIGINT. Screenshots are written to `/tmp/aps-pool-route-{list,detail}-20261102.png`.

## Assumptions

- 2026-11-02: the harness loads the actual process section and source assets without other modules, so unrelated pool/readiness requests cannot touch the business database. The mock proves client wiring/rendering only; SQL selection is verified separately using SELECT-only fixtures and live read-only comparison.
- 2026-11-02: fixtures include a Latin material name, operation `0082`, and an empty route. The browser run asserts names, code placement, empty-route visibility, product-key lookup, and absence of an order-page crawl.

## Observations

<!-- begin:observations -->
2026-11-02: Chrome exercised the real client and process page without page errors. The sole APS member served scoped routes/resources/tooling (plus CORS OPTIONS); no member stayed silent. List and detail both displayed real codes beneath operation names. Live backend verification separately returned 1,355 pool routes versus 1,584 unscoped routes, and all 1,766 material/order labels matched the plan-pool endpoint.
<!-- end:observations -->

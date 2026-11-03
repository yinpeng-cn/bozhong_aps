# Order plan-time simulation

Local synthetic K3 mock reused from the 2026-11-02 business-status simulation; no owner workspace is linked. It enforces the PRD_MO query fields and both allowed source bill types, serves login/session and query endpoints, and returns 501 for unmodeled calls.

Run `postman simulation run integration/postman/order-plan-times/order-plan-times.sim.yaml --port auto --output ndjson --no-history`, then use the listening event port as K3_BASE_URL=http://127.0.0.1:<port>/k3/ with dummy credentials and call the real adapter build_payload().

Synthetic rows share an order date but have different plan finish times (2026-11-25 16:05:13 and 2027-01-10 17:30:00). Assertions must prove line-level dates, Shanghai timezone, distinct import timestamp, customer C defaults, and terminal-status/type filtering. This does not prove real tenant data or APS database writes.

2026-11-02: First run exposed an undefined local mock variable (HTTP 500); fixed the mock and restarted. Real adapter then passed all assertions; the sole k3 member served 12 requests with HTTP 200. Both source types, different finish times, Shanghai timezone and customer C verified. No member silent; no real ERP or database writes in this simulation.

2026-11-02 quantity update: query contract now also requires FQty >= 500; synthetic 499/499.9 lines are filtered while 500/501 remain. Real adapter served 6 orders (1000×4,500,501), retaining both bill types and distinct plan finish times. The final simulation summary reports 14 requests served and 0 failures; the sole k3 member was active. Backend import separately passed isolated HTTP/database regression; live ERP remains untested by this simulation.

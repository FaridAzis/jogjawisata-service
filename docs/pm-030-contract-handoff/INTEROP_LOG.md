# Candidate log interoperability

Table interop_log: log_id, correlation_id, trace_id, event_id, transaction_id, request_id, source, target, direction (outbound/inbound), operation, contract_version, http_status, business_status, latency_ms, retry_count, error_code, before_json, after_json, receiver_action, created_at.

correlationId = origin master order number; proposed deterministic prefix for externalRef (1–64) and Idempotency-Key (16–100), preserve old in-flight keys; resolve per-line suffix versus 0.2 externalRef meaning before adoption. Forward validated W3C traceparent. Staff-only GET /api/v1/interop/log?correlationId= and CSV export. Log allowlisted operational values only; no token, password, actual payment data, name, email, phone, raw request/response or credentials. receiver_action describes actual utilization, not invented events. CSV must neutralize spreadsheet formula injection. Scope access to authorized staff/readers.

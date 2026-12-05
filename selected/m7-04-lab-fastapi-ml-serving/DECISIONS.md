# API Design Decisions

## 1. Versioning

We chose path-based versioning (`/v1/`) over header-based versioning because the version is immediately visible in server logs, reverse-proxy routing rules, and browser address bars without any request inspection. Header-based versioning (e.g. `Accept: application/vnd.api+json;version=1`) is invisible to infrastructure layers — load balancers, API gateways, and CDN caches — that must route or cache by version without parsing headers.

## 2. Batch ordering and partial failures

When `POST /v1/predict-batch` receives 32 images and one is corrupt, the API returns HTTP `200` with a per-item result object keyed by the caller-supplied `id`: successful items carry a `predictions` array and `"error": null`, while the failing item carries a non-null `error` object (with `code`, `message`, `request_id`) and a `null` predictions field. The overall `failed_count` field lets callers detect partial failure at a glance without iterating every result; keying by stable caller-supplied IDs means the response is order-independent and safe to process concurrently.

## 3. Async lifecycle

A job passes through four states in order: `queued` (accepted, waiting in the processing queue) → `running` (model is actively scoring the image) → `done` (result available) or `failed` (terminal error, no result). Results are retained for **24 hours** after reaching a terminal state (`done` or `failed`); polling `GET /v1/predictions/{job_id}` after that window returns `404`, so clients must consume or cache results within 24 hours of the job completing.

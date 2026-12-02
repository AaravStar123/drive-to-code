# HTTP Boundary Pre-Push Review

**Verdict: FAIL** — two reproducible error-path defects; normal origin and method guards passed.

## Evidence

Executed 53 isolated aiohttp `TestClient(TestServer(make_app(Controller(Settings(temp_path)))))` request probes using `.venv/bin/python`, loopback port 0, temporary settings, and disabled autosave. No source edits, full suite, hardware, or port 8765 access.

- All seven read endpoints returned 200. Localhost/IPv4/IPv6 Host values and matching Origin passed; foreign/suffix Hosts, foreign/null Origins, and scheme/port mismatches returned 403.
- GET against 17 mutators returned 405 with `Allow: POST`; PUT/DELETE/PATCH/OPTIONS/HEAD against settings returned 405 with `Allow: GET,POST`.
- Broken JSON, non-object JSON, invalid UTF-8, and deeply nested arrays returned 400 JSON containing `error`. Empty/whitespace route-new POSTs succeeded. Unknown POST returned 404 JSON.
- Settings stayed unchanged; controller remained disconnected; quit event stayed unset.

## Issues

1. **Malformed Host becomes an unhandled 500** (`app/ui.py:41`). Reproduction: `GET /api/settings`, header `Host: [`. `urlsplit()` raises before boundary rejection, producing plain-text 500. A subsequent valid request succeeds. Catch invalid authority parsing and return a client error.
2. **API HTTP errors bypass the JSON envelope** (`app/ui.py:43–46,224–225,389–393`). Foreign-Origin POST returns text/plain 403; GET `/api/quit` returns text/plain 405; POST `/api/settings` with 5,242,881 bytes returns text/plain 413. Ordinary validation errors use `{ "error": ... }`; these paths do not. Normalize API HTTP exceptions while retaining status and `Allow` headers.

# Agent usability improvements

Requested 2026-11-04 following Gemini's actual tool use and the log review.

1. Introduce a common agent facade for direct Streamable HTTP and the existing
   ChatGPT tunnel. Preserve the tunnel profile, credentials, backend and cache.
2. Bound text output by default (10,000 characters, maximum 20,000 per chunk).
   Persist complete snapshots without automatic expiry; provide read_document,
   heading outlines and section selection without another network fetch.
3. Persist PDF/PNG artifacts and return size, MIME, digest, PDF pages and a
   token-protected download URL. Base64 requires explicit include_base64.
4. Hide disabled tools, reject their direct calls, prune deprecated schema fields,
   normalize upstream HTTP errors to isError=true, and log only operation name,
   status, elapsed time and response size (no arguments, bodies or credentials).
5. Publish descriptive md parameters with backward-compatible f/q/c aliases.
   Add BM25 score ratio, result count and paragraph context controls.
6. Add extract_by_selector and extract_json with simple CSS / selector-annotated
   JSON Schema inputs, validation and bounded outputs. Fetch through the existing
   Crawl4AI backend, preserving its network and authentication controls.
7. Qualify reconstruction of large Unicode documents, restart persistence,
   artifact authorization and bytes, extraction correctness, hidden tools,
   semantic error handling, and parity through HTTP/stdio. Follow fixture tests
   with bounded real Markdown, PDF, extraction and error-path checks.
8. Validate/reload only the owning services when idle, update runtime identity,
   docs and the installed/bundled skill, then commit and push the tested source.

The existing upstream numeric base stays 0.9.5, with +local.<commit> provenance.
Downloads use bearer capability URLs; Caddy must omit their query tokens from
access logs and redact them in original-request error records. This requires
the tracked global logging import as well as the site's artifact route.
No automatic cache/artifact expiry or eviction is introduced. JavaScript
execution remains disabled according to the backend configuration.

Pre-deployment qualification: fixture suite plus real backend checks passed for
chunk reconstruction, HTTP/stdio snapshot sharing, PDF bytes/auth and CSS/JSON
extraction. The Matsuyama page contained 425,032 Unicode characters; the initial
response returned 10,000, its outline exposed 127 headings, and BM25 selected
three paragraph matches with neighboring context. These are observations, not
fixed expectations for the future contents of a live page.

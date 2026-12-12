# Deploy the native Crawl4AI MCP service

Use this recipe to switch the existing `crawl4ai-mcp-http.service` user unit
to a wheel from `TakashiSasaki/crawl4ai`, branch `codex/local-enhancements`.
The fork pins upstream [v0.9.6](https://github.com/unclecode/crawl4ai/tree/v0.9.6)
at `7fc14a5a715636cebb0cb1620be55b292f3db910`. The installed `crawl4ai-mcp`
runs the SDK in process and binds to loopback. It needs neither the old
container nor its credentials. The [integration guide](../../integrations/mcp/README.md)
describes the tools, subtree history and SSE compatibility launcher.

Record the running build and backend before and after the switch. A staged
wheel or earlier acceptance report cannot establish what is running now.

## Preserve the running service

Record the effective user unit, drop-ins, working directory, executable,
release path, browser path and backend privately. Retain the previous release,
its configuration and any static files still served by Caddy. Check that
runtime paths resolve on `/` independently of the development mount `/data`.
Keep the existing Caddy routes, access controls and token redaction. Preserve
the tunnel profile and its single systemd owner `tunnel-client@crawl4ai.service`.
Its stdio relay forwards to the same HTTP service even if the installed file
is called `sse_stdio_bridge.py`.

[service.json](service.json) uses `~/.local/share/crawl4ai-runtime` as its
working directory. Prepare the following paths on the root filesystem with
private permissions and access for the service user.

| State | Location and contents |
| --- | --- |
| SDK cache | `~/.local/share/crawl4ai-runtime/sdk/.crawl4ai/` including `crawl4ai.db`, version metadata and all content directories referenced by the database. `CRAWL4_AI_BASE_DIRECTORY` points to the parent `sdk/`. |
| Agent content | `~/.local/share/crawl4ai-mcp/` set by `CRAWL4AI_CONTENT_DIR`. Preserve `content.sqlite3` for documents and artifact metadata, `artifacts/` for the bytes and **the original `.download-key`** together. |
| Browser binaries | `~/.local/share/crawl4ai-runtime/browsers/pw-1.66.0-pr-1.64.4` set by `PLAYWRIGHT_BROWSERS_PATH`. Provision the matching Chromium builds and host libraries separately. |

1. Drain requests and quiesce writers for a consistent backup. Snapshot both
   complete stores, including hidden files and SQLite sidecars, or use SQLite
   backup with coordinated copies of the matching files. Check integrity and
   sample referenced files on private copies. Never discard WAL files or open
   a live database as a different UID, even in read-only mode.
2. On this host `sdk/.crawl4ai` points to the original
   `~/.crawl4ai_cache/` on the root filesystem. Both versions use this
   directory and the same agent store, with one running writer. After draining
   the previous release, save the numeric POSIX ACLs. Grant the native service
   UID and the former container UID read/write access to the active SDK
   files, directory traversal and inherited access to new files. Keep the
   owner and the original bind mount, image and authentication material.
   Test both UIDs on a copy first, including reading each other's new
   records. The content store and download key stay private to the HTTP
   service user.
3. Retain a known document ID, a sample digest, an already-issued signed URL
   and its expected file digest in protected storage for continuity tests.
   The private key is 32 bytes, normally mode `0600`. The store creates a new
   key if missing. A replacement breaks every old signature. The per-object
   HMAC-SHA256 URL grants access without a separate MCP login and has no
   automatic expiry. Keep the same public base URL and routing. Never put
   signed URLs, keys, resolved environment, logs or state in Git or reports.
   Use a fresh disposable copy for testing and keep the backup untouched.

## Stage one immutable release

Run as the service user from a reviewed checkout at the fork root. Use the
full approved commit on the enhancement branch. The example selects its
local tip. Ensure the intended changes are committed before staging.

```sh
umask 077
revision=$(git rev-parse --verify 'codex/local-enhancements^{commit}')
helper=integrations/mcp/deploy/rootfs/service.py
/usr/bin/python3 "$helper" stage "$PWD" deploy/native-mcp --revision "$revision"
```

[service.py](../../integrations/mcp/deploy/rootfs/service.py) archives that
commit into a fresh directory under
`~/.local/share/service-rootfs/releases/crawl4ai-native-mcp/`. It records
`source-revision.txt` and writes `ready.json` after [build.sh](build.sh)
succeeds. The build creates `app/.venv` in place, installs the
[locked dependencies](requirements.lock), builds and installs one wheel,
runs `pip check` and checks the version suffix and console entry point.
The build passes the archived revision as `CRAWL4AI_BUILD_REVISION`.

Set `release` to the absolute directory printed by `stage`, including its
unique suffix. Verify the recorded revision and wheel checksum before use.

```sh
test "$(cat "$release/source-revision.txt")" = "$revision" &&
  (cd "$release/wheels" && sha256sum --check SHA256SUMS)
```

Treat the staged application, environment and wheel as immutable. Leave
them at their original paths. Stage a fresh directory for every change or
activation retry. The helper writes rollback metadata alongside the build
and expects `rollback/` to be absent on entry.

## Test a candidate without changing the running service

Prepare a disposable, writable copy on `/` at `$state`, outside the release.
Copy the SDK tree to `$state/sdk-base/.crawl4ai/` and the complete agent store
to `$state/content/`. Include a successful cached page with real HTML, cleaned
HTML and Markdown bodies, a saved document longer than 160 characters and at
least one artifact with its bytes and key. Confirm that no files link back
to either live store. Keep the candidate log and test output private.

[check_rootfs.py](check_rootfs.py) needs Linux mount and network namespaces,
a separate `/data` mount, noninteractive sudo for namespace setup and the
prepared browser directory. Set `fixture_ip` to a globally routable IPv4
address assigned to the operator's site. The script assigns it to loopback
only in the isolated network. Run with Python assertions enabled.

```sh
/usr/bin/python3 -B "$release/app/deploy/native-mcp/check_rootfs.py" \
  --release "$release" --state "$state" --fixture-ip "$fixture_ip"
```

For the migration rehearsal, append `--rollback-app "$rollback_app"`.
Point it at the previous root filesystem HTTP
adapter directory containing `server.py` and `.venv/bin/python`. It tests
whether the old adapter can read both old and new documents and signed
artifacts from the copies. The SSE backend remains offline in this test.

The check starts the installed command as the invoking user with the old
backend unreachable. It requires fresh fixture hits with `/data` mounted,
after detaching it **inside the private namespace only**, and after a cold
restart there. It checks version, initialization, nine tools, saved text,
artifact hashes, PDF and screenshot capture, bundled `ask` and the HTTP/stdio
contract. It signs a local URL with the copied key. Separately verify the
original signed URL and SDK cache continuity during live acceptance.
Never detach the host mount to simulate this test.

The isolated check also replays copied SDK data against its hashed body files and checks
Playwright cache miss, hit, forced refresh and Patchright rendering. To
diagnose just the copied record, use an absolute `state` path and run
the staged interpreter from outside the checkout.

```sh
CRAWL4_AI_BASE_DIRECTORY="$state/sdk-base" \
  "$release/app/.venv/bin/python" -I -B "$release/app/deploy/native-mcp/check_compat.py" \
  --state "$state" --cache-only
```

## Activate and accept

After the isolated check passes, drain direct calls and wait for the tunnel
dispatcher to report `active=0`. Refresh the consistent backup and reconcile
any cache writes since the initial copy. Confirm the previous backend can
start if needed for rollback.

```sh
/usr/bin/python3 "$release/app/integrations/mcp/deploy/rootfs/service.py" activate "$release"
```

The helper checks that both database paths, the key and browser directory
exist. Verify their contents and the artifact files separately. The helper
saves the prior drop-in state under `$release/rollback/`, writes
`~/.config/systemd/user/crawl4ai-mcp-http.service.d/90-rootfs-release.conf`,
reloads the user manager and restarts the HTTP unit. It polls for HTTP 200
on loopback `/healthz`.
This recipe has no Caddy or tunnel switch. It leaves the old container
lifecycle to the operator. Perform the following checks before accepting.

1. Inspect the effective executable and working directory. Match the wheel,
   startup log, health `version` and MCP initialize `serverInfo.version` to
   `0.9.6+local.<first 12 commit hex digits>`. Require `upstream_transport`
   to be `native` and `upstream_status` to be `ok`. Both upstream version fields
   report the local build in native mode. This health check never crawls.
2. Set `mcp_url` to the existing Caddy MCP URL and `page_url` to an approved
   test page with a title and enough body text. Confirm the installed stdio
   relay path (override `--stdio-script` if necessary). Run the verifier
   privately with assertions enabled. It performs real retrievals and writes
   snapshots and artifacts.

   ```sh
   "$release/app/.venv/bin/python" -B "$release/app/integrations/mcp/verify.py" \
     --url "$mcp_url" --crawl-url "$page_url" --check-stdio \
     --artifacts --extraction --followup --research
   ```

   Check the reported version and nine-tool catalog, pagination, stdio parity,
   disabled tool rejection, extraction, CSS waits, cleanup, error handling,
   PDF digest and unsigned 404. Check signed screenshot bytes and rejection
   of an invalid token separately. Keep token values out of diagnostics.
3. Read the pre-switch document and compare its sample. Download using the
   **original** signed URL and compare SHA-256. Confirm an existing SDK cache
   entry still resolves to its content. Call `crawl` on a fresh controlled
   URL with `"crawler_config": {"cache_mode": "enabled"}`. Verify the new
   database row and content on disk as the worker user. Repeat old and new
   reads after a drained restart when testing persistence.
4. Confirm one healthy, ready tunnel poller. A local stdio test starts a
   relay directly. Verify an actual connected-client call and correlate
   dispatch and delivery before claiming ChatGPT acceptance. Record UTC time,
   release SHA, wheel digest, backend and outcomes per path. Mark any untested
   path explicitly. Earlier bridge results cannot certify this release.

## Restore a previous release or SSE

If activation raises during the switch, the helper attempts to put the
previous files back and restart the unit. Check the resulting service.
Later acceptance failures require manual recovery. The helper supports
`stage` and `activate` only.

1. Drain both paths again. Save the failed release and current data privately.
   Confirm the previous executable, browser dependencies and stores are intact.
   For SSE, first restore readiness of the prior pinned container, its own
   cache mount and its private authorization file. Check authenticated SSE
   initialization, discovery and a useful call locally.
2. Inspect `$release/rollback/paths.json` for the failed activation. Confirm the
   destination is the expected user drop-in and still belongs to this switch.
   Restore the corresponding numbered backup atomically with private
   permissions. If the path was previously absent, remove only that newly
   introduced override to reveal the existing unit. Keep the previous release
   in place. For a backend-only fallback using the installed wheel, set
   the supervised command to the release's `crawl4ai-mcp --backend sse`.
   Preserve `CRAWL4AI_UPSTREAM_SSE_URL` and the private `CRAWL4AI_AUTH_FILE`.
   Use the same supervised unit and content directory. Never run a second
   listener or substitute the archived raw SSE relay.
3. A code rollback normally keeps both stores. If data recovery is necessary,
   stop writers first, retain the newer state, reconcile post-backup writes
   and restore complete consistent trees with the correct owner for each.
   Verify SQLite integrity, referenced bytes and the original key before
   starting. Never restore a database over unrelated sidecars.
4. Run `systemctl --user daemon-reload` and
   `systemctl --user restart crawl4ai-mcp-http.service`. Repeat acceptance
   against the restored build. In packaged SSE mode expect `upstream_transport`
   of `sse` and compare the observed container version with `0.9.6`. Investigate
   `unverified` or `version_mismatch` even if HTTP returns 200. Recheck both
   ingress paths, saved IDs and the original signed URL. Keep Caddy and the
   existing poller in place.

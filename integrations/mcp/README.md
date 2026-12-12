# Crawl4AI MCP for agents

The `codex/local-enhancements` branch packages the agent interface in
[`crawl4ai.agent_mcp`](../../crawl4ai/agent_mcp/). The default backend calls
`AsyncWebCrawler` in the same process. No Docker API, SSE session or backend
authorization file is needed for a native crawl.

| Client | Path to the same Streamable HTTP service |
| --- | --- |
| Direct MCP client | Existing Caddy site → loopback HTTP |
| ChatGPT | Existing Secure MCP Tunnel → [stdio relay](stdio_http_bridge.py) → loopback HTTP |

Both paths use stateless JSON responses, the same tool definitions, saved
documents and signed downloads. Keep the current access policy and the single
tunnel owner. See the [operator guide](../../deploy/native-mcp/README.md) for
the root filesystem deployment, acceptance checks and recovery.

## Package and history

From a checkout of this branch, use a separate development environment with
`python -m pip install '.[mcp]'`. Check `crawl4ai-mcp --version`. Running the
server also requires compatible Chromium binaries and writable private state.
Set `CRAWL4_AI_BASE_DIRECTORY`, `CRAWL4AI_CONTENT_DIR`, `PLAYWRIGHT_BROWSERS_PATH`,
`CRAWL4AI_HTTP_PORT` and `CRAWL4AI_PUBLIC_BASE_URL` for the test environment
before starting it. Keep test data and ports separate from the host service.

| Entry point | Backend |
| --- | --- |
| `crawl4ai-mcp` or `crawl4ai-mcp --backend native` | Packaged SDK, local tool catalog and bundled search corpus |
| `crawl4ai-mcp --backend sse` | Explicit rollback to the authenticated loopback SSE backend |
| [`integrations/mcp/server.py`](server.py) | Compatibility launcher defaulting to SSE, importing the shared facade from this source tree |

The upstream pin is [v0.9.6](https://github.com/unclecode/crawl4ai/tree/v0.9.6)
(`7fc14a5a715636cebb0cb1620be55b292f3db910`). Merge `8177c72221d5` imported
the complete bridge history as a Git subtree under `integrations/mcp`. Its
second parent `ea5515a3e571` retains the original paths. Use
`git log ea5515a3e571 -- server.py` for pre-import changes. The bridge commit
identities were rewritten to correct author and committer attribution. Maintain the shared
implementation in the package. The [old raw SSE relay](legacy/README.md),
[container setup](deploy/backend/README.md) and [paired deployment](deploy/rootfs/README.md)
are historical references. The native recipe uses [service.py](deploy/rootfs/service.py).

## Tool contract

The default catalog contains `md`, `html`, `ask`, `crawl`, `pdf`, `screenshot`,
`read_document`, `extract_by_selector` and `extract_json`. The facade hides
`execute_js` and rejects direct calls. Native mode also rejects hooks and
caller-supplied JavaScript. Run it in a dedicated process because its outbound
policy owns process-wide SDK hooks. Keep destination checks, the pinning proxy,
TLS verification and PDF download checks enabled.

All nine tools advertise `readOnlyHint: true` and `destructiveHint: false`.
They can write internal cache entries, snapshots and artifacts. Only `ask`
and `read_document` have `openWorldHint: false`. The former searches bundled
code and documentation with BM25. Neither requires a model key.

## ツールと返却量

本文は既定10,000文字、1チャンク最大20,000文字です。単位はUnicode文字数で、
トークン数・UTF-8バイト数ではありません。全文はSQLiteに保存し、自動失効・
自動削除はしません。長いJSON結果も全文を保存し、本文断片と文書IDを返します。
断片はJSON全体ではないため、全チャンクを連結してからJSONとして解釈してください。

```json
{"name":"md","arguments":{"url":"https://example.com/","filter_type":"raw","chunk_size":2000}}
```

応答の `document_id`、`total_chars`、`content`、`next_offset`、`has_more` を使います。
続きはネットワーク取得を行わず、保存した同じ文書から読み出します。
保存文書には自動TTL・自動削除がなく、応答の `expires_at` は `null` です。
保存データがある限り再起動後も同じIDを使えます。存在しないIDには
`document_not_found` と元の取得ツール・引数での再取得案内を返します。
IDだけから元URLを復元することはできません。`read_document` が自動再取得することもありません。

```json
{"name":"read_document","arguments":{"document_id":"<id>","offset":2000,"chunk_size":2000}}
{"name":"md","arguments":{"url":"https://example.com/","mode":"outline"}}
{"name":"read_document","arguments":{"document_id":"<id>","section_id":"s2"}}
```

目次はH1〜H3を返し、コードフェンス内の見出しは除外します。`heading_offset` と
`heading_limit` で目次自体も分割できます。`section_id` を指定した場合の `offset` は
そのセクション内の文字位置です。

`md` の公開引数は `filter_type`、`query`、`cache_mode`、および旧互換の `cache_revision` です。
旧 `f`、`q`、`c` も内部で受け付けますが、両表記で異なる値を指定した場合はエラーです。
廃止された `output_path`、`hooks.code` はスキーマから除去します。

`md`、`html`、`extract_by_selector`、`extract_json` はページキャッシュ制御引数 `cache_mode`
（`bypass` / `enabled` / `read_only` / `write_only`）を受け付けます。既定は `bypass` で、
毎回ライブ取得しページキャッシュの読み書きを行いません（`pdf` と `screenshot` も常にライブ取得です）。
`enabled` はキャッシュがあればネットワーク取得せず返し、なければ取得して保存します。
`read_only` はキャッシュがあれば返し、なければ取得のみ行います。`write_only` は常にライブ取得し
キャッシュを更新します。応答には `cache_mode`、`cache_status`（`hit` または `fetched`）、
ヒット時の `cached_at` が含まれます。ページキャッシュは HTTP ステータスを保持しないため、
ヒット時は `status_code: null`（`http_status_verified: false`）となります。
`crawl` は `crawler_config.cache_mode` で同様に制御でき、既定は `bypass` です。
旧 `cache_revision` は `cache_mode` と併用できません（`"1"` のみ `enabled` 相当、その他は
`write_only` 相当で、いずれもバックエンドの `md` 経路を使うためステータス検証を行いません）。

## BM25と構造化抽出

BM25ではraw Markdownを取得し、共通サービスで段落単位のBM25を計算します。
`score_ratio`（既定0.3）、`max_results`（既定10）、`context_paragraphs`（既定1）で
一致段落と周辺文脈の量を調整できます。日本語には文字bigramも用います。
ページネーションはフィルター後の保存文書に適用します。

```json
{"name":"md","arguments":{"url":"https://example.com/","filter_type":"bm25","query":"documentation","max_results":5,"context_paragraphs":1}}
{"name":"extract_by_selector","arguments":{"url":"https://example.com/","css_selector":"title"}}
```

CSS抽出には `attribute`、`include_html`、`offset`、`limit` もあります。
`attributes: ["text", "href"]` を指定すると、同じ要素のテキストとURLを一度の取得で返します。

```json
{"name":"extract_by_selector","arguments":{"url":"https://example.com/","css_selector":"a","attributes":["text","href"]}}
```

この場合の `items` は `[{"text":"記事タイトル","href":"https://example.com/article"}]`
のようなオブジェクト配列です。`text` は可読テキストの予約名、その他はHTML属性名で、
指定は1〜10個、重複なしです。欠けた属性は `null` になります。`href` と `src` は
リダイレクト後のURLとHTMLのbase要素を考慮して絶対URL化します。
`attribute` または `include_html: true` との併用はエラーになります。
従来の文字列配列や、`attribute: "href"` が返す元の属性値は維持します。

`extract_json` は標準JSON SchemaにCSS指定用の `x-selector` と属性取得用の
`x-attribute` を付けます。JSON Schemaだけから意味に合うCSSを推測する方式ではありません。

```json
{"name":"extract_json","arguments":{"url":"https://example.com/","base_selector":"html","json_schema":{"type":"object","properties":{"page_title":{"type":"string","x-selector":"title"}},"required":["page_title"]}}}
```

配列では配列スキーマの `x-selector` が繰り返し要素を選び、`items` が各要素を定義します。
表では、見出しだけの行を除外し、存在しないリンクを任意項目にする例を使えます。

```json
{"type":"array","x-selector":"table tr:has(td)","items":{"type":"object","properties":{"title":{"type":"string","x-selector":"td:first-of-type"},"url":{"type":"string","x-selector":"a","x-attribute":"href"}},"required":["title"]}}
```

これは `json_schema` に渡す例です。リストなら配列側の `x-selector` を `.product` や
`ul.results > li` にし、`items` 内を各要素からの相対セレクタで定義します。
欠けた任意項目は省略します。結合セルの自動展開は行いません。
取得データをJSON Schemaで検証します。外部参照・動的参照は受け付けません。
HTML取得には同じバックエンドの `crawl` を使います。
これらの抽出と `ask`（同梱ドキュメント検索）にモデルAPIキーは不要です。

## 調査向けのURL整理とブロック抽出

`md` に `strip_tracking_urls: true` を指定すると、既知の追跡パラメータを整理し、
広告リダイレクトは有効な埋め込み先があれば展開、なければリンク文字列を残してURLを除きます。
商品ID・仕様・意味のあるパラメータ・既知の署名付きURLを保持します。対象は認識済みの
追跡形式で、長いという理由だけでURLを削除することはありません。
既定は `false`。整理時はMarkdownを再整形する場合があります。

```json
{"name":"md","arguments":{"url":"https://example.com/","filter_type":"fit","strip_tracking_urls":true}}
{"name":"extract_by_selector","arguments":{"url":"https://example.com/","css_selector":"article","output_format":"markdown","strip_tracking_urls":true}}
```

`md` は整理前の全文も保存し、`original_document_id` と文字数・変更URL数などの
`cleanup` 統計を返します。整理はBM25選択とチャンク分割の前に行います。
`read_document` で元の文書と整理後の文書の両方を読め、既存の文書IDも維持します。

`extract_by_selector` の `output_format: "markdown"` は各マッチをMarkdown文字列として
`items` に返し、見出し・リンク・表を保持します。相対リンクはページURL/baseから解決します。
`attribute`、`attributes`、`include_html: true` との併用はエラーです。
このツールの `strip_tracking_urls` はMarkdown形式で利用できます。既定のテキスト形式や
属性取得は維持します。大きな結果は従来どおり文書に保存し、チャンクで返します。

`integrations/mcp/verify.py --check-stdio --research` で実際のバックエンドを使い、URL整理・元文書の
読み出し・Markdownブロックのリンクと表を検証できます。

## 動的ページの待機

`md`、`extract_by_selector`、`extract_json` は共通の待機引数を受け付けます。

| 引数 | 意味・範囲 |
| --- | --- |
| `wait_for_selector` | 表示されるまで待つCSSセレクタ。JavaScriptは指定不可 |
| `wait_timeout_ms` | CSS待機の上限。既定10,000、1〜30,000ミリ秒。セレクタ指定が必要 |
| `delay_seconds` | 内容を取り出す前の追加待機。既定0、0〜10秒 |

```json
{"name":"extract_by_selector","arguments":{"url":"https://example.com/","css_selector":"a","attributes":["text","href"],"wait_for_selector":"body","delay_seconds":1}}
{"name":"md","arguments":{"url":"https://example.com/","filter_type":"fit","wait_for_selector":"body","wait_timeout_ms":10000}}
```

セレクタまたは正の追加待機を指定すると、常にライブページを取得します。
`cache_mode` 未指定時は `write_only` としてキャッシュを更新し、`cache_mode: "bypass"` を
指定した場合はキャッシュ書き込みも行いません。`cache_mode` の `enabled` / `read_only` は
待機引数と併用できません。応答には `wait` と `cache_read: false`、および `cache_mode` /
`cache_status` が入ります。
`raw:` HTMLの追加待機にはセレクタが必要です。CSS待機の時間切れは `wait_timeout`、
正常な抽出結果0件は成功として区別します。

`md` の `raw`、`fit`、`bm25` は、待機時または `cache_revision` が既定の
`"0"` の場合、`crawl` の結果から取得先のHTTPステータスを確認します（ただしキャッシュヒット時は
`status_code: null`、`http_status_verified: false`）。
待機なしで別の `cache_revision` を指定した場合はバックエンドの `md` を使います。
ネイティブ版では `llm` を利用できません。`html` はスキーマ抽出向けに前処理したHTMLを返します。
`md` と `html` でステータスが得られない場合、再取得せず
`status_code: null` と `http_status_verified: false` を返します。

確認できたHTTP 4xx/5xx（404 `target_not_found`、410 `target_gone`、401 `target_unauthorized`、
403 `target_access_denied`、429 `target_rate_limited` 等）、`blocked`、`timeout` はエラーとして伝達し、
404 ページを文書保存・取得成功として返しません。複数 URL の `crawl` で成功・失敗が混在する場合は、
成功した要素を保持したまま失敗要素へ `success: false` と `error` を付与し、`partial_failure: true` を返します（全件失敗または単一 URL 失敗は `isError: true`）。

## 引数エラーからの修正

不正な引数は `invalid_arguments` として、`parameter_path`、違反した `constraint`、
未知のキーなら `unknown_parameters` と `allowed_parameters`、不足なら
`missing_parameters` を返します。型や上限・下限違反にも対象項目と制約を添えます。
入力値そのものは転載せず、診断のキー一覧は件数・長さを制限します。
例えば `md` に `limit` を渡すと、そのキー名を通知するので、返却文字数を指定したい場合は
`chunk_size` に修正できます（単位は文字数）。

## PDF・画像

既定では `artifact_id`、`download_url`、`mime_type`、`filename`、`size_bytes`、
`sha256`、`stored_at` を返します。PDFには `page_count`、PNGには寸法も付けます。
`include_base64: true` を明示した場合だけ `base64` を追加します。

URLはオブジェクトごとのHMACトークンで保護します。ブラウザで利用できるように
ダウンロード経路はMCPのIP制限と独立していますが、トークンなし・誤ったトークンは404です。
URLは秘密として扱ってください。自動失効はなく、再起動後も同じURLを利用できます。
ファイルは添付扱い、`nosniff`、`no-store`、制限したCSPを付けて返します。

## Maintenance

Run these checks from the fork root in a disposable development environment
with the fork's MCP dependencies installed and an isolated SDK cache.

```sh
python -m pip check
(cd integrations/mcp && python -m unittest discover -s tests -v)
```

A wheel freezes `0.9.6+local.<12-hex-commit>` at build time. A dirty checkout
adds `.dirty`. Compare the installed version, startup log, health response
and MCP initialization for the release under test. The default backend limits
concurrency to four, queue time to 30 seconds and backend calls to 120 seconds.
Check `isError`, individual crawl rows and `partial_failure` before counting a
success. Use the [service skill](skills/crawl4ai-service/SKILL.md) for diagnosis.

Keep the SDK cache and the separate facade store outside the release. Preserve
`content.sqlite3`, `artifacts/` and the original private `.download-key` together.
Losing the key invalidates previously issued URLs. Keep signed URLs, logs,
credentials, profiles and verification data out of Git.

## Service icon

The [packaged artwork](../../crawl4ai/agent_mcp/web/) includes `favicon.svg`,
PNG and maskable exports, `favicon.ico` and `server-icons.json`. Keep icon
version queries in sync with artwork changes. The existing Caddy site can
serve static assets independently of the wheel. Keep its static root separate
from private state and packaged data.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)

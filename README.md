# Crawl4AI MCP for agents

GitHub: [TakashiSasaki/crawl4ai-mcp](https://github.com/TakashiSasaki/crawl4ai-mcp)
（非公開）。Crawl4AI v0.9.6を既存バックエンドとして使用し、AIエージェント向けの
返却量制御・文書保存・成果物URL・抽出ツールを提供します。

| 利用元 | 経路 |
| --- | --- |
| Geminiなど | `https://crawl4ai.moukaeritai.work/mcp` → 共通MCPサービス |
| ChatGPT | 既存Secure MCP Tunnel → 既存パスのstdioブリッジ → 同じMCPサービス |
| 共通サービス | 認証付きMCP/SSE → 既存Crawl4AIコンテナ |

MCPはStreamable HTTP、JSON応答、ステートレス。サービスは
`127.0.0.1:8784`、上流は `127.0.0.1:11235/mcp/sse`。
トンネルID・プロファイル・バックエンドのコンテナ・キャッシュは維持します。
クライアントでツール一覧を更新すると新しい定義を利用できます。

## ソース管理

作成したMCP本体、stdioブリッジ、Caddy・systemd設定、テスト、運用スキルを
このリポジトリで管理します。バックエンド導入時のCompose設定・native検証コード・
検証入力は [deploy/backend](deploy/backend/README.md)、旧SSEブリッジは
[legacy](legacy/README.md) に保存しています。稼働用のコピーと秘密ファイルは
`/home/ubuntu/crawl4ai-service/` にあります。

実際の認証情報、トンネルプロファイル、キャッシュDB、成果物、署名鍵、ログ、
検証結果はGit管理の対象外です。現在のGitHubリポジトリは非公開です。

## ツールと返却量

`md`、`html`、`ask`、`crawl`、`pdf`、`screenshot` と、
`read_document`、`extract_by_selector`、`extract_json` を公開します。
`execute_js` は現在のバックエンド設定で無効なため一覧から除外し、直接呼び出しも
`isError: true` で拒否します。設定を変更する場合はバックエンドの実際の機能状態と
`CRAWL4AI_DISABLED_TOOLS` を一致させてください。上流のツール説明だけから有効とは
判断しません。

公開中の9ツールは `tools/list` の `annotations` に `readOnlyHint: true`、
`destructiveHint: false` を明示します。説明文にも、取得先や利用者のデータを変更せず、
内部キャッシュ・文書スナップショット・PDFなどの成果物を保存する場合があることを記載します。
`ask` と `read_document` は `openWorldHint: false`、外部ページを取得するツールは
`openWorldHint: true` です。注釈はクライアントの判断を助ける情報であり、承認の省略は
クライアント側の設定によります。
現在のバックエンドは `crawl` の利用者指定JavaScriptを拒否し、hooksも無効です。
これらを有効にする場合は読み取り専用の分類を再確認してください。
`execute_js` を再公開した場合は `readOnlyHint: false`、`destructiveHint: true` とし、
未知の上流ツールの注釈は変更しません。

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

`md` の公開引数は `filter_type`、`query`、`cache_revision` です。旧 `f`、`q`、`c` も
内部で受け付けます。両表記で異なる値を指定した場合はエラーです。
`cache_revision` は既存の改訂文字列であり、真偽値のキャッシュバイパスではありません。
廃止された `output_path`、`hooks.code` はスキーマから除去します。

## BM25と構造化抽出

BM25では上流からraw Markdownを取得し、こちらで段落単位のBM25を計算します。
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
HTML取得は既存バックエンドの `crawl` を使い、独自に任意URLへHTTPアクセスしません。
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

`verify.py --check-stdio --research` で実際のバックエンドを使い、URL整理・元文書の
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

待機を指定すると古いHTMLキャッシュを読まずに取得し、取得結果のキャッシュと文書保存は
継続します。応答に `wait` と `cache_read: false` を含めます。`md` では
`cache_revision` の値にかかわらずこの規則を適用します。指定なし、または追加待機0のみなら、
`raw`/`fit`/`bm25` かつ既定 `cache_revision` では `crawl` 経路を使って HTTP ステータスを検証し
（`status_code` と `http_status_verified: true` を付与）、`llm` または非既定 `cache_revision` では
従来の上流 `md` 経路を使います（`html` はスキーマ抽出向けの前処理済み HTML を維持するため上流 `html` を使用）。
上流が `status_code` を返さない経路では追加取得を行わず `status_code: null`・`http_status_verified: false` を返します。
保存済み文書の読み出しに待機は不要です。

`md` の待機はraw/fit/bm25で利用できます。llmとの併用は取得前に明確なエラーを返します。
raw/fitの生成条件は既存バックエンドに合わせ、bm25は取得後に段落と周辺文脈を選びます。
`raw:` HTMLではバックエンドがブラウザーを省略する場合があるため、追加待機にも
`wait_for_selector` が必要です。CSS待機の時間切れは `wait_timeout`、正常な抽出結果0件は
通常の成功応答として区別します。

HTTP 4xx/5xx（404 `target_not_found`、410 `target_gone`、401 `target_unauthorized`、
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

文書・成果物は `/home/ubuntu/.local/share/crawl4ai-mcp/` に保存します。
`content.sqlite3`、`artifacts/`、署名鍵 `.download-key` を一緒に保全してください。
これは上流キャッシュ `/home/ubuntu/.crawl4ai_cache` とは別の、ubuntu所有の保存領域です。
上流SQLiteをホストの別UIDで開いたり、補助ファイルを削除したりしません。

## エラー・接続制御

上流のHTTPエラーや `success:false` はMCP `isError:true` に正規化します。
共通MCPサービスの操作ログは操作ID・ツール名・成否・エラーコード・時間・返却文字数に限定し、
引数、本文、認証情報、成果物URLを記録しません。SSEセッションは操作ごとに独立し、
失敗したツールを自動再実行しません。既定の並列数4、待機5秒、接続10秒、
上流操作120秒です。空のGET SSE購読は405、HEAD疎通確認は200です。

CaddyのMCP制限は既存方針を維持します。Google公式IPかつ `Google*` UA、
loopback・ホスト自身・`133.71.0.0/16` を許可します。許可クライアントの認証設定は
「認証なし」。上流のBearer値は既存の `.mcp-authorization`（0600）から読みます。
管理RESTや従来SSEは公開しません。Fail2Banの全ポート遮断とISP許可は変更しません。

## 設置・運用

```bash
cd /data/crawl4ai-mcp/main
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
.venv/bin/python -m pip check
install -m 644 deploy/crawl4ai-mcp-http.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now crawl4ai-mcp-http.service
```

Caddyのグローバルオプションに `deploy/caddy-log-redaction.caddy` をimportし、
サイト定義として `deploy/Caddyfile` をimportします。前者はエラーログに残る
元のリクエストURIからもトークンをマスクするために必要です。後者は成果物のアクセス
ログを省略し、トークンをAuthorizationへ移してから上流URIから除去します。
`route` で順序を固定してください。`caddy validate` 後、既存 `caddy.service` をreloadします。

ChatGPT用には `stdio_http_bridge.py` を既存
`/home/ubuntu/crawl4ai-service/sse_stdio_bridge.py` に配置します（旧ファイル名は互換性のため維持）。
既存プロファイルは変更せず、dispatcher active=0を確認して
`tunnel-client@crawl4ai.service` のみ再起動します。追加のpollerを起動しません。
共通HTTPサービスが両経路の依存先になるため、更新時はHTTPを先に準備します。

```bash
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python verify.py --url https://crawl4ai.moukaeritai.work/mcp --check-stdio --artifacts --extraction
.venv/bin/python verify.py --url https://crawl4ai.moukaeritai.work/mcp --check-stdio --followup
```

検証はページ・PDFを実際に取得します。全文再構成、HTTP/stdio共通カタログ、同じ文書の
読み出し、成果物のハッシュと認可、抽出結果とエラー通知を確認し、本文やURLトークンは
表示しません。実際のChatGPT画面からの呼び出しとは区別します。
フィクスチャ試験では大きな日本語文書や、プロキシ障害時のログも検証します。
`--followup` は自己完結した遅延DOMを実際のバックエンドで描画し、同時属性取得、
両抽出ツールとraw/fit/bm25の待機、時間切れ、引数修正情報、無期限保持の通知を確認します。

主な設定: `CRAWL4AI_CONTENT_DIR`、`CRAWL4AI_PUBLIC_BASE_URL`、
`CRAWL4AI_DISABLED_TOOLS`（既定execute_js）、従来の `CRAWL4AI_AUTH_FILE`・
`CRAWL4AI_HTTP_PORT`・`CRAWL4AI_UPSTREAM_SSE_URL`・各タイムアウトと並列数。
stdioブリッジのローカル接続先は `CRAWL4AI_HTTP_BRIDGE_URL` です。

アダプター版は `0.9.6+local.<commit>[.dirty]`。再起動後に `/healthz` とMCPの
`serverInfo.version` で確認します。`/healthz` の `upstream_version` はバックエンドの
実測値で、`upstream_status` は期待版との一致、版ずれ、確認不能を示します。
既知ツールのエラー応答と操作ログには、取得先の拒否・チャレンジ、ブラウザの
ナビゲーション失敗、バックエンド通信障害を示す `reason` が入ります。運用スキルは
`skills/crawl4ai-service/` と `~/.codex/skills/crawl4ai-service/` を同期します。

ロールバックでは元のstdioブリッジとCaddy設定を復元し、上流バックエンドがreadyで
あることを確認して既存トンネルを再起動します。文書・成果物・署名鍵・上流キャッシュは
削除しません。旧HTTP版に戻す場合も成果物トークンのログ保護は保持してください。

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)

## Service icon

The original artwork is `web/favicon.svg`; PNG and maskable exports are in
`web/icons/`, with a real multi-size `web/favicon.ico` for legacy browsers.
`web/server-icons.json` contains the public MCP implementation icon metadata,
with PNG first and SVG as a scalable alternative. Keep its version queries in
sync with changes to the artwork. The icon images are public static assets;
MCP and application access policies are configured separately.

`deploy/icons.caddy` provides the `crawl4ai_mcp_icons` snippet. Import its
file and then invoke the snippet with the absolute `web/` directory inside the
existing site block. Preserve the existing MCP and application access rules.

arm の本番配置は [ルートファイルシステムへのデプロイ手順](deploy/rootfs/README.md) を参照してください。

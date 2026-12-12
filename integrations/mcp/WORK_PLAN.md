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

## Geminiからの追加提案に対する作業計画と実装結果（2026-11-04）

### 現行版との照合

稼働中のMCPをinitializeし、tools/listとソースを確認した時点のバージョンは
`0.9.5+local.bb1c6aa31d3b`。以下は採用時の計画。実装・検証の結果は末尾に記載する。

| 提案 | 現行版で確認した状態 | 方針 |
| --- | --- | --- |
| テキストとhrefの同時取得 | CSS抽出はテキスト、単一属性、HTMLのいずれか。複数属性指定なし | 追加する |
| SPAの待機条件 | mdと両抽出ツールには待機引数なし。crawlには制約付き設定がある | 安全なCSS待機と秒数指定を追加する |
| 配列抽出の説明 | 配列抽出は実装・テスト済み。tools/listの例は単一オブジェクトのみ | 正しい配列・表の例を説明に追加する |
| 不正な引数名の通知 | mdにlimitを渡すと、キー名のないadditionalPropertiesエラーを返すことを実機で再現 | エラー情報を改善する |
| document_idのTTL | SQLiteに無期限保存。READMEには記載済みだがツール説明には明記なし | 無期限保存を維持し、説明と未発見時の案内を改善する |

提案1〜4は現行版にも該当する。SPAの空振り原因が待機不足だったかは、今回の
照合だけでは確定しない。待機条件が満たされたかを判別できるテストで検証する。

### 第1段階：エラーと説明の改善（提案4・3・5）

1. 引数検証エラーの整形を共通化する。
   - `invalid_arguments`と`isError: true`は維持する。
   - 未知のキー、許可されたキー、問題の位置を返す。例：
     `Unrecognized parameter: limit. Allowed parameters: ...`。
   - ネストしたオブジェクトや配列でも位置を識別できるようにする。
     必須項目不足・型・範囲違反にも、修正に必要な項目名を添える。
   - 入力値や認証情報はエラーに転載せず、キー一覧の件数・長さを制限する。
     値を含むjsonschemaのエラー文をそのまま返さない。
2. `extract_json`のツール説明に、実行できる短い配列の例を追加する。
   - 繰り返し対象の`x-selector`は配列スキーマ側、列の指定は`items`内に置く。
     提案文の例には配列側の繰り返し対象がないため、そのまま採用しない。
   - READMEにはリストと表の例を載せ、表では`tr:has(td)`などで見出しだけの行を除く。
     欠損する列は任意項目として扱う例にする。自動的な結合セル展開は別の機能とする。
3. `md`・`html`・`ask`・`read_document`などの保存文書に関する説明を統一する。
   - 自動TTL・自動削除なし、保存データがある限り再起動後も同じIDが使えると明記する。
   - 保存文書の応答に`expires_at: null`を追加し、既存の保存時刻・元URLは維持する。
   - 存在しないIDは`document_not_found`として、元の取得ツールと引数での再取得を案内する。
     現在のIDはハッシュなので、レコード消失後にIDだけから元URLを復元できない。
     URLが不明な場合はURLを推測せず、誤って「期限切れ」とも説明しない。
     `read_document`が自動的に再取得する仕様にはしない。

対象は主に`agent_tools.py`、`content_store.py`、`documents.py`、README。
完了条件は、不正引数が修正可能な情報を返すこと、説明中の配列例で複数行を正しく
抽出できること、保存済みIDの継続利用と未発見IDの案内を区別できること。

### 第2段階：テキストと複数属性の同時取得（提案1）

- `extract_by_selector`に任意の`attributes`引数を追加する。
  `attributes: ["text", "href"]`で、同じDOM要素から
  `items: [{"text": "記事タイトル", "href": "https://example.com/article"}]`を返す。
- `text`を可読テキスト取得の予約名として定義し、欠けた属性は`null`にする。
  属性数と名前の長さには上限を設ける。
- 相対URLを扱えるようにし、取得結果の実際のURLとHTMLのbase要素を考慮する。
  絶対URL化は新しい形式に適用し、従来の`attribute: "href"`の返却値は維持する。
- 従来の文字列配列、`attribute`、`include_html`、`offset`、`limit`は維持する。
  新しい複数属性指定と既存の単一属性・HTML指定を併用した場合は明確に拒否する。
- タイトルとURLの取得は一度のページ取得で完結させる。大きな返却値は既存の保存文書・
  チャンク機構に載せ、応答サイズ上限を維持する。

完了条件は、リスト要素のテキストとURLが対応し、相対URL・欠けたhref・ページ分割・
従来形式の互換性を確認できること。

### 第3段階：SPA向けの待機条件（提案2）

- `extract_by_selector`、`extract_json`、`md`に以下を追加する。
  - `wait_for_selector`：CSSセレクタ。任意JavaScriptは受け付けない。
  - `wait_timeout_ms`：待機上限。初期案は既定10,000、最大30,000ミリ秒。
  - `delay_seconds`：追加待機。初期案は0〜10秒。
- 両抽出ツールは共通の取得処理で、既存バックエンドの`crawl`にCSS待機設定を渡す。
  セレクタ不正は取得前に拒否し、待機条件未達と正常な抽出結果0件を区別する。
- 現行バックエンドの`md`は待機設定を受け取れないため、単に引数を転送するだけでは
  対応できない。待機指定時は`crawl`経由で取得したMarkdownを既存の保存・BM25処理へ
  接続する。raw/fitの生成条件を現在の経路と照合し、待機なしの既存経路を維持する。
- 初期対応はraw/fit/bm25を対象とする。llmと待機の併用は初期対応外として説明し、
  指定されたら取得前に明確なエラーを返す。待機指定を黙って無視しない。
- 待機条件が違う要求に古いHTMLを流用しないよう、キャッシュの読み出し条件を決める。
  必要な再取得後も保存は継続し、自動削除・TTLは導入しない。
- 既存の呼び出し期限内に収め、外部ページに操作を加えるJSやhooksは有効にしない。
  読み取り専用の注釈と既存のネットワーク制限を維持する。

完了条件は、遅延描画のフィクスチャで待機後に抽出できること、存在しないセレクタが
期限内に明確なエラーになること、各Markdownモードとキャッシュの扱いが説明どおりに
なること。実際のNHKページなどの変化は補助的な確認にとどめる。

### 検証・反映

各段階を独立して確認できる変更にし、既存のHTTP/stdio両経路で同じ定義・結果を確認する。
機能変更時は既存29件のテストに、上記の境界と互換性を検証するケースを加え、
unittest・pip checkを実行する。説明文だけの変更には不要な動作試験を追加しない。

実装後はREADMEとinstalled/bundled skillを同期し、テスト後にコミット・プッシュする。
既存のバージョン表記を維持してHTTPサービスへ反映し、稼働中のtools/listを再確認する。
ChatGPTは既存トンネル、Geminiなどは直接HTTPを使い、クライアントのツール定義も更新する。
この計画文書の保存のみではサービスを再起動しない。

### 実装・検証結果

第1〜3段階を実装した。入力値を転載しない構造化引数エラー、テスト済みの表抽出例、
`expires_at: null`と`document_not_found`、複数属性の同時取得、CSSと追加秒数の待機を追加した。
既存の引数・属性値・保存済みID・読み取り専用の注釈は維持している。

既存29件と追加11件、計40件のテストが成功し、pip checkとスキル検証も成功した。
本番反映前の候補サービスを別ポート・一時保存領域で起動し、実際のバックエンドと
既存stdioブリッジを使って`verify.py --check-stdio --followup`を実行した。
自己完結したHTMLの遅延DOMで、待機前0件→待機後2件の同時属性取得、両抽出ツール、
raw/fit/bm25、追加待機、時間切れ、引数修正情報、未発見文書の案内を確認した。
詳細な実行結果は無視対象の`verification/followup-*-tests.log`と
`verification/followup-candidate-acceptance.json`に保存する。

実装時にv0.9.5は`raw:` HTMLをブラウザーなしで処理すると追加待機を無視することを確認した。
そのため`raw:`で追加待機だけを指定する要求は明確なエラーにし、CSSセレクタの併用を案内する。
HTTP(S)ページの追加待機のみの指定は利用できる。fitは上流と同じ
`PruningContentFilterLXML`の既定値を使う。上流バックエンドやその設定の変更は不要。

最終反映では既存文書の読み出しを確認し、HTTPサービスだけを更新する。
本番HTTPSと既存stdioブリッジの結果は`verification/followup-live-acceptance.json`に保存し、
本番確認用の本文・成果物トークン・認証情報をGitへ追加しない。

## Research usability follow-up (2026-11-04)

The saved Amazon samples confirm substantial URL overhead: one 57,913-character
document contains about 45,694 URL characters, including 18 URLs over 500 chars.
These are local observations, not an assertion of durable bot-block bypass.

1. Add opt-in strip_tracking_urls to Markdown and Markdown selector extraction.
   Retain product identifiers and meaningful query parameters; protect signed
   URLs. Unlink recognized ad redirects while preserving their readable labels,
   and unwrap known redirects only when a valid destination is available.
   Preserve the original document and default raw/fit/BM25 behavior. Apply
   cleanup before BM25/snapshot pagination and report size/URL changes.
2. Add output_format=markdown to extract_by_selector. Preserve headings, links
   and tables from the matched blocks, resolve relative links, and retain
   existing text/attribute/HTML formats and bounded snapshot output.
3. Test Markdown syntax/code/table preservation, signed/product URLs, selector
   Markdown, opt-in compatibility, bounds and HTTP/stdio behavior. Measure the
   saved real sample locally and validate with deterministic HTML fixtures.
   Update the skill, commit/push and reload only the common HTTP facade.

Implementation qualification: 50 tests passed, including tracking/signed/product
URLs, code and table preservation, original document recovery and selector-mode
compatibility. pip check and skill validation passed. The real-backend candidate
passed verify.py --check-stdio --research. The saved Amazon sample shrank from
57,913 to 16,435 characters (41,478 saved, approximately 72%), with 18 recognized
advertising links unlinked and readable labels retained. Only opt-in requests
use cleanup. Private evidence is in verification/research-*. Original snapshots,
the no-expiry policy and existing transport/access controls are preserved.

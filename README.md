# Crawl4AI HTTP MCP

GitHub: [TakashiSasaki/crawl4ai-mcp](https://github.com/TakashiSasaki/crawl4ai-mcp)
（非公開リポジトリ）。

既存のCrawl4AI MCP/SSEに、他のエージェントが直接接続できるStreamable HTTPの
入口を追加します。ChatGPTは引き続き既存のSecure MCP Tunnelを使用します。

| 利用元 | 経路 |
| --- | --- |
| ChatGPT | 既存トンネル → 既存stdio/SSEブリッジ → Crawl4AI |
| その他のエージェント | HTTPS `/mcp` → Caddy → 本アダプター → 認証付きMCP/SSE → Crawl4AI |

- 公開URL: `https://crawl4ai.moukaeritai.work/mcp`
- Transport: **Streamable HTTP**、JSON応答、ステートレス。
- アダプター: `127.0.0.1:8784`、systemd user unit `crawl4ai-mcp-http.service`。
- バックエンド: 既存の `http://127.0.0.1:11235/mcp/sse`、Crawl4AI v0.9.5。
- ソース: `/data/crawl4ai-mcp/main`。共有Git管理領域は隣の `.bare`。
- キャッシュ: バックエンド既存の `/home/ubuntu/.crawl4ai_cache` を利用します。
  このアダプターは独自のキャッシュや削除処理を追加しません。

## 動作

ツールの一覧・引数スキーマ・annotations・結果のcontent/structuredContent/_metaを
MCPとして転送します。ツール定義をREST用に再実装しません。resourcesの一覧・
テンプレート・読み出しも転送します。現行バックエンドには
`md`、`html`、`screenshot`、`pdf`、`execute_js`、`crawl`、`ask` があります。
モデルを使う機能の資格情報は既存バックエンドの設定に従います。

各操作は独立した認証付きSSEセッションを開きます。バックエンド切断後も次の
リクエストで新規接続し、実行中のツールを自動再送しません。同時実行は既定4件、
空き待ちは5秒、接続は10秒、初期化からツール応答まで全体で120秒に制限します。
HTTP/認証/タイムアウト障害の詳細はクライアントに返さず、ツールエラーにします。
バックエンド自身が返すMCPエラー・ツールエラーは意味を保持して転送します。

初期化はアダプターのプロトコル初期化です。`/healthz` はアダプターの生存確認です。
バックエンドの稼働確認には `tools/list` と実際のツール呼び出しを使います。

## 接続元と認証

Caddyは既存MCPと同じ方針でMCP/healthアクセスを制限します。

- Google公式IP帯域 **かつ** `Google*` User-Agent。
- ホスト自身・loopback、および研究機関の既存許可範囲 `133.71.0.0/16`。
- その他の接続元は切断します。新しいエージェントの利用元は明示的に追加します。

許可されたクライアント側の認証設定は「認証なし」です。バックエンド用の
Bearer値はサーバー内の `/home/ubuntu/crawl4ai-service/.mcp-authorization`
（0600）から各操作時に読み込み、SSE GETとmessage POSTの両方に付与します。
この値をエージェント側に配布しません。SDKの同一オリジン検査で認証付き通信先を
制約し、HTTP側のHost/Originも検証します。管理REST APIや従来のSSEは公開しません。
公開トップページには接続先だけを表示します。OAuthを提供していないことを示す
discoveryプローブは404を返します。

Fail2Banの全ポート遮断と既存のISP許可リストは、このデプロイでは変更しません。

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

`deploy/Caddyfile` を既存 `/home/ubuntu/caddy/Caddyfile` からimportし、
`caddy validate` に通した後 `systemctl --user reload caddy.service` で反映します。
既存サービスのブロックを置き換えません。

```bash
systemctl --user status crawl4ai-mcp-http.service --no-pager
journalctl --user -u crawl4ai-mcp-http.service -n 40 --no-pager
curl --fail http://127.0.0.1:8784/healthz
.venv/bin/python verify.py --url https://crawl4ai.moukaeritai.work/mcp --check-stdio
```

`verify.py` は実際にページを取得します。HTTPと既存stdioブリッジのツール定義を
比較し、指定時には両経路で同時にMarkdownを取得します。stdio検証はChatGPTからの
呼び出し実績とは別です。既存トンネルの状態・制御プレーンのpollingも別途確認します。
既存のトンネルID/profile/poller/バックエンドを変更する必要はありません。

設定変数（systemdのdrop-inなどで設定）:

| 変数 | 既定値 |
| --- | --- |
| `CRAWL4AI_UPSTREAM_SSE_URL` | `http://127.0.0.1:11235/mcp/sse`（loopbackのみ） |
| `CRAWL4AI_AUTH_FILE` | `/home/ubuntu/crawl4ai-service/.mcp-authorization` |
| `CRAWL4AI_HTTP_PORT` | `8784` |
| `CRAWL4AI_CALL_TIMEOUT` | `120`秒 |
| `CRAWL4AI_CONNECT_TIMEOUT` | `10`秒 |
| `CRAWL4AI_MAX_CONCURRENCY` | `4` |
| `CRAWL4AI_QUEUE_TIMEOUT` | `5`秒 |

バージョンはバックエンドの互換対象を基準に `0.9.5+local.<commit>[.dirty]` と
表示します。`upstream-version.txt` はバックエンドの互換性を検証して更新します。
起動ログ、MCP `serverInfo.version`、`/healthz` に同じビルドが現れます。

HTTP側を戻すときはCaddyの該当importを外してvalidate/reloadし、
`systemctl --user disable --now crawl4ai-mcp-http.service` で本アダプターだけを停止します。
既存のChatGPTトンネル・Dockerコンテナ・キャッシュはそのまま利用できます。

## 開発

```bash
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m pip check
```

テストは認証付きSSEフィクスチャと実際のHTTPクライアントを使用します。
本番資格情報や外部のクロールは使いません。運用知識は `skills/crawl4ai-service/`
に同梱し、インストール先 `~/.codex/skills/crawl4ai-service/` と同期します。

2026-11-03の導入時に14件のフィクスチャテスト、公開HTTPSでのツール定義の一致と
`md`による取得、HTTP/既存stdioの同時取得を確認しました。未許可の接続元は
偽装Google UA・転送ヘッダー付きでも拒否され、既存トンネルは同じPIDで
live/ready・正常pollingを維持しました。新しいChatGPTからの実呼び出し確認は
この検証に含めていません。

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)

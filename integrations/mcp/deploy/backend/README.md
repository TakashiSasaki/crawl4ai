# Crawl4AI backend deployment source

このディレクトリは、既存のCrawl4AIサービスを導入した際に作成した設定・検証コードの
Git管理用ソースです。コンテナ内のCrawl4AI本体は公式イメージを利用します。

| ファイル | 用途 |
| --- | --- |
| `docker-compose.yml` | このホストの稼働設定と同じComposeソース |
| `.env.example` | 必要な環境変数の名前。実際の値は含まない |
| `crawl-request.json` | SDKで生成したキャッシュ有効化済みの公開URL用検証入力 |
| `verify_backend.py` | REST認証・クロール・native MCP/SSEを確認する標準ライブラリのみのスクリプト |
| `upstream-image.json` | 取り込んだ時点の上流バージョン・実イメージID・レジストリdigest |

稼働ディレクトリは `/home/ubuntu/crawl4ai-service/` です。Composeはソースと同内容を
そこへ配置し、検証スクリプトは `verify.py` として配置します。
Git管理のために稼働ディレクトリやキャッシュを移動する必要はありません。

既存ホストの設定には、loopbackの11235ポート、1GiB共有メモリ、補助グループ1001、
`/home/ubuntu/.crawl4ai_cache` からコンテナの `/home/appuser/.crawl4ai` へのマウントが
含まれます。別ホストでは利用するイメージの実UID/GIDと保存先を確認してください。
`latest`の実体を記録したものが `upstream-image.json` です。

実際の `.env` と `.mcp-authorization` は稼働ディレクトリの秘密ファイル（0600）として
維持します。テンプレートへ実値を記入してコミットしないでください。
Composeの構文検証では解決済みの環境変数を表示しない形を使います。

```bash
sudo docker compose --env-file /home/ubuntu/crawl4ai-service/.env \
  -f /data/crawl4ai-mcp/main/deploy/backend/docker-compose.yml config --quiet
```

バックエンドを直接確認する場合:

```bash
CRAWL4AI_SERVICE_DIR=/home/ubuntu/crawl4ai-service \
CRAWL4AI_VERIFY_DIR=/data/crawl4ai-mcp/main/verification/backend \
  python3 /data/crawl4ai-mcp/main/deploy/backend/verify_backend.py
```

これは実際に `https://example.com` を取得します。出力先に既存の
`crawl-request.json` がなければ、このディレクトリの検証入力を使います。
結果・取得本文は無視対象の `verification/` に保存し、ソースに混ぜません。
共通MCPの分割取得・成果物・抽出機能の検証には、リポジトリ直下の `verify.py` を使います。

旧SSE-to-stdioブリッジの原型は `../../legacy/sse_stdio_bridge.py` に保存しています。
現在のChatGPT経路には、直下の `stdio_http_bridge.py` を使用します。

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)

# arm のルートファイルシステムへのデプロイ

この手順は既存の Crawl4AI と SearXNG のペアを再配置・更新します。開発用の
worktree は `/data` に置き、稼働用のリリースは
`~/.local/share/mcp-deploy/releases/` に置きます。

## 前提

- `ubuntu` として実行します。既存の Docker、Caddy、systemd ユーザーサービス、
  Secure MCP Tunnel の設定を使います。
- `/data/crawl4ai-mcp/main` と `/data/searxng-mcp/main` を対象コミットで
  checkout し、作業ツリーをクリーンにします。
- Crawl4AI の既存バックエンドと認証ファイルは
  `~/crawl4ai-service` の配置を使います。Crawl4AI 本体の上流イメージ更新は
  [バックエンド手順](../backend/README.md) に従って別途実施します。
- SearXNG の既存 Compose プロジェクト、キャッシュボリューム、シークレットを
  引き継ぎます。既存の GitHub 検索キャッシュを切り替え時の照合に使います。

## 準備と切り替え

```sh
cd /data/crawl4ai-mcp/main
./deploy/rootfs/deploy.py stage
./deploy/rootfs/check.sh /home/ubuntu/.local/share/mcp-deploy/releases/<出力された名前>
./deploy/rootfs/deploy.py activate /home/ubuntu/.local/share/mcp-deploy/releases/<出力された名前>
```

`stage` はコミットのアーカイブから別ディレクトリへ配置し、リポジトリごとの
`requirements.lock` から OS 管理の Python で仮想環境を作ります。SearXNG イメージ
はリリース固有のタグでビルドします。既存コンテナとユーザーサービスは稼働を続けます。
シークレットファイルは稼働中の SearXNG の Compose ディレクトリから引き継ぎます。
運用設定の別コピーを使う場合は `stage --searx-secret PATH` を指定できます。
検索キャッシュのキーに使うシークレットは同一である必要があります。

共有 Caddy の設定は現行ファイルから生成します。2サービスの設定断片は選択したコミット
から取得し、起動時に必要な他サービスの `/data` 上のインポートもリリースに複製します。
他サイトの静的ファイルとバックエンドは各サービスの運用範囲です。
共有設定の別の箇所に変更があった場合は、改めて `stage` を実行します。

`activate` は既存の設定をバックアップし、両 HTTP サービス、Caddy、SearXNG
コンテナを切り替えます。SearXNG のトンネルと、ブリッジが変更された場合の Crawl4AI のトンネルは dispatcher が idle の時点で再起動します。
ヘルス応答が示すビルド版と、キャッシュの既存取得時刻が一致すれば
`~/.local/share/mcp-deploy/current` を更新します。エラー時は旧設定への復帰を試みます。

## 確認と切り戻し

- `/healthz` と両トンネルの readiness を確認し、HTTPS と接続済みコネクターで
  Markdown と検索を各1回実行します。HTTPS の検証は各リポジトリの既存
  `verify.py` と `test_client.py` を使用できます。
- `sudo unshare --mount --propagation private` で隔離し、最初に `cd /home/ubuntu`
  してから、その名前空間内だけで `umount -l /data` を行います。
  (1) 既存のサービスと別のポートで両 MCP を起動し、
  (2) `caddy validate` にルート側の設定を指定します。
- 手動で戻す場合は、リリースの `rollback/` から Caddyfile、2つのユーザーサービス、
  SearXNG トンネルプロファイル、Crawl4AI ブリッジを戻します。`ready.json` の `previous_compose` を
  指定し、プロジェクト `searxng-mcp-local` で SearXNG を起動します。
  `systemctl --user daemon-reload`、HTTP サービス再起動、Caddy リロード、
  idle 確認後の SearXNG トンネル再起動を行います。必要なら `current` リンクも戻します。

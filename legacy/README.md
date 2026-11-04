# Historical SSE relay

`sse_stdio_bridge.py` は、直接HTTPサービスを追加する前に作成したSSE-to-stdio
ブリッジのソースです。旧実装の保全・比較・ロールバック用にGitで管理します。

現在のトンネルはリポジトリ直下の `stdio_http_bridge.py` を使い、共通MCPの
分割返却・成果物URL・エラー処理を利用します。この旧実装を通常の更新時に
稼働パスへ戻さないでください。

元の実装は、配置先と同じディレクトリの `.mcp-authorization` を読みます。
認証ファイル、トンネルプロファイル、実行ログはこのアーカイブに含めません。

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)

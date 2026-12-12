"""Legacy SSE entry point. The installed crawl4ai-mcp command defaults to native.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
if __package__:
    from ._facade.agent_mcp import server as _server
else:
    from _facade.agent_mcp import server as _server

Settings = _server.Settings
Upstream = _server.Upstream
read_authorization = _server.read_authorization


def create_app(settings=None, backend=None):
    settings = settings or Settings.from_env()
    return _server.create_app(settings, backend=Upstream(settings) if backend is None else backend)


def main():
    _server.main(default_backend="sse", backends=("sse",))


if __name__ == "__main__":
    main()

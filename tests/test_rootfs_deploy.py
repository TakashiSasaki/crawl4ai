import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock

DEPLOY_PATH = Path(__file__).resolve().parents[1] / "deploy/rootfs/deploy.py"
SPEC = importlib.util.spec_from_file_location("rootfs_deploy", DEPLOY_PATH)
DEPLOY = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(DEPLOY)


class RootfsDeployUnitTests(unittest.TestCase):
    def test_rewrite_service_unit_supports_two_and_three_path_occurrences(self):
        old_searx = "/home/ubuntu/.local/share/mcp-deploy/releases/20261206.old/searxng"
        new_searx = "/home/ubuntu/.local/share/mcp-deploy/releases/20261206.new/searxng"
        searx_unit = (
            "[Service]\n"
            f"WorkingDirectory={old_searx}\n"
            "Environment=SEARXNG_URL=http://127.0.0.1:8081\n"
            f"ExecStart={old_searx}/run.sh --transport streamable-http --host 127.0.0.1 --port 8781\n"
        )
        updated_searx = DEPLOY.rewrite_service_unit(searx_unit, new_searx, "searxng.service")
        self.assertIn(f"WorkingDirectory={new_searx}\n", updated_searx)
        self.assertIn(f"ExecStart={new_searx}/run.sh --transport streamable-http --host 127.0.0.1 --port 8781\n", updated_searx)
        self.assertNotIn(old_searx, updated_searx)

        old_crawl = "/home/ubuntu/.local/share/mcp-deploy/releases/20261206.old/crawl4ai"
        new_crawl = "/home/ubuntu/.local/share/mcp-deploy/releases/20261206.new/crawl4ai"
        crawl_unit = (
            "[Service]\n"
            f"WorkingDirectory={old_crawl}\n"
            f"ExecStart={old_crawl}/.venv/bin/python {old_crawl}/server.py\n"
            "Environment=CRAWL4AI_AUTH_FILE=/home/ubuntu/crawl4ai-service/.mcp-authorization\n"
        )
        updated_crawl = DEPLOY.rewrite_service_unit(crawl_unit, new_crawl, "crawl4ai.service")
        self.assertIn(f"WorkingDirectory={new_crawl}\n", updated_crawl)
        self.assertIn(f"ExecStart={new_crawl}/.venv/bin/python {new_crawl}/server.py\n", updated_crawl)
        self.assertIn("Environment=CRAWL4AI_AUTH_FILE=/home/ubuntu/crawl4ai-service/.mcp-authorization\n", updated_crawl)
        self.assertNotIn(old_crawl, updated_crawl)

    def test_rewrite_service_unit_rejects_mixed_or_malformed_paths(self):
        old_a = "/home/ubuntu/.local/share/mcp-deploy/releases/20261206.old/crawl4ai"
        old_b = "/home/ubuntu/.local/share/mcp-deploy/releases/20261206.other/crawl4ai"
        new_root = "/home/ubuntu/.local/share/mcp-deploy/releases/20261206.new/crawl4ai"
        mixed_cases = [
            f"[Service]\nWorkingDirectory={old_a}\nExecStart={old_b}/.venv/bin/python {old_a}/server.py\n",
            f"[Service]\nWorkingDirectory={old_a}\nExecStart=/data/crawl4ai-mcp/main/.venv/bin/python {old_a}/server.py\n",
            f"[Service]\nWorkingDirectory={old_a}\nExecStart=/usr/bin/python3 /tmp/other.py\n",
            f"[Service]\nExecStart={old_a}/server.py\n",
            f"[Service]\nWorkingDirectory={old_a}\nWorkingDirectory={old_a}\nExecStart={old_a}/server.py\n",
        ]
        for bad_unit in mixed_cases:
            with self.subTest(bad_unit=bad_unit):
                with self.assertRaises(RuntimeError):
                    DEPLOY.rewrite_service_unit(bad_unit, new_root, "bad.service")

    def test_install_configs_validates_all_files_before_writing_any(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release = root / "releases/20261206.new"
            (release / "crawl4ai").mkdir(parents=True)
            (release / "crawl4ai/stdio_http_bridge.py").write_text("# bridge\n")
            caddy_src = root / "staged.caddy"
            caddy_src.write_text(":80 {}\n")

            old_c = "/home/ubuntu/.local/share/mcp-deploy/releases/20261206.old/crawl4ai"
            old_s = "/home/ubuntu/.local/share/mcp-deploy/releases/20261206.old/searxng"
            u_crawl = root / "crawl4ai-mcp-http.service"
            u_searx = root / "searxng-mcp-http.service"
            u_crawl_orig = f"[Service]\nWorkingDirectory={old_c}\nExecStart={old_c}/.venv/bin/python {old_c}/server.py\n"
            u_searx_orig = f"[Service]\nWorkingDirectory={old_s}\nExecStart={old_s}/run.sh\n"
            u_crawl.write_text(u_crawl_orig)
            u_searx.write_text(u_searx_orig)

            profile = root / "searxng.yaml"
            profile.write_text("command: /invalid/unexpected.py\n")
            caddy_dst = root / "Caddyfile"
            caddy_dst.write_text("# old caddy\n")
            bridge_dst = root / "sse_stdio_bridge.py"
            bridge_dst.write_text("# old bridge\n")

            with mock.patch.multiple(
                DEPLOY,
                SERVICE_CONFIGS=(u_crawl, u_searx),
                PROFILE=profile,
                CADDY=caddy_dst,
                BRIDGE=bridge_dst,
            ):
                with self.assertRaises(RuntimeError):
                    DEPLOY.install_configs(release, {"caddy": str(caddy_src)})

            self.assertEqual(u_crawl.read_text(), u_crawl_orig)
            self.assertEqual(u_searx.read_text(), u_searx_orig)
            self.assertEqual(caddy_dst.read_text(), "# old caddy\n")
            self.assertEqual(bridge_dst.read_text(), "# old bridge\n")


if __name__ == "__main__":
    unittest.main()

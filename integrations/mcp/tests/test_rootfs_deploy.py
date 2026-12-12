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

    def test_bridge_needs_restart_detects_stale_process_even_when_file_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bridge = root / "sse_stdio_bridge.py"
            backup = root / "rollback"
            backup.mkdir()
            bridge.write_bytes(b"same-content")
            (backup / bridge.name).write_bytes(b"same-content")

            bridge_stat = bridge.stat()
            older_proc = mock.Mock(st_mtime_ns=bridge_stat.st_mtime_ns - 1_000_000)
            newer_proc = mock.Mock(st_mtime_ns=max(bridge_stat.st_mtime_ns, bridge_stat.st_ctime_ns) + 1_000_000)

            real_stat = Path.stat

            def fake_stat(self, *args, **kwargs):
                if str(self) == "/proc/4321":
                    return proc_stat_result
                return real_stat(self, *args, **kwargs)

            with mock.patch.object(DEPLOY, "BRIDGE", bridge), mock.patch.object(Path, "stat", fake_stat):
                proc_stat_result = older_proc
                with mock.patch.object(DEPLOY, "output", return_value="ActiveState=active\nMainPID=4321"):
                    self.assertTrue(DEPLOY.bridge_needs_restart(backup))

                proc_stat_result = newer_proc
                with mock.patch.object(DEPLOY, "output", return_value="ActiveState=active\nMainPID=4321"):
                    self.assertFalse(DEPLOY.bridge_needs_restart(backup))

                with mock.patch.object(DEPLOY, "output", return_value="ActiveState=inactive\nMainPID=0"):
                    self.assertTrue(DEPLOY.bridge_needs_restart(backup))

                with mock.patch.object(DEPLOY, "output", return_value="ActiveState=active\nMainPID=99999999"):
                    def missing_proc(self, *args, **kwargs):
                        if str(self) == "/proc/99999999":
                            raise FileNotFoundError(str(self))
                        return real_stat(self, *args, **kwargs)

                    with mock.patch.object(Path, "stat", missing_proc):
                        self.assertTrue(DEPLOY.bridge_needs_restart(backup))

    def test_bridge_needs_restart_returns_true_when_bytes_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bridge = root / "sse_stdio_bridge.py"
            backup = root / "rollback"
            backup.mkdir()
            bridge.write_bytes(b"new-content")
            (backup / bridge.name).write_bytes(b"old-content")

            with mock.patch.object(DEPLOY, "BRIDGE", bridge):
                self.assertTrue(DEPLOY.bridge_needs_restart(backup))

    def test_activate_checks_idle_and_restarts_crawl4ai_when_bridge_process_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            releases = root / "releases"
            release = releases / "20261207.test"
            (release / "searxng").mkdir(parents=True)
            (release / "searxng/compose.rootfs.yaml").write_text("services: {}\n")
            prev_compose = root / "prev-compose.yaml"
            prev_compose.write_text("services: {}\n")
            caddy_src = root / "staged.caddy"
            caddy_src.write_text(":80 {}\n")

            cfg_dir = root / "cfg"
            cfg_dir.mkdir()
            configs = []
            for name in ("Caddyfile", "searxng.yaml", "sse_stdio_bridge.py", "crawl4ai-mcp-http.service", "searxng-mcp-http.service"):
                p = cfg_dir / name
                p.write_text(f"# {name}\n")
                configs.append(p)
            bridge_cfg = cfg_dir / "sse_stdio_bridge.py"

            baseline = {str(p): DEPLOY.configuration_hash(p) for p in configs}
            (release / "ready.json").write_text(
                DEPLOY.json.dumps({
                    "baseline": baseline,
                    "previous_compose": str(prev_compose),
                    "caddy": str(caddy_src),
                })
            )

            events = []

            def fake_check_idle(app):
                events.append(("check_idle", app))

            def fake_service(*args):
                events.append(("service", args))

            with mock.patch.multiple(
                DEPLOY,
                BASE=root,
                RELEASES=releases,
                CONFIGS=tuple(configs),
                BRIDGE=bridge_cfg,
                previous_compose=lambda: prev_compose,
                check_idle=fake_check_idle,
                check_cache_secret=lambda _cfg: None,
                existing_cache_probe=lambda: "2026-12-07T00:00:00Z",
                install_configs=lambda _rel, _meta: None,
                service=fake_service,
                compose=lambda *_args: None,
                verify_http=lambda _rel: None,
                bridge_needs_restart=lambda _backup: True,
            ):
                DEPLOY.activate(release)

            self.assertIn(("service", ("restart", "tunnel-client@crawl4ai.service")), events)
            restart_idx = events.index(("service", ("restart", "tunnel-client@crawl4ai.service")))
            self.assertEqual(events[restart_idx - 1], ("check_idle", "crawl4ai"))
            self.assertEqual(events[restart_idx + 1], ("check_idle", "crawl4ai"))
            self.assertEqual((root / "current").resolve(), release.resolve())


if __name__ == "__main__":
    unittest.main()

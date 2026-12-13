import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pixcell_launcher as launcher  # noqa: E402


class StartupTests(unittest.TestCase):
    def test_loads_installer_settings_with_utf8_bom(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "launcher.json"
            config.write_text('{"ssh_host": "test-cluster"}', encoding="utf-8-sig")
            with patch.object(launcher, "CONFIG_PATH", config):
                self.assertEqual(launcher.load_config()["ssh_host"], "test-cluster")

    def test_tunnel_health_check_uses_plain_http(self):
        with patch.object(launcher, "HTTPConnection") as connect:
            connection = connect.return_value
            response = connection.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"release": "pilot"}'
            self.assertTrue(launcher.health_ok(18780, release="pilot"))
            self.assertFalse(launcher.health_ok(18780, release="different"))
            connect.assert_called_with("127.0.0.1", 18780, timeout=5)
            connection.request.assert_called_with("GET", "/api/health")
            connection.close.assert_called()


class ModeProfileTests(unittest.TestCase):
    def test_live_paths(self):
        cfg = launcher.apply_mode({"ssh_host": "elsc", "project_dir": "/proj"}, "live")
        self.assertEqual(cfg["mode"], "live")
        self.assertEqual(cfg["port"], launcher.LIVE_PORT)
        self.assertEqual(cfg["release_root"], "/proj/current")
        self.assertEqual(cfg["state_dir"], "/proj/data/runtime")
        self.assertEqual(cfg["annotator_config"], "/proj/data/config.yaml")

    def test_dev_paths(self):
        cfg = launcher.apply_mode({"ssh_host": "elsc", "project_dir": "/proj/"}, "dev")
        self.assertEqual(cfg["mode"], "dev")
        self.assertEqual(cfg["port"], launcher.DEV_PORT)
        self.assertEqual(cfg["release_root"], "/proj/development")
        self.assertEqual(cfg["state_dir"], "/proj/development/staging/runtime")
        self.assertEqual(cfg["annotator_config"], "/proj/development/staging/config.yaml")

    def test_activate_paths_dev_uses_separate_appdata(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"APPDATA": directory}):
                launcher.activate_paths("dev")
                self.assertTrue(str(launcher.DATA_DIR).endswith("PixCellDev"))
                self.assertEqual(launcher.DISPLAY_NAME, "PixCellDevLauncher")
                self.assertEqual(launcher.PROFILE_DIR.name, "dev-profile")
                launcher.activate_paths("live")
                self.assertTrue(str(launcher.DATA_DIR).endswith("PixCell"))
                self.assertEqual(launcher.DISPLAY_NAME, "PixCell")

    def test_dev_executable_name(self):
        self.assertTrue(launcher.is_dev_executable(r"C:\Apps\PixCellDevLauncher.exe"))
        self.assertTrue(launcher.is_dev_executable("PixCellDevLauncher"))
        self.assertFalse(launcher.is_dev_executable(r"C:\Apps\PixCell.exe"))

    def test_seed_ssh_host_from_live(self):
        with tempfile.TemporaryDirectory() as directory:
            live = Path(directory) / "PixCell"
            live.mkdir()
            (live / "launcher.json").write_text('{"ssh_host": "from-live"}', encoding="utf-8")
            with patch.dict(os.environ, {"APPDATA": directory}):
                seeded = launcher.seed_ssh_host_from_live({"ssh_host": ""})
                self.assertEqual(seeded["ssh_host"], "from-live")
                kept = launcher.seed_ssh_host_from_live({"ssh_host": "already"})
                self.assertEqual(kept["ssh_host"], "already")


class DurationTests(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(launcher.parse_slurm_duration("1-02:03:04"), 93784)
        self.assertEqual(launcher.parse_slurm_duration("7:59:12"), 28752)
        self.assertEqual(launcher.parse_slurm_duration("59:12"), 3552)
        self.assertIsNone(launcher.parse_slurm_duration("UNLIMITED"))
        self.assertIsNone(launcher.parse_slurm_duration(""))

    def test_format_duration(self):
        self.assertEqual(launcher.format_duration(7 * 3600 + 5 * 60), "7h 05m")
        self.assertEqual(launcher.format_duration(5 * 86400), "5d 0h")
        self.assertEqual(launcher.format_duration(None), "unknown")


class StatusTests(unittest.TestCase):
    def test_running_with_successor(self):
        status = launcher.parse_status(
            "Welcome banner\nPIXCELL:PORT|18781\n"
            "PIXCELL:JOB|123|RUNNING|node042|7:59:12\n"
            "PIXCELL:NEXT|124|PENDING|(Dependency)|1-00:00:00\n")
        self.assertEqual(status.port, 18781)
        self.assertEqual((status.job.job_id, status.job.state, status.job.node), ("123", "RUNNING", "node042"))
        self.assertEqual(status.job.seconds_left, 28752)
        self.assertEqual(status.successor.state, "PENDING")
        self.assertEqual(status.successor.node, "")

    def test_no_job(self):
        status = launcher.parse_status("PIXCELL:PORT|18780\nPIXCELL:JOB||\nPIXCELL:NEXT||\n")
        self.assertIsNone(status.job)
        self.assertIsNone(status.successor)
        self.assertEqual(status.port, 18780)

    def test_stale_job_id_without_info_is_none(self):
        self.assertIsNone(launcher.parse_status("PIXCELL:JOB|55|\n").job)

    def test_squeue_error_state(self):
        status = launcher.parse_status("PIXCELL:JOB|55|ERR|squeue failed\n")
        self.assertEqual(status.job.state, "ERR")

    def test_first_node_of_list(self):
        status = launcher.parse_status("PIXCELL:JOB|9|RUNNING|a1,a2|10:00\n")
        self.assertEqual(status.job.node, "a1")


class SharedNodeTests(unittest.TestCase):
    def test_clients_release_action(self):
        status = launcher.parse_status(
            "PIXCELL:ACTION|join\nPIXCELL:PORT|18780\n"
            "PIXCELL:JOB|7|RUNNING|n1|1:00:00\nPIXCELL:NEXT||\n"
            "PIXCELL:CLIENTS|3\nPIXCELL:RELEASE|20261203-abc\n")
        self.assertEqual((status.action, status.clients, status.release), ("join", 3, "20261203-abc"))

    def test_missing_fields_default(self):
        status = launcher.parse_status("PIXCELL:JOB|7|RUNNING|n1|1:00:00\n")
        self.assertIsNone(status.clients)
        self.assertEqual((status.action, status.release), ("", ""))

    def test_bad_clients_value_ignored(self):
        self.assertIsNone(launcher.parse_status("PIXCELL:CLIENTS|many\n").clients)

    def test_describe_people(self):
        self.assertEqual(launcher.describe_people(None), "")
        self.assertEqual(launcher.describe_people(0), "")
        self.assertEqual(launcher.describe_people(1), "1 person connected")
        self.assertEqual(launcher.describe_people(4), "4 people connected")

    def test_client_ids_are_unique_and_safe(self):
        first, second = launcher.new_client_id(), launcher.new_client_id()
        self.assertNotEqual(first, second)
        self.assertRegex(first, r"^[A-Za-z0-9._-]+$")

    def test_defaults(self):
        self.assertEqual(launcher.DEFAULT_CONFIG["grace_minutes"], 30)
        self.assertGreater(launcher.DEFAULT_CONFIG["heartbeat_seconds"], 0)


class GrantAndUrlTests(unittest.TestCase):
    CODE = "A" * 43

    def test_grant_ignores_noise(self):
        self.assertEqual(launcher.parse_grant(f"INFO something\n{self.CODE}\n"), self.CODE)
        self.assertIsNone(launcher.parse_grant("nothing here\n"))

    def test_url(self):
        url = launcher.build_app_url(18780, self.CODE, "/stacks/1/cascade")
        self.assertEqual(
            url, f"http://127.0.0.1:18780/login#ssh={self.CODE}&next=%2Fstacks%2F1%2Fcascade")

    def test_url_rejects_open_redirects(self):
        self.assertTrue(launcher.build_app_url(1, self.CODE, "//evil.example").endswith("next=%2F"))


if __name__ == "__main__":
    unittest.main()

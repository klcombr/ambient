import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ambient.config import SystemConfig
from ambient.system import service_manager as service_module
from ambient.system.lock import InstanceLock
from ambient.system.service_manager import ServiceError, ServiceManager


class FakeRunner:
    """Small stand-in for systemctl/journalctl that keeps real state."""

    def __init__(self, enabled="disabled", active="inactive", fail_start=False):
        self.enabled = enabled
        self.active = active
        self.fail_start = fail_start
        self.calls = []
        self.pid = 4242 if active == "active" else 0

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        joined = " ".join(argv)
        if "daemon-reload" in joined:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "cat" in argv and "journalctl" not in argv:
            return subprocess.CompletedProcess(
                argv, 0, "[Service]\nExecStart=\"/usr/bin/python3\" \"/x/main.py\" run\n", ""
            )
        if "show" in argv:
            state = self.active
            main = str(self.pid) if state == "active" else "0"
            out = "\n".join([
                f"ActiveState={state}",
                f"SubState={'running' if state == 'active' else 'dead'}",
                f"MainPID={main}",
                "ExecMainStartTimestampMonotonic=0",
                f"MemoryCurrent={'52428800' if state == 'active' else '[not set]'}",
                "Result=success",
                f"UnitFileState={self.enabled}",
            ])
            return subprocess.CompletedProcess(argv, 0, out, "")
        if "is-enabled" in argv:
            return subprocess.CompletedProcess(argv, 0, f"{self.enabled}\n", "")
        if argv[-2:] == ["--user", "show-environment"] or "show-environment" in argv:
            return subprocess.CompletedProcess(argv, 0, "HYPRLAND_INSTANCE_SIGNATURE=abc\n", "")
        if "enable" in argv:
            self.enabled = "enabled"
            if "--now" in argv:
                self.active = "active"
                self.pid = 4242
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "disable" in argv:
            self.enabled = "disabled"
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "start" in argv:
            if self.fail_start:
                return subprocess.CompletedProcess(argv, 1, "", "Failed to start unit: boom")
            self.active = "active"
            self.pid = 4242
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "stop" in argv:
            self.active = "inactive"
            self.pid = 0
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "restart" in argv:
            if self.fail_start:
                return subprocess.CompletedProcess(argv, 1, "", "restart failed")
            self.active = "active"
            self.pid = 4242
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "journalctl" in argv:
            return subprocess.CompletedProcess(argv, 0, "started ok\nERROR: something broke\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")


class ServiceManagerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name) / "project"
        root.mkdir()
        (root / "main.py").write_text("print('x')\n")
        self.root = root
        self.config = SystemConfig()
        self.config.python_path = os.sys.executable
        config_home = Path(self.tmp.name) / "config"
        self.env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config_home)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.runner = FakeRunner()
        self.manager = ServiceManager(self.config, root=root, runner=self.runner)

    def test_unit_text_is_absolute_and_restarts_on_failure(self):
        text = self.manager.unit_text()
        self.assertIn(f"WorkingDirectory={self.root}", text)
        self.assertIn(str(self.root / "main.py"), text)
        self.assertIn("Restart=on-failure", text)
        self.assertIn("After=graphical-session.target", text)
        self.assertIn("WantedBy=graphical-session.target", text)

    def test_install_writes_and_verifies_with_systemd(self):
        path = self.manager.install()
        self.assertTrue(Path(path).is_file())
        self.assertIn("ExecStart=", Path(path).read_text())
        self.assertTrue(any("daemon-reload" in call for call in self.runner.calls))
        self.assertTrue(any("cat" in call for call in self.runner.calls))

    def test_invalid_root_is_rejected_before_touching_systemd(self):
        manager = ServiceManager(self.config, root=Path(self.tmp.name) / "missing", runner=self.runner)
        with self.assertRaises(ServiceError):
            manager.install()
        self.assertEqual(self.runner.calls, [])

    def test_enable_is_verified_by_systemd(self):
        status = self.manager.enable(start_now=True)
        self.assertEqual(status.startup_enabled, "enabled")
        self.assertTrue(status.running)
        self.assertEqual(status.pid, 4242)

    def test_enable_reports_when_systemd_disagrees(self):
        class Stubborn(FakeRunner):
            def __call__(self, argv, timeout):
                if "enable" in argv:
                    return subprocess.CompletedProcess(argv, 0, "", "")
                return super().__call__(argv, timeout)

        manager = ServiceManager(self.config, root=self.root, runner=Stubborn())
        with self.assertRaises(ServiceError) as ctx:
            manager.enable(start_now=False)
        self.assertIn("não confirmou", str(ctx.exception))

    def test_disable_never_deletes_files_and_verifies(self):
        self.manager.install()
        unit_file = Path(self.manager.unit_path)
        self.assertTrue(unit_file.is_file())
        status = self.manager.disable(stop_now=True)
        self.assertEqual(status.startup_enabled, "disabled")
        self.assertTrue(unit_file.is_file())     # disabling keeps the unit and all data

    def test_start_failure_surfaces_message(self):
        self.manager.install()
        self.runner.fail_start = True
        with self.assertRaises(ServiceError) as ctx:
            self.manager.start()
        self.assertIn("Failed to start", str(ctx.exception))

    def test_status_parses_memory_and_pid(self):
        self.runner.active = "active"
        self.runner.pid = 999
        self.runner.enabled = "enabled"
        status = self.manager.status(use_cache=False)
        self.assertEqual(status.pid, 999)
        self.assertEqual(status.memory_bytes, 52428800)
        self.assertEqual(status.startup_enabled, "enabled")
        self.assertTrue(status.running)

    def test_last_error_reads_journal(self):
        self.runner.active = "failed"
        status = self.manager.status(use_cache=False)
        self.assertIn("ERROR", status.last_error)

    def test_unsupported_environment_is_reported_not_raised(self):
        with mock.patch.object(service_module, "_systemd_user_available", return_value=(False, "sem systemd")):
            manager = ServiceManager(self.config, root=self.root, runner=self.runner)
            status = manager.status(use_cache=False)
            self.assertFalse(status.supported)
            self.assertEqual(status.detail, "sem systemd")
            with self.assertRaises(ServiceError):
                manager.install()

    def test_manage_false_blocks_install(self):
        self.config.manage = False
        with self.assertRaises(ServiceError):
            self.manager.install()

    def test_environment_hint_detects_imported_wayland(self):
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "abc"}):
            hint = self.manager.environment_hint()
        self.assertIn("já presente", hint)

    def test_status_uses_one_systemctl_call_and_caches_it(self):
        self.runner.active = "active"
        self.runner.enabled = "enabled"
        self.manager.status(use_cache=False)
        first = len(self.runner.calls)
        self.assertEqual(first, 1)                     # one `show`, no `is-enabled`
        self.manager.status()
        self.manager.status()
        self.assertEqual(len(self.runner.calls), first)  # cached across polls

    def test_environment_hint_is_cached(self):
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "abc"}):
            self.manager.environment_hint()
            calls = len(self.runner.calls)
            self.manager.environment_hint()
            self.assertEqual(len(self.runner.calls), calls)


class InstanceLockTest(unittest.TestCase):
    def test_second_instance_is_refused_and_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ambient.pid"
            first = InstanceLock(path)
            second = InstanceLock(path)
            ok, _ = first.acquire()
            self.assertTrue(ok)
            blocked, detail = second.acquire()
            self.assertFalse(blocked)
            self.assertIn("outra instância", detail)
            first.release()
            again, _ = second.acquire()
            self.assertTrue(again)
            second.release()


if __name__ == "__main__":
    unittest.main()

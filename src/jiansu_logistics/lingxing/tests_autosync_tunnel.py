from unittest.mock import patch

from django.test import SimpleTestCase

from . import autosync


class TunnelWatchTest(SimpleTestCase):
    def test_no_spawn_when_port_open(self) -> None:
        with patch.object(autosync, "_port_open", return_value=True), \
                patch.object(autosync.subprocess, "Popen") as popen:
            self.assertTrue(autosync.ensure_tunnel())
        popen.assert_not_called()

    def test_spawns_ssh_when_down(self) -> None:
        with patch.object(autosync, "_port_open", return_value=False), \
                patch.object(autosync, "_ssh_path", return_value="ssh.exe"), \
                patch.object(autosync.os.path, "exists", return_value=True), \
                patch.object(autosync, "_log"), \
                patch.object(autosync.subprocess, "Popen") as popen:
            self.assertTrue(autosync.ensure_tunnel())
        args = popen.call_args[0][0]
        self.assertIn("-D", args)
        self.assertIn("127.0.0.1:1080", args)
        self.assertIn("root@120.24.36.83", args)
        self.assertEqual(popen.call_args.kwargs["creationflags"], 0x08000000)

    def test_missing_ssh_or_key_returns_false(self) -> None:
        with patch.object(autosync, "_port_open", return_value=False), \
                patch.object(autosync, "_ssh_path", return_value=""), \
                patch.object(autosync, "_log"):
            self.assertFalse(autosync.ensure_tunnel())

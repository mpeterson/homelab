import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from platform_check import DRIVER, TOOLKIT, check_gpu, check_matrix, check_path, fetch, relevant


class PlatformTests(unittest.TestCase):
    def test_only_platform_diffs_trigger_upstream_checks(self):
        changes = {
            ".mise.toml": '+"aqua:casey/just" = "1.60.0"',
            "talos/talconfig.yaml": "+  installDisk: /dev/sda",
            "kubernetes/infra/tuppr/upgrades/talos.yaml": "+      timeout: 10m",
        }
        with patch("platform_check.subprocess.check_output",
                   side_effect=lambda cmd, **kwargs: changes.get(cmd[-1], "")):
            self.assertFalse(relevant("base"))
            for path, line in [
                (".mise.toml", '+"aqua:kubernetes/kubectl" = "1.35.12"'),
                ("talos/talconfig.yaml", "-talosVersion: v1.14.4"),
                ("talos/talconfig.yaml", "-          - siderolabs/nonfree-kmod-nvidia-lts"),
                ("kubernetes/infra/tuppr/upgrades/talos.yaml", "+    version: v1.14.9"),
            ]:
                with patch.dict(changes, {path: line}):
                    self.assertTrue(relevant("base"))

    @patch("platform_check.time.sleep")
    @patch("platform_check.urlopen")
    def test_upstream_unavailable_fails_closed(self, request, sleep):
        request.side_effect = HTTPError("https://example.org", 503, "Unavailable", {}, None)
        with self.assertRaisesRegex(RuntimeError, "Unavailable"):
            fetch("https://example.org")
        self.assertEqual(request.call_count, 3)

    def test_sequential_changes(self):
        base = {"talosVersion": "v1.14.4", "kubernetesVersion": "v1.35.3"}
        check_path(base, dict(base, kubernetesVersion="v1.35.12"))
        check_path(base, dict(base, kubernetesVersion="v1.36.0"))
        with self.assertRaisesRegex(ValueError, "advance one"):
            check_path(base, dict(base, kubernetesVersion="v1.37.0"))
        with self.assertRaisesRegex(ValueError, "separate PRs"):
            check_path(base, {"talosVersion": "v1.14.9", "kubernetesVersion": "v1.35.12"})

    def test_matrix_uses_target_column_and_checks_renovate_ceiling(self):
        matrix = "| Talos Version | 1.15 | 1.14 |\n| Kubernetes | 1.38, 1.37 | 1.37, 1.36 |"
        limit = "<1.38.0 <{{major}}.{{add minor 2}}.0"
        check_matrix(matrix, "1.14", "1.37", limit)
        with self.assertRaisesRegex(ValueError, "does not support"):
            check_matrix(matrix, "1.14", "1.38", limit)
        with self.assertRaisesRegex(ValueError, "allowedVersions"):
            check_matrix(matrix, "1.15", "1.37", limit)
        with self.assertRaisesRegex(ValueError, "support matrix"):
            check_matrix("", "1.14", "1.37", limit)

    def test_factory_pair_and_worker_override(self):
        config = {
            "nodes": [{"hostname": "talos-01"}, {"hostname": "talos-02"}],
            "worker": {"schematic": {"customization": {"systemExtensions": {
                "officialExtensions": [DRIVER, TOOLKIT],
            }}}},
        }
        extensions = [
            {"name": DRIVER, "ref": f"{DRIVER}:580.196.07-v1.14.9"},
            {"name": TOOLKIT, "ref": f"{TOOLKIT}:580.196.07-v1.19.1"},
        ]
        check_gpu(config, extensions)
        for invalid in (extensions[1:], [extensions[0], {"name": TOOLKIT, "ref": "toolkit:580.178.04"}],
                        [dict(ext, ref="image:620.70.10") for ext in extensions]):
            with self.assertRaises(ValueError):
                check_gpu(config, invalid)
        config["nodes"][1]["schematic"] = {"customization": {"systemExtensions": {
            "officialExtensions": [TOOLKIT],
        }}}
        with self.assertRaisesRegex(ValueError, "talos-02"):
            check_gpu(config, extensions)

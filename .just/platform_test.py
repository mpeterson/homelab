import unittest

from platform_check import DRIVER, TOOLKIT, check_gpu, check_matrix, check_path


class PlatformTests(unittest.TestCase):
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

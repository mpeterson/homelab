import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prepare.py"
SPEC = importlib.util.spec_from_file_location("prepare", SCRIPT)
prepare = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prepare)


def resource(kind, name, spec=None):
    api = ("apps/v1" if kind in {"DaemonSet", "Deployment"} else
           "rbac.authorization.k8s.io/v1" if kind.startswith("ClusterRole") else "v1")
    doc = {"apiVersion": api, "kind": kind, "metadata": {"name": name}}
    if not kind.startswith("ClusterRole"):
        doc["metadata"]["namespace"] = "kube-system"
    if spec is not None:
        doc["spec"] = spec
    return doc


class HoldTests(unittest.TestCase):
    def setUp(self):
        self.before = [
            resource("DaemonSet", name, {
                "updateStrategy": {"type": "RollingUpdate", "rollingUpdate": {"maxUnavailable": 2}},
                "template": {"metadata": {"annotations": {"roll": "unchanged"}},
                             "spec": {"containers": [{"name": name, "image": "old"}]}},
            }) for name in ("cilium", "cilium-envoy")
        ] + [resource("ConfigMap", "cilium-config")]
        self.after = copy.deepcopy(self.before)
        for doc in self.after[:2]:
            doc["spec"]["updateStrategy"] = {"type": "OnDelete"}

    def test_only_both_strategies_change(self):
        prepare.check_hold(self.before, self.after)

    def test_rejects_partial_hold_rolling_update_and_template_changes(self):
        for mutation in ("missing-envoy", "rollingUpdate", "template", "global"):
            with self.subTest(mutation=mutation):
                after = copy.deepcopy(self.after)
                if mutation == "missing-envoy":
                    after.pop(1)
                elif mutation == "rollingUpdate":
                    after[0]["spec"]["updateStrategy"]["rollingUpdate"] = {"maxUnavailable": 1}
                elif mutation == "template":
                    after[0]["spec"]["template"]["spec"]["containers"][0]["image"] = "new"
                else:
                    after[2]["data"] = {"changed": "true"}
                with self.assertRaises(prepare.PreparationError):
                    prepare.check_hold(self.before, after)


class PreflightTests(unittest.TestCase):
    def setUp(self):
        agent = {"repository": "quay.io/cilium/cilium", "tag": "v1.20.5",
                 "digest": "sha256:" + "a" * 64, "useDigest": True}
        envoy = {**agent, "repository": "quay.io/cilium/cilium-envoy", "tag": "v1.39.6"}
        self.defaults = {"image": agent, "envoy": {"image": envoy},
                         "preflight": {"image": agent, "envoy": {"image": envoy}}}
        agent_image, envoy_image = prepare.pinned_image(agent), prepare.pinned_image(envoy)
        self.docs = [
            resource("ServiceAccount", "cilium-pre-flight"),
            resource("ClusterRole", "cilium-pre-flight"),
            resource("ClusterRoleBinding", "cilium-pre-flight"),
            resource("DaemonSet", "cilium-pre-flight-check", {"template": {"spec": {
                "serviceAccountName": "cilium-pre-flight",
                "containers": [
                    {"name": "cilium-pre-flight-check", "image": agent_image},
                    {"name": "cilium-pre-flight-envoy", "image": envoy_image},
                ],
                "initContainers": [{"name": "clean-cilium-state", "image": agent_image,
                                    "command": ["/bin/echo"]}],
            }}}),
            resource("Deployment", "cilium-pre-flight-check", {"replicas": 1, "template": {"spec": {
                "serviceAccountName": "cilium-pre-flight",
                "containers": [{"name": "cnp-validator", "image": agent_image,
                                "args": ["cilium-dbg preflight validate-cnp;"]}],
            }}}),
        ]
        self.docs[2]["subjects"] = [
            {"kind": "ServiceAccount", "name": "cilium-pre-flight", "namespace": "kube-system"}
        ]
        self.docs[2]["roleRef"] = {
            "apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "cilium-pre-flight"
        }

    def test_exact_shape_and_images(self):
        prepare.check_preflight(self.docs, self.defaults)
        del self.docs[4]["spec"]["replicas"]
        prepare.check_preflight(self.docs, self.defaults)

    def test_rejects_global_resources_missing_envoy_wrong_digest_and_duplicates(self):
        for mutation in ("extra", "missing-envoy", "digest", "duplicate", "cleanup", "validator"):
            with self.subTest(mutation=mutation):
                docs = copy.deepcopy(self.docs)
                pod = docs[3]["spec"]["template"]["spec"]
                if mutation == "extra":
                    docs.append(resource("ConfigMap", "cilium-config"))
                elif mutation == "missing-envoy":
                    pod["containers"].pop()
                elif mutation == "digest":
                    pod["containers"][1]["image"] = "quay.io/cilium/cilium-envoy:wrong"
                elif mutation == "duplicate":
                    docs.append(copy.deepcopy(docs[0]))
                elif mutation == "cleanup":
                    pod["initContainers"][0]["command"] = ["cilium-dbg"]
                else:
                    docs[4]["spec"]["template"]["spec"]["containers"][0]["args"] = ["sleep 1h"]
                with self.assertRaises(prepare.PreparationError):
                    prepare.check_preflight(docs, self.defaults)


class OutputTests(unittest.TestCase):
    def test_private_new_output_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as parent:
            path = Path(parent).resolve() / "render"
            prepare.private_output(path)
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
            with self.assertRaises(prepare.PreparationError):
                prepare.private_output(path)

    def test_rejects_public_parent_relative_path_and_symlink(self):
        with tempfile.TemporaryDirectory() as parent:
            parent = Path(parent).resolve()
            parent.chmod(0o755)
            with self.assertRaises(prepare.PreparationError):
                prepare.private_output(parent / "render")
            parent.chmod(0o700)
            (parent / "link").symlink_to(parent, target_is_directory=True)
            for path in (Path("render"), parent / "link" / "render"):
                with self.assertRaises(prepare.PreparationError):
                    prepare.private_output(path)

    def test_rejects_git_checkout(self):
        with tempfile.TemporaryDirectory() as parent:
            parent = Path(parent).resolve()
            (parent / ".git").write_text("gitdir: unused")
            with self.assertRaises(prepare.PreparationError):
                prepare.private_output(parent / "render")


class NormalizationTests(unittest.TestCase):
    def test_hold_preserves_kubernetes_octal_modes_and_empty_annotations(self):
        with tempfile.TemporaryDirectory() as parent:
            parent = Path(parent).resolve()
            chart = parent / "cilium.tgz"
            chart.write_bytes(b"local fixture")
            image = {"repository": "quay.io/cilium/cilium", "tag": "v1.19.9",
                     "digest": "sha256:" + "a" * 64, "useDigest": True}
            defaults = {"image": image, "envoy": {"image": image}}
            raw = "\n---\n".join(
                f"""apiVersion: apps/v1
kind: DaemonSet
metadata:
  name: {name}
  namespace: kube-system
  annotations:
spec:
  updateStrategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 2
  template:
    spec:
      containers:
        - name: {name}
          image: {prepare.pinned_image(image)}
      volumes:
        - name: config
          configMap:
            name: cilium-config
            defaultMode: 0400
""" for name in ("cilium", "cilium-envoy"))
            actual_run = prepare.run

            def local_helm(command, scratch, input_text=None):
                if command[:3] == ["helm", "show", "chart"]:
                    return '{"name":"cilium","version":"1.19.9"}'
                if command[:3] == ["helm", "show", "values"]:
                    return json.dumps(defaults)
                if command[:2] == ["helm", "template"]:
                    return raw
                return actual_run(command, scratch, input_text)

            with patch.object(prepare, "run", side_effect=local_helm):
                prepare.prepare("hold", chart, parent / "output")
            self.assertTrue((parent / "output" / "summary.json").is_file())


if __name__ == "__main__":
    unittest.main()

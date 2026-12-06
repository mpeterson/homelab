"""Offline Cilium chart preparation; no Kubernetes client or network operations."""

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


CILIUM_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = CILIUM_DIR.parents[2]
KUBE_VERSION = "1.35.3"
PREFLIGHT_FLAGS = {
    "preflight.enabled": "true",
    "preflight.validateCNPs": "true",
    "agent": "false",
    "operator.enabled": "false",
    "envoy.enabled": "true",
    "hubble.enabled": "false",
    "hubble.relay.enabled": "false",
    "hubble.ui.enabled": "false",
    "hubble.tls.auto.enabled": "false",
    "ingressController.enabled": "false",
    "gatewayAPI.enabled": "false",
    "dashboards.enabled": "false",
    "operator.dashboards.enabled": "false",
    "prometheus.enabled": "false",
}


class PreparationError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise PreparationError(message)


def run(command, scratch, input_text=None):
    # Tool errors can include rendered certificate material; retain them privately.
    with (scratch / "tool-errors.log").open("a") as errors:
        result = subprocess.run(
            command, input=input_text, text=True, stdout=subprocess.PIPE,
            stderr=errors, check=False,
        )
    require(result.returncode == 0,
            f"{command[0]} failed; inspect private tool-errors.log")
    return result.stdout


def documents(text, scratch):
    return [
        doc for doc in json.loads(run(
            ["yq", "eval-all", "-o=json", "-I=0", "[.]", "-"], scratch, text
        )) if doc is not None
    ]


def identity(doc):
    metadata = doc.get("metadata", {})
    return (doc.get("apiVersion"), doc.get("kind"),
            metadata.get("namespace", ""), metadata.get("name"))


def index(docs):
    result = {identity(doc): doc for doc in docs}
    require(len(result) == len(docs), "Duplicate resource identities")
    return result


def pinned_image(config):
    require(config.get("useDigest") is True and not config.get("override"),
            "Chart image must use its default digest, without override")
    digest = config.get("digest", "")
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is not None,
            "Chart image digest is missing or invalid")
    return f"{config['repository']}:{config['tag']}@{digest}"


def check_hold(before, after):
    original, held = index(before), index(after)
    require(original.keys() == held.keys(), "Hold changed the resource inventory")
    found = set()
    for key, doc in held.items():
        expected = copy.deepcopy(original[key])
        if key[1] == "DaemonSet" and key[3] in {"cilium", "cilium-envoy"}:
            require(key[0] == "apps/v1" and key[2] == "kube-system",
                    "Unexpected Cilium DaemonSet API or namespace")
            expected["spec"]["updateStrategy"] = {"type": "OnDelete"}
            found.add(key[3])
        require(doc == expected,
                "Hold must change ONLY the two DaemonSet updateStrategy fields")
    require(found == {"cilium", "cilium-envoy"}, "Both production DaemonSets are required")


def check_preflight(docs, defaults):
    expected = {
        ("v1", "ServiceAccount", "kube-system", "cilium-pre-flight"),
        ("rbac.authorization.k8s.io/v1", "ClusterRole", "", "cilium-pre-flight"),
        ("rbac.authorization.k8s.io/v1", "ClusterRoleBinding", "", "cilium-pre-flight"),
        ("apps/v1", "DaemonSet", "kube-system", "cilium-pre-flight-check"),
        ("apps/v1", "Deployment", "kube-system", "cilium-pre-flight-check"),
    }
    resources = index(docs)
    require(resources.keys() == expected, "Preflight must contain exactly the five allowlisted resources")
    agent = pinned_image(defaults["image"])
    envoy = pinned_image(defaults["envoy"]["image"])
    require(pinned_image(defaults["preflight"]["image"]) == agent,
            "Preflight agent does not match the target agent")
    require(pinned_image(defaults["preflight"]["envoy"]["image"]) == envoy,
            "Preflight Envoy does not match the target Envoy")
    for doc in docs:
        if doc["kind"] not in {"DaemonSet", "Deployment"}:
            continue
        spec = doc["spec"]["template"]["spec"]
        require(spec.get("serviceAccountName") == "cilium-pre-flight",
                "Unexpected preflight service account")
        containers = spec["containers"]
        actual = {container["name"]: container["image"] for container in containers}
        wanted = ({"cilium-pre-flight-check": agent, "cilium-pre-flight-envoy": envoy}
                  if doc["kind"] == "DaemonSet" else {"cnp-validator": agent})
        require(actual == wanted and len(containers) == len(wanted),
                "Missing, extra, or mismatched preflight containers")
        init = spec.get("initContainers", [])
        if doc["kind"] == "DaemonSet":
            require(len(init) == 1 and init[0]["name"] == "clean-cilium-state"
                    and init[0]["image"] == agent and init[0]["command"] == ["/bin/echo"],
                    "Preflight init container must not clean production Cilium state")
        else:
            require(not init and doc["spec"].get("replicas", 1) == 1,
                    "Expected one policy validator, without init containers")
            require("cilium-dbg preflight validate-cnp;" in containers[0]["args"][-1],
                    "CNP validation is missing")
    binding = resources[("rbac.authorization.k8s.io/v1", "ClusterRoleBinding", "", "cilium-pre-flight")]
    require(binding["subjects"] == [
        {"kind": "ServiceAccount", "name": "cilium-pre-flight", "namespace": "kube-system"}
    ] and binding["roleRef"] == {
        "apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "cilium-pre-flight"
    }, "Unexpected preflight RBAC binding")


def private_output(path):
    require(path.is_absolute(), "Output must be an explicit absolute path")
    require(path == path.resolve(), "Output path must not traverse symlinks")
    require(not path.exists(), "Output must be a NEW directory; existing outputs are never overwritten")
    parent = path.parent
    require(parent.is_dir() and parent.stat().st_uid == os.getuid()
            and stat.S_IMODE(parent.stat().st_mode) == 0o700,
            "Output parent must be owned by you with mode 0700")
    require(not path.is_relative_to(REPO_ROOT)
            and not any((ancestor / ".git").exists() for ancestor in path.parents),
            "Render output must be outside all Git checkouts")
    path.mkdir(mode=0o700)


def prepare(mode, chart, scratch):
    os.umask(0o077)
    require(chart.is_file() and chart.suffix == ".tgz", "Supply a local Cilium .tgz chart archive")
    private_output(scratch)
    metadata = documents(run(["helm", "show", "chart", str(chart)], scratch), scratch)[0]
    version = metadata.get("version", "")
    require(metadata.get("name") == "cilium"
            and version in {"1.19.9", "1.19.11"},
            "Only Cilium 1.19.9 and the 1.19.11 patch candidate are supported")
    defaults = documents(run(["helm", "show", "values", str(chart)], scratch), scratch)[0]
    require(defaults["image"]["tag"] == f"v{version}", "Agent tag does not match chart version")
    agent, envoy = pinned_image(defaults["image"]), pinned_image(defaults["envoy"]["image"])
    command = [
        "helm", "template", "cilium", str(chart), "--namespace", "kube-system",
        "--kube-version", KUBE_VERSION,
        "--api-versions", "gateway.networking.k8s.io/v1/GatewayClass",
        "-f", str(CILIUM_DIR / "values.yaml"),
    ]
    if mode == "preflight":
        for name, value in PREFLIGHT_FLAGS.items():
            command.extend(["--set", f"{name}={value}"])
    rendered = run(command, scratch)
    baseline = documents(rendered, scratch)
    if mode == "hold":
        (scratch / "chart.yaml").write_text(rendered)
        kustomization = {
            "apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization",
            "resources": ["chart.yaml"],
        }
        (scratch / "kustomization.yaml").write_text(json.dumps(kustomization))
        # Normalize YAML using Kubernetes semantics before comparing either build.
        normalized = run(["kustomize", "build", str(scratch)], scratch)
        (scratch / "baseline.yaml").write_text(normalized)
        baseline = documents(normalized, scratch)
        patches = [
            {"target": {"group": "apps", "version": "v1", "kind": "DaemonSet", "name": name},
             "patch": json.dumps({
                 "apiVersion": "apps/v1", "kind": "DaemonSet", "metadata": {"name": name},
                 "spec": {"updateStrategy": {"type": "OnDelete", "rollingUpdate": None}},
             })}
            for name in ("cilium", "cilium-envoy")
        ]
        kustomization["patches"] = patches
        (scratch / "kustomization.yaml").write_text(json.dumps(kustomization))
        rendered = run(["kustomize", "build", str(scratch)], scratch)
        result = documents(rendered, scratch)
        check_hold(baseline, result)
        for name, image in (("cilium", agent), ("cilium-envoy", envoy)):
            ds = index(result)[("apps/v1", "DaemonSet", "kube-system", name)]
            require(ds["spec"]["template"]["spec"]["containers"][0]["image"] == image,
                    "Hold image differs from target chart defaults")
    else:
        result = baseline
        check_preflight(result, defaults)
    (scratch / f"{mode}.yaml").write_text(rendered)
    summary = {
        "preparationOnly": True, "mode": mode, "chartVersion": version,
        "chartSHA256": hashlib.sha256(chart.read_bytes()).hexdigest(),
        "valuesSHA256": hashlib.sha256((CILIUM_DIR / "values.yaml").read_bytes()).hexdigest(),
        "kubeVersion": KUBE_VERSION, "agentImage": agent, "envoyImage": envoy,
        "resources": [list(identity(doc)) for doc in result],
    }
    (scratch / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"Verified offline {mode} for Cilium {version}; private output: {scratch}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("hold", "preflight"))
    parser.add_argument("chart", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        prepare(args.mode, args.chart.resolve(), args.output)
    except (PreparationError, OSError, KeyError, ValueError) as error:
        # Do not print parser/tool exception contents: they may contain raw YAML.
        message = str(error) if isinstance(error, PreparationError) else type(error).__name__
        print(f"Preparation failed: {message}. Output is NOT approved for use.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

import json
import os
import re
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from platform_gpu import GPU_DIR, check_operator


DRIVER = "siderolabs/nonfree-kmod-nvidia-lts"
TOOLKIT = "siderolabs/nvidia-container-toolkit-lts"


def fetch(url):
    for attempt in range(3):
        try:
            with urlopen(url, timeout=20) as response:
                return response.read().decode("utf-8")
        except (URLError, TimeoutError) as error:
            if attempt == 2 or (isinstance(error, HTTPError) and error.code < 500
                                and error.code not in (408, 429)):
                raise RuntimeError(f"Cannot verify {url}: {error}") from error
            time.sleep(2 ** attempt)


def relevant(base):
    patterns = {
        ".mise.toml": r"aqua:(siderolabs/talos|kubernetes/kubectl)",
        "talos/talconfig.yaml": r"^\s*(talosVersion|kubernetesVersion|schematic):|nvidia|talos-0[12]",
        "kubernetes/infra/tuppr/upgrades/talos.yaml": r"^\s*version:",
        "kubernetes/infra/tuppr/upgrades/kubernetes.yaml": r"^\s*version:",
        "renovate.json5": r"allowedVersions:.*\{\{major\}\}|siderolabs/kubelet|kubernetes/kubectl",
        ".just/platform_check.py": ".",
        ".just/platform_gpu.py": ".",
        ".just/platform_test.py": ".",
        GPU_DIR: ".",
    }
    for path, pattern in patterns.items():
        diff = subprocess.check_output(
            ["git", "diff", "--no-ext-diff", "-U0", base, "--", path], text=True
        )
        for line in diff.splitlines():
            if line.startswith(("+", "-")) and re.search(pattern, line[1:]):
                return True
    return False


def minor(version):
    match = re.fullmatch(r"v(\d+\.\d+)\.\d+", version)
    if not match:
        raise ValueError(f"Expected a stable vX.Y.Z platform version, got {version}")
    return match[1]


def check_path(base, target):
    keys = ("talosVersion", "kubernetesVersion")
    if all(base[key] != target[key] for key in keys):
        raise ValueError("Upgrade Talos and Kubernetes in separate PRs")
    for key in keys:
        old, new = base[key], target[key]
        major, start = map(int, minor(old).split("."))
        candidate, end = map(int, minor(new).split("."))
        if candidate != major or end not in (start, start + 1):
            raise ValueError(f"{key}: {old} -> {new} must stay on this minor or advance one")


def check_matrix(matrix, talos, kubernetes, limit):
    def row(label):
        matches = [line for line in matrix.splitlines() if line.startswith(f"| {label} |")]
        if len(matches) != 1:
            raise ValueError(f"Expected one {label} row in the Talos support matrix")
        return [cell.strip() for cell in matches[0].strip("| ").split("|")[1:]]

    versions = row("Talos Version")
    if talos not in versions:
        raise ValueError(f"Missing Talos {talos} in the support matrix")
    supported = row("Kubernetes")[versions.index(talos)]
    minors = [item.strip() for item in supported.split(",")]
    if kubernetes not in minors:
        raise ValueError(f"Talos {talos} does not support Kubernetes {kubernetes}: {minors}")
    major, highest = max(tuple(map(int, item.split("."))) for item in minors)
    expected = f"<{major}.{highest + 1}.0 " + "<{{major}}.{{add minor 2}}.0"
    if limit != expected:
        raise ValueError(f"Set Kubernetes allowedVersions in renovate.json5 to {expected}")


def check_gpu(config, extensions):
    for host in ("talos-01", "talos-02"):
        node, = [node for node in config["nodes"] if node["hostname"] == host]
        schematic = node.get("schematic", config["worker"]["schematic"])
        names = schematic["customization"]["systemExtensions"]["officialExtensions"]
        if not {DRIVER, TOOLKIT}.issubset(names):
            raise ValueError(f"{host} requires both NVIDIA LTS extensions")
    builds = []
    for name in (DRIVER, TOOLKIT):
        refs = [ext["ref"] for ext in extensions if ext["name"] == name]
        if len(refs) != 1:
            raise ValueError(f"Expected one Factory extension for {name}, got {refs}")
        builds.append(refs[0].split(":")[-1].split("-")[0])
    if builds[0] != builds[1] or not re.fullmatch(r"580\.\d+\.\d+", builds[0]):
        raise ValueError(f"Expected matching R580 driver and toolkit, got {builds}")
    print(f"NVIDIA driver and toolkit: {builds[0]}")
    return builds[0]


def main():
    base = json.load(sys.stdin)
    target = json.loads(subprocess.check_output(["yq", "-o=json", ".", "talos/talconfig.yaml"]))
    check_path(base, target)
    talos = minor(target["talosVersion"])
    kubernetes = minor(target["kubernetesVersion"])
    rules = json.loads(subprocess.check_output(["json5", "renovate.json5"]))["packageRules"]
    deps = {"aqua:kubernetes/kubectl", "ghcr.io/siderolabs/kubelet"}
    limits = [rule["allowedVersions"] for rule in rules
              if "allowedVersions" in rule and set(rule.get("matchDepNames", [])) == deps]
    if len(limits) != 1:
        raise ValueError("Expected one shared Kubernetes allowedVersions rule in renovate.json5")
    matrix = fetch(f"https://docs.siderolabs.com/talos/v{talos}/getting-started/support-matrix.md")
    check_matrix(matrix, talos, kubernetes, limits[0])
    print(f"Talos {talos} supports Kubernetes {kubernetes}")
    extensions = fetch(f"https://factory.talos.dev/version/{target['talosVersion']}/extensions/official")
    driver = check_gpu(target, json.loads(extensions))
    check_operator(os.environ.get("PLATFORM_BASE", "origin/main"), base["kubernetesVersion"],
                   target["kubernetesVersion"], driver, fetch)


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["--relevant"]:
            print(str(relevant(sys.argv[2])).lower())
        else:
            main()
    except (ValueError, KeyError, IndexError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(f"Platform compatibility check failed: {error}")

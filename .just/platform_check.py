import json
import re
import subprocess
import sys


DRIVER = "siderolabs/nonfree-kmod-nvidia-lts"
TOOLKIT = "siderolabs/nvidia-container-toolkit-lts"


def fetch(url):
    return subprocess.check_output(
        ["curl", "-fsSL", "--retry", "2", "--max-time", "20", url], text=True
    )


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
    check_gpu(target, json.loads(extensions))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, IndexError, subprocess.CalledProcessError) as error:
        sys.exit(f"Platform compatibility check failed: {error}")

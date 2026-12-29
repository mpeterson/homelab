import json
import re
import shutil
import subprocess
import tempfile
from html.parser import HTMLParser
from pathlib import Path


GPU_DIR = "kubernetes/infra/nvidia-device-plugin"
COMPONENTS = {
    "devicePlugin": "NVIDIA Device Plugin for Kubernetes",
    "gfd": "NVIDIA GPU Feature Discovery for Kubernetes",
    "dcgmExporter": "DCGM Exporter",
    "validator": "Validator for NVIDIA GPU Operator",
}


class SupportTables(HTMLParser):
    """NVIDIA shares component cells across releases using colspan."""

    def __init__(self):
        super().__init__()
        self.tables = []
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tables.append([])
        elif tag == "tr":
            self.tables[-1].append([])
        elif tag in ("td", "th"):
            self.cell = []
            self.span = int(dict(attrs).get("colspan", 1))

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.extend(data.split())

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.tables[-1][-1].extend([" ".join(self.cell)] * self.span)
            self.cell = None


def check_support(html, version, kubernetes, driver, spec):
    parser = SupportTables()
    parser.feed(html)
    tables = parser.tables
    matrix = [t for t in tables if t and t[0][:2] == ["Component", "GPU Operator Version"]]
    if len(matrix) != 1 or len(matrix[0]) < 2 or version not in matrix[0][1]:
        raise ValueError(f"Missing NVIDIA component matrix for {version}")
    column = matrix[0][1].index(version) + 1
    versions = {row[0]: row[column] for row in matrix[0][2:]}
    if driver not in versions["NVIDIA GPU Driver"].split():
        raise ValueError(f"NVIDIA does not list driver {driver} for {version}")
    if not any(row[1:2] == ["Pascal"] for t in tables
               if t and t[0][:2] == ["Product", "Architecture"] for row in t):
        raise ValueError("Pascal not listed in NVIDIA platform matrix")
    for key, name in COMPONENTS.items():
        actual = spec[key]["version"].removeprefix("v").removesuffix("-distroless")
        if actual != versions[name].removeprefix("v"):
            raise ValueError(f"{name}: rendered {actual}, NVIDIA lists {versions[name]}")

    target = tuple(map(int, kubernetes.lstrip("v").split(".")[:2]))
    for table in tables:
        if not table or table[0][:1] != ["Operating System"] or not table[0][1].startswith("Kubernetes"):
            continue
        for row in table[1:]:
            match = re.fullmatch(r"(\d+)\.(\d+)\s*[-–—]\s*(\d+)\.(\d+)", row[1])
            if match:
                a, b, c, d = map(int, match.groups())
                if (a, b) <= target <= (c, d):
                    print(f"GPU Operator {version}: Kubernetes {row[1]}, R580 and bundled versions listed")
                    print("Pascal listed; Talos/P2000 not certified by this check. Verify live GPU workloads.")
                    return
        break
    raise ValueError(f"Kubernetes {kubernetes} not found in NVIDIA's platform range")


def render(directory, kubernetes):
    manifests = subprocess.check_output([
        "kustomize", "build", "--enable-helm", "--helm-kube-version", kubernetes.lstrip("v"),
        str(directory),
    ])
    docs = json.loads(subprocess.check_output(["yq", "ea", "-o=json", "[.]", "-"], input=manifests))
    return {(doc["kind"], doc["metadata"]["name"]): doc for doc in docs}


def check_policy(resources):
    spec = resources["ClusterPolicy", "cluster-policy"]["spec"]
    if spec["driver"]["enabled"] is not False or spec["toolkit"]["enabled"] is not False:
        raise ValueError("Talos must own the NVIDIA driver and toolkit")
    if spec["hostPaths"]["driverInstallDir"] != "/usr/local":
        raise ValueError("Expected Talos NVIDIA driver path /usr/local")
    if (spec["operator"]["runtimeClass"] != "nvidia"
            or resources["RuntimeClass", "nvidia"]["handler"] != "nvidia"):
        raise ValueError("Expected the NVIDIA runtime class and handler")
    for key in ("devicePlugin", "gfd", "dcgmExporter"):
        if spec[key]["enabled"] is not True:
            raise ValueError(f"Expected {key} to be enabled")
    config = spec["devicePlugin"]["config"]
    data = resources["ConfigMap", config["name"]]["data"][config["default"]]
    sharing = json.loads(subprocess.check_output(
        ["yq", "-o=json", ".sharing.timeSlicing.resources", "-"], input=data.encode()
    ))
    if sharing != [{"name": "nvidia.com/gpu", "replicas": 8}]:
        raise ValueError("Expected eight time-sliced nvidia.com/gpu replicas")
    print("Talos driver/toolkit, /usr/local, external NFD, NVIDIA runtime, 8 GPU slots per worker")
    return spec


def review_changes(before, after):
    def content(resource):
        return {k: v for k, v in resource.items() if k != "metadata"}

    changes = []
    for key in sorted(before.keys() | after.keys()):
        if key[0] not in ("CustomResourceDefinition", "Role", "ClusterRole", "RoleBinding", "ClusterRoleBinding"):
            continue
        if content(before.get(key, {})) != content(after.get(key, {})):
            changes.append("/".join(key))
    return changes


def check_operator(base, previous, target, driver, fetch):
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp) / "target"
        shutil.copytree(GPU_DIR, directory, ignore=shutil.ignore_patterns("charts"))
        chart = json.loads(subprocess.check_output([
            "yq", "-o=json", '.helmCharts[] | select(.name == "gpu-operator")',
            directory / "kustomization.yaml",
        ]))
        version = chart["version"]
        if not re.fullmatch(r"v\d+\.\d+\.\d+", version):
            raise ValueError(f"Invalid GPU Operator version: {version}")
        values = json.loads(subprocess.check_output(["yq", "-o=json", ".", directory / "values.yaml"]))
        if chart["valuesFile"] != "values.yaml" or values["nfd"]["enabled"] is not False:
            raise ValueError("GPU Operator must not install a second NFD")
        after = render(directory, target)
        if any("node-feature-discovery" in name for _, name in after):
            raise ValueError("GPU Operator rendered bundled NFD resources")
        archive = subprocess.check_output(["git", "archive", base, GPU_DIR])
        subprocess.run(["tar", "-xf", "-", "-C", tmp], input=archive, check=True)
        before = render(Path(tmp) / GPU_DIR, previous)
    changes = review_changes(before, after)
    print("Review CRD/RBAC changes: " + ", ".join(changes) if changes else "No CRD/RBAC spec changes")
    spec = check_policy(after)
    containers = after["Deployment", "gpu-operator"]["spec"]["template"]["spec"]["containers"]
    if not any(c["image"].split("@")[0] == f"nvcr.io/nvidia/gpu-operator:{version}" for c in containers):
        raise ValueError(f"Rendered GPU Operator image does not match {version}")
    series = version[1:].rsplit(".", 1)[0]
    url = f"https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/{series}/platform-support.html"
    check_support(fetch(url), version, target, driver, spec)

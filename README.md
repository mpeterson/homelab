# 🏠 Homelab

[![Talos](https://img.shields.io/endpoint?url=https%3A%2F%2Fstats-k8s.peterson.com.ar%2Ftalos_version&style=for-the-badge&logo=talos&logoColor=white&color=orange&label=talos)](https://talos.dev)
[![Kubernetes](https://img.shields.io/endpoint?url=https%3A%2F%2Fstats-k8s.peterson.com.ar%2Fkubernetes_version&style=for-the-badge&logo=kubernetes&logoColor=white&color=blue&label=k8s)](https://kubernetes.io)

[![Age](https://stats-k8s.peterson.com.ar/cluster_age_days?format=badge)](https://github.com/kashalls/kromgo/)
[![Nodes](https://stats-k8s.peterson.com.ar/cluster_node_count?format=badge)](https://github.com/kashalls/kromgo/)
[![Pods](https://stats-k8s.peterson.com.ar/cluster_pod_count?format=badge)](https://github.com/kashalls/kromgo/)
[![CPU](https://stats-k8s.peterson.com.ar/cluster_cpu_usage?format=badge)](https://github.com/kashalls/kromgo/)
[![Memory](https://stats-k8s.peterson.com.ar/cluster_memory_usage?format=badge)](https://github.com/kashalls/kromgo/)
[![Alerts](https://stats-k8s.peterson.com.ar/cluster_alert_count?format=badge)](https://github.com/kashalls/kromgo/)

---

[![License](https://img.shields.io/github/license/mpeterson/homelab?style=flat-square)](LICENSE)
[![Last Commit](https://img.shields.io/github/last-commit/mpeterson/homelab?style=flat-square)](https://github.com/mpeterson/homelab/commits/main)
[![Stars](https://img.shields.io/github/stars/mpeterson/homelab?style=flat-square)](https://github.com/mpeterson/homelab/stargazers)

Kubernetes-based homelab running on bare-metal, managed entirely through GitOps. Infrastructure is declarative, reproducible, and version-controlled.

## Tech Stack

| Component | Technology |
| --- | --- |
| OS | [Talos Linux](https://www.talos.dev/) |
| GitOps | [ArgoCD](https://argo-cd.readthedocs.io/) |
| CNI | [Cilium](https://cilium.io/) (BGP, Gateway API) |
| Storage | [democratic-csi](https://github.com/democratic-csi/democratic-csi) (NFS, iSCSI, ZFS) |
| Secrets | [SOPS](https://github.com/getsops/sops) + [Age](https://github.com/FiloSottile/age) ([KSOPS](https://github.com/viaduct-ai/kustomize-sops)) |
| Backup | [Velero](https://velero.io/) (Backblaze B2) |
| Monitoring | [Prometheus](https://prometheus.io/) + [Alertmanager](https://prometheus.io/docs/alerting/latest/alertmanager/) |
| TLS | [cert-manager](https://cert-manager.io/) |
| VPN | [Tailscale](https://tailscale.com/) |
| Automation | [Ansible](https://www.ansible.com/) + [Just](https://just.systems/) + [GitHub Actions](https://github.com/features/actions) + [Renovate](https://www.mend.io/renovate/) |
| GPU | NVIDIA (device plugin + RuntimeClass) |

## Renovate reviews

Start with [manual reviews](https://github.com/mpeterson/homelab/pulls?q=is%3Aopen+is%3Apr+draft%3Afalse+label%3Amanual-review+-label%3Ado-not-merge).
Check [blocked upgrades](https://github.com/mpeterson/homelab/pulls?q=is%3Aopen+is%3Apr+label%3Ado-not-merge)
and [failed checks on automatic updates](https://github.com/mpeterson/homelab/pulls?q=is%3Aopen+is%3Apr+author%3Aapp%2Frenovate+-label%3Amanual-review+status%3Afailure)
separately. All major upgrades still open for review. The [Dependency Dashboard](https://github.com/mpeterson/homelab/issues/7)
lists outstanding updates, including PRs with stale labels.

- `just validate versions` checks Tuppr, CLI and bootstrap pins. It compares upgrades with
  `origin/main` (CI uses the PR base SHA), rejects combined or skipped minor upgrades,
  and requires both the [Talos support matrix](https://docs.siderolabs.com/talos/latest/getting-started/support-matrix/)
  and [Factory](https://factory.talos.dev/) to confirm compatibility with the P2000 workers' R580 pair.
- Renovate offers Kubernetes patches and at most the next minor, capped by Talos.
  When a Talos minor changes the supported range, update the first Kubernetes
  `allowedVersions` bound in `renovate.json5` to exclude the first unsupported minor.
  Keep the dynamic second bound and review each rollout separately.
- CI runs the online checks for platform pin, GPU schematic, GPU Operator and compatibility rule changes.
  It compares rendered components and the Factory driver with the exact release in
  [NVIDIA's matrix](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/platform-support.html),
  checks the Kubernetes range and Pascal listing, and flags CRD and RBAC changes.
  These checks do not certify Talos or the Quadro P2000. Verify GPU workloads after rollout.
  On same-repository PRs with write permission it updates one **Platform compatibility**
  comment with the verdict and revision. Forks get the check without a comment.
- `just validate probe` runs the pinned BusyBox image with Docker and a temporary filesystem, not live iSCSI storage.

## Repository Structure

```text
📂 ansible/          # Ansible playbooks and roles for node provisioning
📂 docs/             # Documentation
📂 kubernetes/
├── 📂 apps/         # Application workloads
├── 📂 bootstrap/    # Cluster bootstrap (ArgoCD)
└── 📂 infra/        # Infrastructure services
```

## Getting Started

List all available commands:

```sh
just
```

### Ansible inventory

Operational inventories are intentionally excluded from this public repository.
Use `ansible/sample_inventory/` as a template, or keep the real inventory in a
private sibling repository. The Ansible Just recipes default to
`../homelab-private/ansible/inventories`:

```sh
just ansible install
just ansible inventory
just ansible nas
just ansible dns
```

Pass Ansible options after the recipe, or override the inventory path when
needed:

```sh
just ansible nas --check --diff
just ansible dns --check --diff
ANSIBLE_INVENTORY=/path/to/inventory just ansible nas
just ansible playbook bind9/setup.yaml
```

Keep credentials encrypted with SOPS even when the inventory repository is
private. The Age private key must remain outside Git.

The BIND playbook forwards public `.il` lookups to unfiltered Quad9 over
port 53 while Bezeq authoritative servers are unreachable from the LAN.
Other domains use normal recursion, and local zones are unchanged.
On existing resolvers, apply just the forwarding rule with
`just ansible dns --tags bind9_il_forwarding`.

### Proxmox nginx certificate renewal

PVE renews the certificate. On nodes with `proxmox_webui_https_port.enable`,
`pve-nginx-cert.timer` compares the leaf certificate on local port 443 with
`/etc/pve/local/pveproxy-ssl.pem` daily at local midnight. A missed run
catches up when the timer starts. A mismatch triggers a date check,
`nginx -t` and one graceful reload, not a restart. The check does not
detect revocation or chain-only changes.

For an existing nginx node, set `host` to its inventory name. Preview the
four certificate tasks, then deploy one node at a time:

```sh
just ansible playbook proxmox_pve/setup.yaml --tags pve_nginx_cert --limit "$host" --list-tasks
just ansible playbook proxmox_pve/setup.yaml --tags pve_nginx_cert --limit "$host"
```

On that node as root, check the timer and compare the SHA-256 fingerprints
before moving on. Starting the service can trigger a reload.

```sh
systemctl list-timers pve-nginx-cert.timer
systemctl start pve-nginx-cert.service
journalctl -u pve-nginx-cert.service -n 30
openssl s_client -connect 127.0.0.1:443 -servername "$(hostname -f)" </dev/null |
  openssl x509 -noout -fingerprint -sha256
openssl x509 -in /etc/pve/local/pveproxy-ssl.pem -noout -fingerprint -sha256
```

If the mismatch persists, the service logs a failure and the timer tries
again the next day. For an urgent replacement, run the service manually
as shown above. If the fingerprints match but the certificate is revoked,
investigate PVE issuance rather than reloading.

To suspend checks across boots, use `systemctl disable --now pve-nginx-cert.timer`.
The next nginx setup run enables it again.

### ZFS emergency space

Use `just zfs` with an SSH host or `user@host`, not an Ansible inventory.
The remote host needs Bash and ZFS, with root access or non-interactive
`sudo` for `zfs`. On a clustered NAS, target only the active owner of the
shared pool. The reserve follows the pool on failover. These commands never
import a pool or move a cluster resource.

```sh
# Create or restore 64 GiB (default) on one local PVE pool
just zfs reserve pve-01 quicksilver
# Set a different total in whole GiB on the active NAS (example)
just zfs reserve root@nas-01 tank 32
# Release space without deleting the dataset
just zfs unreserve root@nas-01 tank
```

The unmountable `<pool>/.reserved-space` filesystem uses `reservation`,
not a VM disk's `refreservation`. It reduces available capacity without
writing filler data. It provides recovery space, not a guarantee against
failed writes. Check `zfs get reservation <pool>/.reserved-space` on the
owner before releasing it. A released reserve shows as `none`. Verify
`zfs list <pool>`, address the source of growth, then explicitly restore
the original size when enough space is available.

### Cilium upgrade gates

Cilium 1.20.6 uses Gateway API 1.6.3, as pinned in its
[version-matched documentation source](https://github.com/cilium/cilium/blob/v1.20.6/Documentation/conf.py).
Keep the existing seven CRDs, including experimental TLSRoute for its legacy
served versions. Bootstrap installs the same CRDs before rendering Cilium.
The chart renders the existing `cilium` GatewayClass and
`gateway.cilium.io` admission policy and binding. Offline Kustomize and bootstrap
declare the GatewayClass API capability so they render the same objects as ArgoCD.
The native policy retains `Fail`/`Deny` for v1 Gateway creates and updates in all
namespaces: class `cilium` requires exactly one certificate reference per TLS
Terminate listener. The standalone `gateway-policy.yaml` remains available for
1.19 recovery but is not referenced by Kustomize or bootstrap with the 1.20 chart.

Rendering and image checks are preflight checks, not approval to promote the CNI.
Before an approved canary, record the 1.19.11 baseline for real Redis Service DNS
replies from egress-isolated workloads, permitted and denied policy flows, and
public/internal HTTPS and MQTTS routing. Repeat the same probes during the canary
and after promotion, inspecting DNS replies and policy verdicts rather than only
readiness or generic connectivity. The 1.20.5 canary failed the workload DNS probe;
1.20.6 is not assumed to fix it. Gateway API in 1.20 also enables host-namespace-only
socketLB and load-balancer algorithm annotations despite unchanged values.
Keep workload policies unchanged and verify positive/negative Gateway admission
cases, including zero/one/multiple certificate references after TLS defaulting.

Before promotion, verify a recoverable backup and the approved CNI recovery path;
do not treat a manifest build or backup policy check as a restore test. Recovery
to 1.19 must preserve the admission policy and binding using the retained file,
without downgrading or deleting Gateway CRDs. CNI changes, recovery, and merging
require explicit approval; do not enable automated merging.

### Home Assistant and Music Assistant external access

The public HTTPRoutes in `kubernetes/infra/cilium/` expose Home Assistant at
`https://hass.peterson.com.ar` and its Music Assistant add-on at
`https://music-assistant.peterson.com.ar` through the existing HTTPS gateway.
ExternalDNS manages their DNS records, and the gateway terminates TLS with the
existing wildcard certificate. Backend Services and endpoint configuration live
in `external-backends.sops.yaml`, encrypted with SOPS and rendered by KSOPS, so
their private addresses are not published in plaintext.

Home Assistant's existing Service, Endpoints, and HTTPRoute are adopted unchanged
into GitOps. Its legacy Endpoints resource is retained to avoid disrupting the
existing mirrored EndpointSlice; new external backends use explicit EndpointSlices.
ArgoCD's resource exclusions allow both Endpoints and EndpointSlice resources so
these manually configured backends are reconciled.
Only these two application endpoints are exposed, not HA Supervisor or other
infrastructure interfaces. Encryption conceals backend configuration in Git;
authentication and network segmentation must still enforce access at runtime.

In Music Assistant's **Settings > System > Webserver**, enable advanced settings
and set **External URL** to `https://music-assistant.peterson.com.ar`. Keep its
listening port at `8095` and backend TLS disabled; the gateway provides HTTPS.
Use the HTTPS URL as the server address in the Music Assistant app.
Direct access uses Music Assistant authentication, not Home Assistant Ingress
authentication; configure an MA login before exposing the endpoint. If signing
in through Home Assistant, use its public URL (`https://hass.peterson.com.ar`)
in MA's Home Assistant connection settings so remote clients can complete login.

The route supports WebSockets and disables the HTTP request timeout for
long-lived connections. No Nabu Casa subscription or separate public port is
needed. Leave the streamserver's published IP and port at their LAN settings for
local speakers; do not replace its published IP with the public hostname.
CI's keyless manifest validation and diff preview omit KSOPS-generated resources;
changes to encrypted backends also need a local decrypted build and validation.

## License

This project is licensed under the [MIT License](LICENSE).

# Copilot Instructions

> **Keep this file up to date.** When a PR changes conventions, structure, commands, or
> patterns described here, update this file as part of the same PR.

## Workflow

**Never perform destructive operations without explicit approval.** This includes
`kubectl delete`, `talos reset`, `helm uninstall`, force-pushes, deleting files/resources,
or anything that could cause data loss or downtime. Always ask first.

All changes go through a PR. **Before making any changes**, create a feature branch from
latest `origin/main`. Make all changes on that branch. Push and open a PR (with `gh pr create`)
before marking the task complete. Before pushing, run locally:

```sh
just lint                   # Lint YAML, JSON, Actions, Markdown, Renovate config
just validate               # Build manifests, validate backup policy, verify images
```

This catches most CI failures before they hit the PR. Run `just` to list all available commands and submodules.

Use `gh` for all GitHub operations (PRs, issues, labels, etc.).

`just validate velero` checks backup policies and runs Prometheus alert regression
tests with the mise-managed `promtool`; CI runs the same recipe.

Alertmanager uses the `AlertmanagerConfig` in `kubernetes/infra/prometheus-operator/alertmanager-config.yaml`.
All Pushover alerts use the normal-hours policy: `critical` notifies anytime; other
severities notify Sunday–Thursday 07:00–19:00 UTC and Friday–Saturday 08:00–19:00 UTC.
Intervals have no automatic DST adjustment. Watchdog and existing suppressions retain
their routing. Firing Pushover notifications retain priority `1` regardless of severity.
Native scheduling does not queue failures resolved outside normal hours.

### Creating issues

Always apply relevant labels. Use `gh label list` to see current labels. The repo uses:

- **Area labels** (`area/kubernetes`, `area/talos`, `area/ansible`, `area/ci`, `area/docs`)
- **Priority labels** (`priority/high`, `priority/medium`, `priority/low`)
- Common types: `bug`, `enhancement`, `documentation`

Every issue should have at least one area and one priority label.

### Pull requests

Keep PR descriptions up to date as the PR evolves. The description should only describe
**what the PR changes and why** — not the conversation, task context, or decisions that
led to it. Update the description whenever commits are added or the scope shifts.

CI Gate runs on `pull_request` with only `contents: read` permissions. Its label,
title, and SOPS integrity checks require no secrets or write permissions; preserve
the required check name `All CI gates passed`.
Labeler retains `pull_request_target` for fork labeling with `pull-requests: write`.
The repository Actions policy `Allow trusted PR labeling` permits that event only
for `.github/workflows/labeler.yaml`.

### Code comments

Keep comments minimal and factual. Explain *what* non-obvious code does, not the
decision process behind it. Do not include rationale from conversations or planning.

## Commands

All tooling is managed by [mise](https://mise.jdx.dev/) (`.mise.toml`) — run `mise install` to bootstrap. Tasks use [just](https://just.systems/). Run `just` to discover all available recipes including submodules for Ansible, Talos, ArgoCD, bootstrap, linting, and validation.

### Ansible

Use `uv` for the mise-managed Ansible controller. The isolated Python 3.13
environment includes `jmespath` for the Proxmox roles' `json_query` filters.

Operational inventories live in the private sibling `homelab-private` repository. Use
`just ansible` to list the Ansible recipes. They default to the sibling inventory path;
set `ANSIBLE_INVENTORY` to use another file or directory.

```sh
just ansible install
just ansible inventory
just ansible nas
just ansible nas-update
just ansible dns
```

`nas` is Samba-only. `nas-update` defaults to read-only inspection; see
`ansible/roles/nas_maintenance/README.md`. Never infer storage ownership from
the Pacemaker DC or inventory order. Update the explicit standby only. Use
manual phase approvals for the first production run. `--automatic` requires
explicit whole-run approval and a pinned local workload controller. A manual
standby-only risk acceptance is run-specific and ends without a handoff token.
For an incompatible former owner after a standby-only run, use manual
`recover-plan`, `recover` and `rejoin` only after confirming the owner and
isolating the empty peer. Preserve stale ZFS shares, verify current mappings,
and require matching CIBs before restoring boot startup. Eligibility is separate.
All handoffs require a planned outage: capture clients before detach, check both nodes are
quiet through handoff, release cached NFSD exports only after quiescence,
verify idle ZFS mounts, compare all LUN mappings before resuming workloads and
verify NFS/iSCSI source IPs, target/initiator pairs and application recovery
before updating the former active. Keep cross-name RPM replacements
explicit and backed by DNF Obsoletes metadata.
Do not attach production SAS devices to the one-time rehearsal lab.

For existing PVE nginx nodes, use `just ansible playbook proxmox_pve/setup.yaml --tags pve_nginx_cert --limit <host>`
to deploy only the daily certificate checker. PVE owns renewal. The checker
requests at most one graceful nginx reload per run, only on a mismatch.

Proxmox VMs and new templates default to `Haswell-noTSX-IBRS` for migration
between the Haswell and Broadwell hosts. Keep explicit per-VM `cpu: host`
overrides for SAS-controller, GPU and USB-passthrough workloads. CPU changes
require a full shutdown/start; the role automatically reboots updated VMs with
pending changes. Use direct `qm set` commands, not the full playbook, when only
staging CPU changes without restarts.

Use `just ansible playbook proxmox_pve/setup.yaml --tags pve_zfs_trim` for
weekly TRIM on `pve-01` and `pve-02`. Use a separate cron file that calls
the packaged helper without hardcoding pools. Leave Debian's cron file
untouched and skip weeks covered by its first-Sunday TRIM.

Use `--tags pve_zfs_capacity` on the same playbook for capacity alarms on
both PVEs. Discover all imported pools at runtime and track each separately.
Reuse native PVE notification matchers for Pushover; never duplicate webhook
credentials in monitoring scripts. Manage `<pool>/.reserved-space` only via
`just zfs reserve <host> <pool> [GiB]` (default 64) and
`just zfs unreserve <host> <pool>` over SSH, independent of Ansible.
Target the active pool owner on HA NAS nodes. Never automatically restore
released reservations during setup.

### Talos node operations

When applying config to Talos nodes with `just talos apply <node>`, **wait for the node to return to `Ready` status** before proceeding to the next node. Verify with:

```sh
kubectl get nodes -w
```

See `talos/mod.just` for all Talos recipes (`genconfig`, `diff`, `apply`, `reset-node`, etc.).

## Architecture

This is a GitOps-managed Kubernetes homelab running on Talos Linux VMs (Proxmox). ArgoCD watches this repo and reconciles cluster state automatically.

### Deployment pipeline

1. Changes committed → GitHub Actions lint/validate on PR
2. ArgoCD diff preview posted as PR comment
3. PR merged → ArgoCD detects change → reconciles cluster

### Three-tier ArgoCD hierarchy

- **`kubernetes/bootstrap/`** — ArgoCD self-management + root Applications
- **`kubernetes/infra/`** — Infrastructure services (CNI, storage, monitoring, etc.)
- **`kubernetes/apps/`** — Application workloads

Each tier's `kustomization.yaml` lists all `app.yaml` files as resources. Browse the directories to see current apps and infra components.

### Talos cluster management

Source of truth: `talos/talconfig.yaml` (processed by [talhelper](https://github.com/budimanjojo/talhelper)). Check that file for current node topology, schematics, and extensions.

Secrets in `talos/talsecret.sops.yaml` and `talos/talenv.sops.yaml`. Upgrades managed by Tuppr operator (`kubernetes/infra/tuppr/upgrades/`).

GPU workers `talos-01` and `talos-02` use NVIDIA Quadro P2000 (Pascal). They require the R580 LTS driver branch because R595+ is unsupported. Keep `siderolabs/nonfree-kmod-nvidia-lts` and `siderolabs/nvidia-container-toolkit-lts` on matching branches, and verify the resolved driver remains R580-compatible before every Talos upgrade.

### Ansible

`ansible/` handles Proxmox VM provisioning, NAS maintenance, Samba and DNS
(bind9 submodule). Not used for in-cluster config.

## Conventions

### Kubernetes app structure

Every app follows the **single-app Kustomize+Helm pattern**:

```text
kubernetes/{apps,infra}/{name}/
├── app.yaml                # ArgoCD Application (single, git source)
├── kustomization.yaml      # helmCharts + configMapGenerator + KSOPS generators
├── values.yaml             # Helm values (extracted from app.yaml)
├── secret-generator.yaml   # KSOPS generator (if secrets needed)
├── secret.sops.yaml        # SOPS-encrypted Secret (if secrets needed)
└── config/                 # App-specific config files (if any)
```

When adding a new app, follow an existing app in the same tier as a template. Look at a few `app.yaml` and `kustomization.yaml` files to see the current conventions.

**Key patterns:**

- Each app has ONE ArgoCD Application pointing to its git directory
- `kustomization.yaml` renders the Helm chart via `helmCharts:` directive AND generates ConfigMaps/Secrets
- Helm values live in `values.yaml` (not inline in app.yaml)
- `namespace: &ns <namespace>` at the top of `kustomization.yaml` with `namespace: *ns` in helmCharts (required for Kustomize nameReference rewriting)
- `disableNameSuffixHash` is NOT used — hash suffixes enable automatic rolling updates on config changes
- `spec.info` in app.yaml shows Chart and Image versions with `# renovate:` comments for automatic tracking
- Routing uses Gateway API `HTTPRoute` (Cilium), not Ingress
- Recyclarr runs one persistent server with `Recreate` updates and a single
  built-in daily sync at 00:00 UTC. Keep its API authenticated and internal-only,
  its state at `/config/state` on the existing PVC, and scheduling in
  `config/settings.yml`. It does not delete unused quality profiles.
  Its UI uses `recyclarr.lan.peterson.com.ar` on the internal Gateway with
  local sign-in; keep the generated password SOPS-encrypted and file-mounted.
  Keep quality profiles linked to TRaSH by `trash_id`. Use groups without `select`
  for Golden Rule defaults, HDR10+ Boost and DV fallback protection so upstream
  required/default additions expand automatically. Assign the DV group explicitly
  to both HD and UHD profiles. Keep individual optional choices (IMAX Enhanced,
  SDR and Sonarr unwanted formats) assigned directly by profile `trash_id`, not
  group `select` references.
  Recyclarr v9 has no official include-template provider. Preserve automatic
  guide-default formats and block DV without HDR fallback in all four profiles;
  DV with HDR10 fallback remains allowed.
- qBittorrent and SABnzbd mount incomplete downloads from the sibling
  `/nibbler/media/incomplete-downloads/` export, not through the library.
  Preserve client paths and separate completed mounts under `/nibbler/media/library/`.
  Completion across datasets is intentionally non-atomic.
- Sonarr, Radarr and cross-seed each mount `/nibbler/media/library/` once
  at `/data`, without subPaths or nested mounts. Preserve hardlink imports
  and strict reflinks. Keep staging and snapshots out of the writable library
  root. Keep Plex and Bazarr scoped to `streaming` and TQM to `downloads/torrents`.
- SABnzbd verifies forwarded headers with `SABNZBD__VERIFY_XFF_HEADER: "1"`
  and trusts the cluster pod CIDR plus the production network via
  `SABNZBD__XFF_TRUSTED_HOSTS: "10.244.0.0/16, 10.3.0.0/24"`.
  Cilium Envoy runs with host networking on all nodes, so gateway requests can
  arrive from production node IPs as well as pod IPs. SABnzbd includes
  IPv4-mapped IPv6 equivalents automatically.
  Validate gateway access from both Arr pods, not only isolated proxy tests.
  Preserve its internal-only route and client-access restrictions.
- Gateway API installs exactly seven version-matched upstream raw CRDs: standard
  GatewayClass, Gateway, HTTPRoute, GRPCRoute, ReferenceGrant, BackendTLSPolicy,
  and experimental TLSRoute to retain legacy served versions. Do not combine a
  whole standard bundle with TLSRoute or add optional CRDs. Bootstrap installs
  the same kustomization before Cilium. Upgrade schemas before workloads; do not
  downgrade or delete CRDs during workload recovery.
- Cilium's `helmCharts.apiVersions` includes `gateway.networking.k8s.io/v1/GatewayClass`
  to make offline/CI rendering deterministic and match native Argo/bootstrap.
  GatewayClass is already managed. `gateway-policy.yaml` preserves the native
  Cilium 1.20 Gateway ValidatingAdmissionPolicy/Binding during 1.19 recovery;
  bootstrap applies the same file. Remove this file, its resource entry and its
  bootstrap apply when returning to a chart that renders both policy objects.
  Preserve their Fail/Deny behavior:
  v1 Gateway creates/updates using class `cilium` require exactly one certificate
  reference per TLS Terminate listener across all namespaces.
- Cilium 1.20 enables host-namespace-only socketLB and LB algorithm annotations
  with Gateway API. Unchanged values do not imply unchanged runtime semantics;
  validate baseline/promotion flows and policy verdicts without broadening policies.
  The 1.20.5 canary failed real Redis DNS Service replies under egress isolation;
  the same probes passed after recovery to 1.19.11. Require workload DNS response
  and positive/negative policy gates before retrying, not only readiness or
  generic connectivity tests.
- ExternalDNS annotations use the GA prefix `external-dns.kubernetes.io/` (v0.22+ default)
- Prowlarr must trust forwarded headers from the pod CIDR and each Cilium Envoy
  node's `/32` address, not the whole LAN subnet. Envoy can connect from node IPs
  outside the pod CIDR. Keep this list aligned with Talos node addresses and verify
  fresh Sonarr release links use HTTPS after changes.
- Routes for services outside Kubernetes live with the Cilium gateway configuration.
  Keep backend Services and endpoint addresses SOPS-encrypted and render them
  with KSOPS; public HTTPRoutes contain no private addresses. New backends use
  selectorless Services and explicitly managed EndpointSlices with matching
  service labels and port names. HA's legacy Endpoints are retained unchanged.
  CI skips encrypted resources, so validate decrypted backend changes locally.
  ArgoCD must not exclude Endpoints or EndpointSlice resources; it manages these
  explicit external backends as well as their Services and routes.
- Container images are pinned with digest: `repository/image:tag@sha256:...`
- New apps must be added to the tier's root `kustomization.yaml`
- Most apps use the bjw-s `app-template` chart; some infra apps use dedicated charts
- For `app-template`, pin the YAML language server header in each values file to
  `common-<chart version>/charts/library/common/values.schema.json` as in Sonarr.
  Renovate tracks these headers with the shared chart. Set deployment strategy
  under `controllers.<name>.strategy`, not at the root (default `Recreate`).

### Secrets (SOPS + KSOPS)

- Encrypted with Age. Key at `~/.config/sops/age/keys.txt`
- `.sops.yaml` defines which fields stay unencrypted (check that file for the current list)
- KSOPS generator in each app's `kustomization.yaml` decrypts at ArgoCD sync time
- **Never commit unencrypted secrets** — CI gate validates SOPS integrity on every PR
- Add `kustomize.config.k8s.io/needs-hash: "true"` annotation to Secret manifests inside SOPS files for hash-based rolling updates
- **Do NOT use `needs-hash`** on secrets referenced by CRDs or by OTHER ArgoCD Applications (cross-app refs) — Kustomize can only rewrite references within the same kustomization

### Renovate automation

Configured in `renovate.json5` + `.renovate/` modules. Check those files for current:

- **Version groups** (`.renovate/groups.json5`): Which components must update together
- **Automerge tiers** (`.renovate/autoMerge.json5`): Which apps automerge vs. require manual review
- **Custom managers** (`.renovate/customManagers.json5`): Version tracking in non-standard locations (including `spec.info` image/chart versions in `app.yaml` files)
- **Commit messages** (`.renovate/commitMessage.json5`): Conventional commit format by update type

Set `manual-review` before automerge exceptions in `.renovate/autoMerge.json5`.
Root rules run last; restore the label when overriding an eligible update.
Use each platform's upstream GitHub releases for all three version pins (mise,
talconfig and Tuppr). Keep patches separate from minors and run `just validate versions`.
Keep `app-template` independent of app groups and review ExternalDNS chart and
image changes together. Keep manifest validation required for `.mise.toml`
changes: just, yq and promtool patch/minor updates rely on it for automerge.
Keep crane and the Trek image patch-only and qbrr image updates patch/digest-only.
Allow BusyBox minor, patch and digest updates only for the iSCSI probe.
Never extend these exceptions to the Velero canary,
the Tuppr operator, tqm cleanup or shared charts. `just validate probe` uses
Docker with disposable storage. `just validate versions` checks pin consistency,
separate one-minor upgrade paths against `PLATFORM_BASE` (default `origin/main`),
the versioned Talos support matrix and both GPU workers' Factory R580 builds.
Keep the Kubernetes `allowedVersions` ceiling aligned with that matrix and
preserve its dynamic one-minor limit. Missing upstream evidence fails validation.
Scope online compatibility checks to platform changes. Keep comment writes in a
separate job without a checkout; match each bot report by its own marker or
heading, never by the bot's last comment.
GPU Operator lives under `kubernetes/infra/nvidia-device-plugin`. Check the
rendered ClusterPolicy, eight time-sliced slots, external NFD, Talos-owned
driver/toolkit and NVIDIA's versioned matrix. Review CRD/RBAC changes manually.
Do not infer runtime safety from rendering alone: GPU Operator and Tuppr patches
need review of permissions, CRDs, rollout changes, workload health and recovery.

### YAML style

- 2-space indentation, UTF-8, LF line endings
- Document start marker (`---`) required
- Line length: unlimited (long lines common in K8s manifests)
- Config: `.yamllint.yaml`, `.yamlfmt.yaml`, `.editorconfig`

### Just recipes

- Modular: `.justfile` imports submodules — check `mod` declarations in `.justfile` for the full list
- All recipes use `set shell := ['bash', '-euo', 'pipefail', '-c']`
- Recipes detect `GITHUB_ACTIONS` env var to switch output formatting

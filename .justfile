set quiet := true
set shell := ['bash', '-euo', 'pipefail', '-c']

[doc('Bootstrap the cluster (ArgoCD + apps)')]
mod bootstrap "kubernetes/bootstrap"
mod argocd "kubernetes/bootstrap/argocd"
mod velero "kubernetes/infra/velero"
[doc('Manage Talos cluster configs (generate, diff, apply, validate)')]
mod talos "talos"
[doc('Run Ansible playbooks with the private inventory')]
mod ansible "ansible"
[doc('Manage emergency reserves on ZFS hosts over SSH')]
mod zfs ".just/zfs.just"
[doc('Validate Kubernetes manifests (Kustomize, Helm, images)')]
mod validate ".just/validate.just"
[doc('Lint code (YAML, JSON, Actions, Markdown, Renovate)')]
mod lint ".just/lint.just"

[doc('Day-to-day Kubernetes operations')]
mod k8s "kubernetes"

[doc('List available recipes')]
[private]
default:
    @just --color always --list --list-submodules \
      | sed 's/^    bootstrap:$/    bootstrap \x1b[34m#\x1b[0m \x1b[34mBootstrap the cluster (ArgoCD + apps)\x1b[0m/' \
      | sed 's/^    validate:$/    validate  \x1b[34m#\x1b[0m \x1b[34mValidate Kubernetes manifests (Kustomize, Helm, images)\x1b[0m/' \
      | sed 's/^    lint:$/    lint      \x1b[34m#\x1b[0m \x1b[34mLint code (YAML, JSON, Actions, Markdown, Renovate)\x1b[0m/'

[private]
_require *tools:
    #!/usr/bin/env bash
    for tool in {{tools}}; do
      if ! command -v "$tool" &>/dev/null; then
        echo "Error: '$tool' is required but not installed." >&2
        exit 1
      fi
    done

[doc('Run all linters and validators')]
verify:
    @printf "\033[1;36m==> Linting...\033[0m \033[2m(just lint)\033[0m\n"
    @just lint
    @echo ""
    @printf "\033[1;36m==> Validating manifests...\033[0m \033[2m(just validate)\033[0m\n"
    @just validate

[doc('Restart all deployments that use PVCs (e.g. after PCS failover)')]
restart-deployments-with-pvc: (_require "kubectl" "jq")
    #!/usr/bin/env bash
    set -uo pipefail

    echo "==> Finding deployments with PersistentVolumeClaims..."
    DEPLOYS=$(kubectl get deploy -A -o json | \
      jq -r '.items[] | select(.spec.template.spec.volumes[]? | has("persistentVolumeClaim")) | "\(.metadata.namespace) \(.metadata.name)"' | \
      sort -u)

    if [ -z "$DEPLOYS" ]; then
      echo "No deployments with PVCs found."
      exit 0
    fi

    FAILED=0
    echo "$DEPLOYS" | while read ns name; do
      echo "  Restarting $ns/$name..."
      kubectl rollout restart deployment "$name" -n "$ns" || \
        { echo "  WARNING: failed to restart $ns/$name"; FAILED=1; }
    done

    echo "==> Waiting for rollouts to complete..."
    echo "$DEPLOYS" | while read ns name; do
      kubectl rollout status deployment "$name" -n "$ns" --timeout=120s || \
        echo "  WARNING: $ns/$name rollout did not complete within 120s"
    done

    echo "==> Done!"

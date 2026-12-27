#!/usr/bin/env bash
set -euo pipefail

base=${1:?Pass the PR base revision}
git rev-parse --verify "$base^{commit}" >/dev/null
workdir=$(mktemp -d)
trap 'rm -rf "$workdir"' EXIT

# Compare rendered policy and workload settings, never secret contents or chart labels.
render() {
  local dir=$1
  yq -i 'del(.generators)' "$dir/kustomization.yaml"
  kustomize build --enable-helm "$dir" |
    yq -N -o=json -I=0 '.' |
    jq -s '
      map(select(. != null) |
        {key: ([.kind, (.metadata.namespace // ""), .metadata.name] | join("/")),
         value: (if .kind == "CustomResourceDefinition" then {CRD: .spec}
           elif (.kind | test("^(Cluster)?Role(Binding)?$")) then {RBAC: del(.metadata)}
           elif (.kind | test("^(Validating|Mutating)WebhookConfiguration$")) then {Admission: .webhooks}
           elif (.kind | test("^(Deployment|DaemonSet|StatefulSet|Job)$")) then
             {Workload: (.spec | del(.template.metadata))}
           else null end)}) | map(select(.value != null)) | from_entries'
}

for app in cert-manager node-feature-discovery external-dns-cloudflare external-dns-internal; do
  path="kubernetes/infra/$app"
  if git diff --quiet "$base" -- "$path" .just/upgrade-review.sh; then
    continue
  fi
  echo "### $app"
  if [[ ! -f "$path/kustomization.yaml" ]] || ! git cat-file -e "$base:$path/kustomization.yaml"; then
    echo "Application added or removed: review all resources manually."
    continue
  fi
  git archive "$base" "$path" | tar -x -C "$workdir"
  cp -R "$path" "$workdir/$app"
  render "$workdir/$path" > "$workdir/before.json"
  render "$workdir/$app" > "$workdir/after.json"
  jq -rs '
    .[0] as $old | .[1] as $new |
    if ($old | length) == 0 or ($new | length) == 0 then error("No reviewable resources rendered") else
      ["CRD", "RBAC", "Admission", "Workload"][] as $area |
      [($old + $new | keys[]) as $key | select($old[$key][$area] != $new[$key][$area]) | $key] |
      "- \($area): \(length) changed"
    end' "$workdir/before.json" "$workdir/after.json"
  case "$app" in
    cert-manager) echo "Check CRD conversion and webhook compatibility before rollout. Verify certificate issuance and renewal; do not roll back CRDs." ;;
    node-feature-discovery) echo "Verify PCI and NVIDIA labels on GPU workers and confirm GPU workloads still schedule." ;;
    external-dns-*) echo "Check provider, domain filters, Gateway zone and TXT ownership. Verify the proposed record changes before syncing." ;;
  esac
done

set quiet := true
set shell := ['bash', '-euo', 'pipefail', '-c']

repo_root := source_directory() / ".."

[doc('Run all validation checks')]
[private]
default:
    @just validate versions
    @printf "\033[1;34m==> Validating Kustomize overlays...\033[0m \033[2m(just validate kustomize)\033[0m\n"
    @just validate kustomize
    @echo ""
    @printf "\033[1;34m==> Validating Helm charts...\033[0m \033[2m(just validate helm)\033[0m\n"
    @just validate helm
    @echo ""
    @printf "\033[1;34m==> Validating Velero backup policy...\033[0m \033[2m(just validate velero)\033[0m\n"
    @just validate velero
    @echo ""
    @printf "\033[1;34m==> Verifying container images...\033[0m \033[2m(just validate images)\033[0m\n"
    @just validate images

[doc('Check platform version pins across bootstrap, GitOps and CLI tools')]
versions: compatibility bootstrap-pins

[private]
compatibility: pins
    #!/usr/bin/env bash
    set -euo pipefail
    cd "{{ repo_root }}"
    git show "${PLATFORM_BASE:-origin/main}:talos/talconfig.yaml" | yq -o=json '.' - | python3 -B .just/platform_check.py

[private]
pins:
    #!/usr/bin/env bash
    set -euo pipefail
    cd "{{ repo_root }}"
    check() {
      local component=$1 expected=$2 actual=$3
      if [[ -z "$expected" || "$expected" == null || "$expected" != "$actual" ]]; then
        echo "$component version mismatch: expected $expected, found $actual" >&2
        exit 1
      fi
      echo "$component: $actual"
    }

    for platform in talos kubernetes; do
      tool=siderolabs/talos
      if [[ "$platform" == kubernetes ]]; then tool=kubernetes/kubectl; fi
      version=$(yq -e ".${platform}Version" talos/talconfig.yaml)
      upgrade=$(yq -e ".spec.$platform.version" "kubernetes/infra/tuppr/upgrades/$platform.yaml")
      cli=$(yq -oy -p=toml -e ".tools.\"aqua:$tool\"" .mise.toml)
      check "$platform Tuppr" "$version" "$upgrade"
      check "$tool" "$version" "v$cli"
    done

[private]
bootstrap-pins:
    #!/usr/bin/env bash
    set -euo pipefail
    cd "{{ repo_root }}"
    cilium=$(yq -e '.helmCharts[] | select(.name == "cilium") | .version' kubernetes/infra/cilium/kustomization.yaml)
    bootstrap=$(awk -F'"' '/^_cilium_chart_version := / {print $2}' kubernetes/bootstrap/mod.just)
    if [[ -z "$cilium" || "$cilium" != "$bootstrap" ]]; then
      echo "Cilium bootstrap version mismatch: expected $cilium, found $bootstrap" >&2
      exit 1
    fi
    echo "Cilium bootstrap: $bootstrap"
    gateway=$(yq -e '.resources[]' kubernetes/infra/gateway-api/kustomization.yaml | cut -d/ -f6 | sort -u)
    if [[ ! "$gateway" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
      echo "Expected one Gateway API release for all CRDs, found: $gateway" >&2
      exit 1
    fi
    echo "Gateway API: $gateway"

[doc('Exercise the pinned iSCSI probe image with disposable storage (requires Docker)')]
probe:
    #!/usr/bin/env bash
    set -euo pipefail
    cd "{{ repo_root }}"
    image=$(yq -e '.spec.template.spec.containers[] | select(.name == "probe") | .image' kubernetes/infra/tuppr/upgrades/health-check.yaml)
    if [[ ! "$image" =~ ^busybox:[0-9]+\.[0-9]+\.[0-9]+@sha256:[0-9a-f]{64}$ ]]; then
      echo "Expected a digest-pinned BusyBox probe image" >&2
      exit 1
    fi
    docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
      --user 65534:65534 --memory 16m --tmpfs /data:rw,noexec,nosuid,size=1m,mode=1777 \
      --entrypoint sh "$image" -ec 'date > /data/health && sleep 1 && test -n "$(cat /data/health)"'

# Bash function for error reporting (works in subshells too)
_error_fn := '
_error() {
  local file="$1" msg="$2"
  if [ -n "${GITHUB_ACTIONS:-}" ]; then
    echo "::error file=${file}::${msg}"
  else
    echo -e "  \033[1;31mERROR:\033[0m ${msg} (\033[33m${file}\033[0m)"
  fi
}
'

[doc('Validate Kustomize overlays and sub-directory builds')]
kustomize:
    #!/usr/bin/env bash
    set -euo pipefail
    {{ _error_fn }}
    mise install --quiet
    cd "{{ repo_root }}"
    status=0

    # Work on a temporary copy to avoid modifying the repo
    workdir=$(mktemp -d)
    trap 'rm -rf "$workdir"' EXIT
    cp -a kubernetes/ "$workdir/kubernetes/"

    echo "Apps..."
    if ! kustomize build --enable-helm "$workdir/kubernetes/apps/" > /dev/null; then
      _error "kubernetes/apps/kustomization.yaml" "kustomize build failed for kubernetes/apps"
      status=1
    fi

    echo "Infra..."
    yq -i 'del(.generators)' "$workdir/kubernetes/infra/kustomization.yaml"
    if ! kustomize build --enable-helm "$workdir/kubernetes/infra/" > /dev/null; then
      _error "kubernetes/infra/kustomization.yaml" "kustomize build failed for kubernetes/infra"
      status=1
    fi

    echo "Sub-directories..."
    while IFS= read -r kust_file; do
      dir=$(dirname "$kust_file")
      rel_dir="${dir#$workdir/}"

      case "$rel_dir" in
        kubernetes/apps|kubernetes/infra|kubernetes/bootstrap|kubernetes/bootstrap/argocd) continue ;;
      esac

      if yq -e '.generators' "$kust_file" > /dev/null 2>&1; then
        yq -i 'del(.generators)' "$kust_file"
      fi

      # Skip kustomizations that only had generators
      has_content=$(yq '.resources // [] | length' "$kust_file" 2>/dev/null)
      has_configmaps=$(yq '.configMapGenerator // [] | length' "$kust_file" 2>/dev/null)
      has_helmcharts=$(yq '.helmCharts // [] | length' "$kust_file" 2>/dev/null)
      if [ "${has_content:-0}" = "0" ] && [ "${has_configmaps:-0}" = "0" ] && [ "${has_helmcharts:-0}" = "0" ]; then
        continue
      fi

      echo "  $rel_dir ..."
      if ! kustomize build --enable-helm "$dir" > /dev/null 2>&1; then
        _error "$rel_dir/kustomization.yaml" "kustomize build failed for $rel_dir"
        kustomize build --enable-helm "$dir" 2>&1 || true
        status=1
      fi
    done < <(find "$workdir/kubernetes/apps" "$workdir/kubernetes/infra" -name 'kustomization.yaml' -type f)

    exit "$status"

[doc('Validate Helm chart values for all ArgoCD Applications')]
helm:
    #!/usr/bin/env bash
    set -euo pipefail
    {{ _error_fn }}
    mise install --quiet
    cd "{{ repo_root }}"
    status=0

    while IFS= read -r file; do
      doc_count=$(yq 'document_index' "$file" | tail -1)
      doc_count=$((doc_count + 1))

      for ((i=0; i<doc_count; i++)); do
        kind=$(yq "select(document_index == $i) | .kind // \"\"" "$file")
        chart=$(yq "select(document_index == $i) | .spec.source.chart // \"\"" "$file")

        if [ "$kind" != "Application" ] || [ -z "$chart" ] || [ "$chart" = "null" ]; then
          continue
        fi

        app_name=$(yq "select(document_index == $i) | .metadata.name // \"unknown\"" "$file")
        repo_url=$(yq "select(document_index == $i) | .spec.source.repoURL" "$file")
        version=$(yq "select(document_index == $i) | .spec.source.targetRevision" "$file")
        namespace=$(yq "select(document_index == $i) | .spec.destination.namespace // \"default\"" "$file")
        has_values=$(yq "select(document_index == $i) | .spec.source.helm.valuesObject // \"\"" "$file")

        echo "  ${app_name} (${chart}@${version}) ..."

        # OCI registries (no https:// prefix) need oci:// and pull before template
        if [[ "$repo_url" != https://* ]]; then
          helm_cmd=(helm template "$app_name" "oci://${repo_url}/${chart}" --version "$version" --namespace "$namespace")
        else
          helm_cmd=(helm template "$app_name" "$chart" --repo "$repo_url" --version "$version" --namespace "$namespace")
        fi

        values_file=$(mktemp)
        if [ -n "$has_values" ] && [ "$has_values" != "null" ]; then
          yq --yaml-fix-merge-anchor-to-spec "explode(.) | select(document_index == $i) | .spec.source.helm.valuesObject" "$file" > "$values_file"
          helm_cmd+=(-f "$values_file")
        fi

        err_file=$(mktemp)
        if ! "${helm_cmd[@]}" > /dev/null 2>"$err_file"; then
          _error "$file" "Helm template failed for ${app_name} (${chart}@${version})"
          cat "$err_file"
          status=1
        fi

        rm -f "$values_file" "$err_file"
      done
    done < <(find kubernetes/ -name '*.yaml' -not -name '*.sops.yaml' -not -path '*/bootstrap/*' -type f)

    exit "$status"

[doc('Validate Velero backup policies and Prometheus alert rules')]
velero:
    #!/usr/bin/env bash
    set -euo pipefail
    {{ _error_fn }}
    mise install --quiet
    cd "{{ repo_root }}"
    status=0

    values="kubernetes/infra/velero/values.yaml"
    policy="kubernetes/infra/velero/resource-policy.yaml"

    if ! mise exec -- yq -e '.schedules.weekly-offsite.template.defaultVolumesToFsBackup == true' "$values" > /dev/null; then
      _error "$values" "weekly-offsite must discover mounted volumes automatically"
      status=1
    fi

    if ! mise exec -- yq -e '.schedules.weekly-offsite.template.resourcePolicy.name == "velero-weekly-volume-policies"' "$values" > /dev/null; then
      _error "$values" "weekly-offsite must reference velero-weekly-volume-policies"
      status=1
    fi

    if ! mise exec -- yq -e '.schedules.daily-backups.template.resourcePolicy.name == "velero-daily-volume-policies"' "$values" > /dev/null; then
      _error "$values" "daily-backups must reference velero-daily-volume-policies"
      status=1
    fi

    daily_policy=$(mise exec -- yq -r 'select(.metadata.name == "velero-daily-volume-policies").data."policies.yaml"' "$policy")
    weekly_policy=$(mise exec -- yq -r 'select(.metadata.name == "velero-weekly-volume-policies").data."policies.yaml"' "$policy")

    if ! printf '%s' "$daily_policy" | mise exec -- yq -e '
      (.volumePolicies | length) == 3
      and (.volumePolicies[0].conditions | keys | length) == 1
      and (.volumePolicies[0].conditions | keys | .[0]) == "nfs"
      and (.volumePolicies[0].conditions.nfs | tag) == "!!map"
      and (.volumePolicies[0].conditions.nfs | length) == 0
      and .volumePolicies[0].action.type == "skip"
      and (.volumePolicies[1].conditions | keys | length) == 1
      and (.volumePolicies[1].conditions | keys | .[0]) == "volumeTypes"
      and (.volumePolicies[1].conditions.volumeTypes | length) == 1
      and .volumePolicies[1].conditions.volumeTypes[0] == "emptyDir"
      and .volumePolicies[1].action.type == "skip"
      and (.volumePolicies[2].conditions | keys | length) == 1
      and (.volumePolicies[2].conditions | keys | .[0]) == "csi"
      and (.volumePolicies[2].conditions.csi | tag) == "!!map"
      and (.volumePolicies[2].conditions.csi | length) == 0
      and .volumePolicies[2].action.type == "snapshot"
    ' - > /dev/null; then
      _error "$policy" "daily policy must snapshot CSI and skip NFS/emptyDir"
      status=1
    fi

    if ! printf '%s' "$weekly_policy" | mise exec -- yq -e '
      (.volumePolicies | length) == 2
      and (.volumePolicies[0].conditions | keys | length) == 1
      and (.volumePolicies[0].conditions | keys | .[0]) == "nfs"
      and (.volumePolicies[0].conditions.nfs | tag) == "!!map"
      and (.volumePolicies[0].conditions.nfs | length) == 0
      and .volumePolicies[0].action.type == "skip"
      and (.volumePolicies[1].conditions | keys | length) == 1
      and (.volumePolicies[1].conditions | keys | .[0]) == "volumeTypes"
      and (.volumePolicies[1].conditions.volumeTypes | length) == 1
      and .volumePolicies[1].conditions.volumeTypes[0] == "emptyDir"
      and .volumePolicies[1].action.type == "skip"
    ' - > /dev/null; then
      _error "$policy" "weekly policy must skip NFS and emptyDir"
      status=1
    fi

    if grep -R -E -q "^[[:space:]]*['\"]?backup\\.velero\\.io/backup-volumes['\"]?[[:space:]]*:" kubernetes/; then
      _error "$policy" "FSB inclusion annotations can omit unlisted volumes"
      status=1
    fi

    if ! yq -e '."kube-state-metrics".metricLabelsAllowlist[] == "jobs=[velero.io/repo-name]"' \
      kubernetes/infra/prometheus-operator/values.yaml > /dev/null; then
      _error "kubernetes/infra/prometheus-operator/values.yaml" "maintenance alerts require the Velero repository Job label"
      status=1
    fi

    rules_file=$(mktemp)
    tests_file=$(mktemp)
    trap 'rm -f "$rules_file" "$tests_file"' EXIT
    yq '.spec' kubernetes/infra/velero/prometheusrule.yaml > "$rules_file"
    RULES_FILE="$rules_file" yq '.rule_files = [strenv(RULES_FILE)]' \
      kubernetes/infra/velero/tests/prometheusrule.test.yaml > "$tests_file"

    if ! promtool check rules "$rules_file" || ! promtool test rules "$tests_file"; then
      _error "kubernetes/infra/velero/prometheusrule.yaml" "Velero alert rule validation failed"
      status=1
    fi

    exit "$status"

[doc('Verify all container images exist in their registries')]
images:
    #!/usr/bin/env bash
    set -euo pipefail
    {{ _error_fn }}
    mise install --quiet
    cd "{{ repo_root }}"
    status=0

    echo "Extracting images..."
    images=$(find kubernetes/ -name '*.yaml' -not -name '*.sops.yaml' -type f -exec \
      yq -N '.. | select(has("repository") and has("tag")) | .repository + ":" + (.tag | tostring)' {} + \
      | sort -u | sed -E '/^(:$|null:|\*)/d')

    if [ -z "$images" ]; then
      echo "No images found." >&2
      exit 1
    fi

    count=$(echo "$images" | wc -l | tr -d ' ')
    echo "Checking $count images..."

    parallel_count=0
    pids=()

    while IFS= read -r image; do
      (
        if ! crane manifest "$image" > /dev/null 2>&1; then
          if [[ "$image" == *@sha256:* ]]; then
            _error "$image" "Pinned image manifest not found or unavailable"
          else
            _error "$image" "Image manifest not found or unavailable"
          fi
          exit 1
        fi

        if [[ "$image" == *@sha256:* ]]; then
          echo -e "  \033[32m✓\033[0m pinned ${image}"
        else
          echo -e "  \033[32m✓\033[0m ${image}"
        fi
      ) &
      pids+=($!)
      parallel_count=$((parallel_count + 1))

      if [ "$parallel_count" -ge 4 ]; then
        for pid in "${pids[@]}"; do
          if ! wait "$pid"; then
            status=1
          fi
        done
        pids=()
        parallel_count=0
      fi
    done <<< "$images"

    for pid in ${pids+"${pids[@]}"}; do
      if ! wait "$pid"; then
        status=1
      fi
    done

    exit "$status"

# Cilium offline rollout preparation

These helpers **render and check only**. They do not contact Kubernetes, install
tools, download charts, freeze reconciliation, restart pods, or change GitOps
resources. Cilium remains the CNI and Gateway controller. Active Cilium/Gateway
versions, routing and DNS are unchanged. Existing upgrade PRs are not rollout
approval.

## Private offline renders

Use already installed Python 3 (3.9+) and repository-managed Helm, Kustomize and
Mike Farah yq on `PATH`; `MISE_AUTO_INSTALL=false mise exec -- just ...` selects
installed tools without automatic installation. Obtain trusted local official
Cilium chart archives separately. The helper accepts only the current 1.19.9
and patch candidate 1.19.11. Do not install a runtime, allocate resources or start
a cluster on this host. No lab/BGP test target is available or planned.
Only a production context is configured; Gateway API stays at its current version.

Choose an **absolute scratch parent outside all Git checkouts**, owned by you
with mode `0700`. Every output must be a new directory; the helper refuses
overwrites, symlink traversal and public parents. Files are created with mode
`0600`. Example paths below are placeholders, not a provisioned target:

```sh
MISE_AUTO_INSTALL=false mise exec -- just cilium hold /private/scratch/cilium-1.19.9.tgz /private/scratch/old-hold
MISE_AUTO_INSTALL=false mise exec -- just cilium hold /private/scratch/cilium-1.19.11.tgz /private/scratch/patch-hold
MISE_AUTO_INSTALL=false mise exec -- just cilium preflight /private/scratch/cilium-1.19.11.tgz /private/scratch/patch-preflight
MISE_AUTO_INSTALL=false mise exec -- just cilium test
```

`hold.yaml` is a **full chart render, not an apply bundle**. Kustomize changes only
`spec.updateStrategy` on `kube-system/cilium` and `kube-system/cilium-envoy` to
`{type: OnDelete}`, with `rollingUpdate` absent. The checker compares against the
same single chart render, normalized through Kustomize into `baseline.yaml`
(including Kubernetes octal file-mode semantics): all pod templates and all other resources
must be identical. It does not prove correspondence with live objects or ArgoCD's
full KSOPS render. Chart-generated randomness is not a pod-restart-safe live diff.

`preflight.yaml` must contain exactly the official preflight ServiceAccount,
ClusterRole, ClusterRoleBinding, DaemonSet and Deployment. Agent and operator
are disabled; Hubble, certificate automation, dashboards, Gateway and Ingress
rendering are disabled **only for this isolated preflight render**.
`envoy.enabled=true` is retained: the preflight DaemonSet must include the target
Envoy preflight container, while the production Envoy DaemonSet is absent.
Both images, the init image and policy validator must match target chart default
digests. The official `clean-cilium-state` preflight init container must only echo,
not clean live state.

`summary.json` records chart/values SHA256, chart version, target agent/Envoy
image pins, Kubernetes render version (`1.35.3`) and resource identities.
Archive provenance must be independently verified; matching an archive's own
defaults is not a registry signature or image-availability check.
Tool diagnostics remain in private `tool-errors.log`; failed runs are not usable.
Raw renders may contain generated certificate/key material: **never commit,
publish, attach, or paste them or private diagnostics**. Retain them access-controlled
for approved review, then remove only specifically identified scratch outputs
with approval. The helpers never delete files.

`just validate kustomize` also runs `just cilium test`, including an offline
Kustomize/yq regression for Kubernetes YAML normalization. No test downloads a
chart or accesses the cluster.

## Patch-first preparation and operational handoff

This plan is limited to **1.19.9 -> 1.19.11**, with Gateway API unchanged.
No production operation below is authorized by preparation: do not deploy
preflight/holds, freeze apps, replace pods, or merge upgrade PRs.
Rendered manifests are rehearsal preparation, not a successful operational rehearsal.

The official old/patch chart comparison found unchanged chart templates and
ConfigMap/RBAC/admission resource content for these values, but changed agent,
Envoy (1.38.6 -> 1.38.9), operator, Hubble relay and certgen (0.4.11 -> 0.4.14)
images. The certgen Job identity also changes; prune=false can retain the old Job.
No CRD is packaged in either Helm archive. A complete upstream CRD-source tree
comparison nevertheless found LocalRedirectPolicy `spec.redirectBackend.toPorts`
gaining `minItems: 1`, and the registered Cilium schema advancing 1.32.7 -> 1.32.8.
Before approval, check every existing LocalRedirectPolicy for an empty backend
port list and review the patch operator's CRD registration, not just its render.
Gateway controller source also changes conflict/invalid-listener filtering before
translation: check each current listener's Accepted/ResolvedRefs/Conflicted status
and actual route traffic after the separately approved operator phase.
These source/render comparisons are not live compatibility or recovery proof.

The reported read-only baseline is six ready agents/Envoys, two ready operators,
healthy Hubble, 93/93 pods and healthy API readyz including etcd. Direct Talos API
access was demonstrated on one control-plane node; the Kubernetes endpoint is an
IP. These are point-in-time observations, **not restore proof**. Recheck before any
approved change. Record immutable Git SHAs, chart hashes and every component digest.

Keep the existing six-node Talos/netkit settings unchanged: Kubernetes 1.35.3,
Talos 1.14.4, Linux 6.18.57, amd64, localhost:7445 API, kube-proxy replacement,
native routing, DSR/Maglev, standalone Envoy, BGPv2 and Hubble TLS cron jobs.
Do not change `upgradeCompatibility: "1.17"` or enable `bpf.tproxy=true` with netkit.

1. Review old/patch private renders by resource identity. Separate the two
   DaemonSet templates from global ConfigMaps, RBAC, operator, admission, CRDs,
   certificate jobs and Hubble. Compare actual keys, rules, args and image pins;
   distinguish generated TLS material/rollout annotations from intentional changes.
   Review version-matched operator CRD registrations and CRD schema source as
   well: a Helm render without CRDs does not mean the patch cannot change schemas.
   Record whether old components can use the patch's schemas and shared settings;
   do not infer compatibility just from the patch version number.
2. Establish old-revision baseline traffic and capture allowlisted pod UID,
   node, readiness, restart count and image metadata for both DaemonSets.
   Inventory Cilium/Gateway APIs, policy objects and storedVersions without
   Secret output. Capture expected BGP prefixes, next hops and forwarding paths
   individually, not just route counts.
3. Plan the approved GitOps ownership freeze of both Cilium/Gateway children **and
   the managing `infra` parent**, plus any higher owner found on the approved
   production ownership chain. Children self-heal with SSA/prune=false; parent self-heals/prunes.
   A child-only live pause is not durable. Pin immutable revisions, verify no
   sync in flight and no automatic actor can overwrite the hold. Freeze and
   unfreeze require separate approved operations; no recipe here performs them.
4. After separate approval, establish **both OnDelete strategies at the OLD revision** before target
   templates. Verify `rollingUpdate` absent, unchanged templates, unchanged
   pod UIDs on every node and no unexpected restart/eviction. Do not apply the
   full hold render to establish this: isolate the strategy-only change in the
   approved GitOps workflow. `maxUnavailable=1` is not a hold, and independently
   rolling agent/Envoy controllers are not a coordinated canary.
5. After separate approval, run version-matched preflight for the patch. Require DaemonSet 6/6 and
   policy validator 1/1, successful validation and unchanged production pod
   UIDs. This proves image preparation/policy validation, **not** CNI ADD,
   netkit, xDS, BGP, NodePort or Gateway traffic. Separately plan/pre-pull
   operator, Hubble and certgen images; they are not covered by these five
   resources.
6. Review and approve global changes in explicit phases: ConfigMaps, RBAC, operator and
   Cilium CRDs, admission, certificate jobs and Hubble. Record the effect on old
   pods before each node release. OnDelete holds only the two DaemonSets; shared
   resources may affect the whole cluster immediately and accidental restarts
   or evictions can boot target templates on unapproved nodes.
7. Only after the patch's shared-resource and compatibility review establishes
   an explicitly approved exact agent/Envoy component order,
   stage target templates under the hold and explicitly release **one named
   node pair**. Do not run two agents on one node. Verify all unreleased pod UIDs
   remain unchanged. Run the node-targeted tests below, soak, then explicitly
   approve the next node. Record actual mixed-version start/end timestamps.

Read-only checks below require an explicitly selected context/node. Replace
placeholders; do not rely on the default context. Capture their narrow output in
the same private evidence location before/after each approved phase:

```sh
kubectl --context <approved-context> -n kube-system get ds cilium cilium-envoy -o json \
  | jq '[.items[] | {name: .metadata.name, type: .spec.updateStrategy.type, rollingUpdatePresent: (.spec.updateStrategy | has("rollingUpdate"))}]'
kubectl --context <approved-context> -n kube-system get pods \
  --field-selector spec.nodeName=<named-node> -l 'k8s-app in (cilium,cilium-envoy)' \
  -o 'custom-columns=NAME:.metadata.name,UID:.metadata.uid,NODE:.spec.nodeName,READY:.status.containerStatuses[*].ready,RESTARTS:.status.containerStatuses[*].restartCount,IMAGES:.spec.containers[*].image'
kubectl --context <approved-context> get ciliumlocalredirectpolicies -A -o json \
  | jq '[.items[] | {namespace: .metadata.namespace, name: .metadata.name, backendPortCount: (.spec.redirectBackend.toPorts | length)}]'
```

Record the full six-node pod UID baseline too: a named-node query alone cannot
detect replacements elsewhere. Never query Secrets, decrypt private backends or
collect broad logs for this evidence.

## Named-node patch go/no-go evidence

Before any release, select concrete endpoints, expected policy outcomes, BGP
routes/next hops, timing thresholds and a responsible observer. The minimum gates
below must be approved for production with a numeric mixed-version deadline
before any release, not an open-ended monitoring exercise. There is no BGP test
target: observe real expected prefixes and forwarding read-only; any production
test workload or traffic generation also needs separate approval.

| Evidence on the named node pair | Required positive result | Abort/stop further releases |
| --- | --- | --- |
| Pod identity and health | Both named components Ready within 5 minutes; all unreleased UIDs unchanged | Any unapproved UID change, crash loop, unexpected eviction, or readiness deadline miss |
| Fresh CNI ADD/netkit | New node-pinned workload gets IP, DNS and expected same-node/cross-node connectivity; permitted policy passes and denied policy blocks | Any unexpected allow/deny, CNI ADD failure or missing path |
| Service forwarding | Node-targeted ClusterIP, external/internal NodePort, DSR return path, Maglev and pod-to-NodePort backend tests pass | Any failed path or wrong source/return behavior |
| Gateway/Envoy | Node-targeted HTTP/HTTPS, TLS/SNI, ALPN, allowed cross-namespace references and existing external-backend routes pass; fresh xDS accepted, no rejected config | Any TLS failure, xDS rejection, 5xx or backend misroute |
| BGP and data plane | Each expected prefix and next hop present and actual external forwarding works | Wrong/missing prefix or next hop immediately; forwarding loss exceeding the configured 15-second graceful-restart interval |
| Soak and observability | At least 15 minutes of 1 Hz probes on each selected traffic path, zero unexpected errors after recovery, stable readiness and Hubble TLS/relay | Any unexpected error after recovery, repeated restart, visibility/TLS failure or mixed-version deadline exceeded |

A successful SSA server dry-run, rendered YAML or 6/6 preflight is not canary
evidence. Traffic must actually traverse the named node; a load-balanced success
through an unreleased node does not count. Include baseline and target results
with timestamps, sampling interval and path attribution, not just green counts.

## Promotion and recovery approval

No production rollout is approved. A patch approval must name revisions, nodes,
component/global phase order, window, numeric mixed-version deadline, observers
and stop/recovery authority, and explicitly address the absence of restore proof.
Require a consistent etcd snapshot and verified recovery access to every required
control-plane node, not just the one demonstrated Talos endpoint. A snapshot
without a restore drill is a backup artifact, not proven recovery.
Recheck production read-only
baseline and freeze ownership before beginning. Release one node pair at a time
only after its positive gates; do not unfreeze/re-enable automatic rolling until
all pairs and globals are verified and the explicit resumption diff is reviewed.

On any abort, stop further releases and preserve the hold/freeze while the
approved recovery owner chooses the tested path. **Reverting OnDelete templates
does not roll pods back**: already updated pods need a separately authorized,
one-pair-at-a-time fresh boot at old digests. Verify patch-specific API/schema and
shared-resource compatibility before choosing this path; it is not proven here.
Reverting chart YAML is not full recovery: Cilium CRD writes are global/forward-only,
new operators register newer schemas, old operators often leave those schemas,
and prune=false can retain newer RBAC/admission resources. Inventory and explicitly
test retained resources rather than assuming Git revert removes them.

On authorized patch recovery, check old agent, Envoy, operator, Hubble and certgen
fresh boots against the patch's retained Cilium APIs and unchanged Gateway APIs,
then rerun the same node-targeted gates before proceeding. If schema/shared-state
compatibility is unknown or recovery fails, do not promise a component downgrade:
escalate to the approved recovery authority and snapshot plan. YAML exports are
useful inventory, never a complete cluster rollback. Do not downgrade stored CRD
versions blindly. This preparation neither runs nor proves snapshot restore/RPO/RTO.

## Separately deferred minor and Gateway migration

No minor/CRD migration is prepared for promotion here. Cilium 1.20.5 and Gateway
API 1.6.3 remain separate future candidates; existing PRs are not authorization.
The lack of an isolated recovery target and restore proof is an unresolved gate,
not waived by successful patch checks. Before that stage, require explicit
approval and recovery evidence including old components fresh-booting against
both newer Cilium and Gateway APIs, and a consistent snapshot/restore drill.
No VM/lab tooling, resource allocation or host installation is included.

Future review must cover all seven Gateway kinds' v1 served/list/watch behavior,
TLSRoute's historical storedVersions even with zero objects, ReferenceGrant
storage compatibility, upstream safe-upgrades admission guards, and the 1.20
socket-LB pod-to-NodePort backend-path change. It must not add optional
TCPRoute/UDPRoute/ListenerSet or duplicate TLSRoute from a standard bundle.

PQC is outside this unit: stable Cilium 1.21 controls are not yet available;
do not substitute prerelease production components.

## Upstream references

- [Cilium upgrade and preflight guidance](https://docs.cilium.io/en/stable/operations/upgrade/)
- [Patch chart templates](https://github.com/cilium/cilium/tree/v1.19.11/install/kubernetes/cilium/templates)
- [Old-to-patch source comparison](https://github.com/cilium/cilium/compare/v1.19.9...v1.19.11)
- [Patch LocalRedirectPolicy schema](https://github.com/cilium/cilium/blob/v1.19.11/pkg/k8s/apis/cilium.io/client/crds/v2/ciliumlocalredirectpolicies.yaml)
- [Patch schema registration](https://github.com/cilium/cilium/blob/v1.19.11/pkg/k8s/apis/cilium.io/register.go)
- [Gateway API upgrade guidance](https://gateway-api.sigs.k8s.io/guides/upgrading/)
- [DaemonSet update strategies](https://kubernetes.io/docs/tasks/manage-daemon/update-daemon-set/)

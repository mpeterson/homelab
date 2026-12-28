# Recyclarr

Recyclarr 9.3 runs one persistent server. Its built-in scheduler syncs both
`radarr.movies` and `sonarr.tv` once daily at **00:00 UTC**, configured in
`config/settings.yml`. The server serializes sync jobs and skips a scheduled
occurrence when another sync is queued or running; it does not replay missed
occurrences. There is no Kubernetes CronJob or second scheduler.

Unused quality profiles are no longer deleted. The former cleanup init container
and its script mount are absent; `delete_old_custom_formats` still removes old
Recyclarr-managed custom formats. The shared Arr script remains available to
other consumers.

## Configuration and access

The existing `recyclarr` PVC remains mounted at `/config`, with sync state at
`/config/state`. Configuration and Arr credentials retain their read-only
ConfigMap and Secret mounts. The v9 configuration format remains compatible with
the existing guide-backed profiles, naming rules and `!secret` references.
The ConfigMap also mounts `settings.yml`; hash suffixes roll the server when
configuration or credentials change.

The Deployment uses one replica and `Recreate` updates so two servers never share
the state volume during a rollout. `/tmp` is writable for the server on an
otherwise read-only root filesystem. Startup probes allow ten minutes for the
initial guide download; readiness and liveness use port 7983. These probes check
the server, not connectivity to Arr instances.

The API uses a SOPS-encrypted `recyclarr_api_key` mounted as a file. The only
Service is ClusterIP on port 7982; there is no Gateway route, Ingress, NodePort or
LoadBalancer. API requests require bearer authentication. No web UI sign-in mode
is configured. Use the CLI inside the server without extracting credentials:

```sh
kubectl -n media exec deployment/recyclarr -c app -- recyclarr sync --preview --format json
```

## Rollout

1. Before merging, ensure the old CronJob has no active Job. With explicit
   operational approval, suspend it to prevent a v8 run during the transition.
   Take a restorable snapshot or backup of the `recyclarr` PVC while idle, and
   back up Sonarr and Radarr before permitting v9 writes.
2. Preview both instances using the pinned v9 image and isolated temporary state.
   Require both `movies` and `tv` to report success with no error outcomes; a
   healthy server alone does not validate configuration or Arr connectivity.
3. Merge the deployment and image upgrade together. This replaces the image-only
   Renovate PR #1123; do not merge that PR independently. Let ArgoCD remove the
   old CronJob and reconcile the server, ConfigMap, Secret and existing PVC.
4. Confirm only one server is ready and no old v8 Job remains active. Run the
   preview command above against the persisted state before the first midnight
   schedule, then inspect server logs and sync history after the scheduled run.
   Require a successful scheduled job covering both instances, not just probes.

One-off validation with temporary state can verify Arr access, previews and the
native scheduler without migrating the production PVC. It does not replace the
post-rollout checks against persisted state.

On 2026-12-28, isolated v9.3.0 previews succeeded for both instances, followed by
exactly one successful native-scheduler write sync covering both. The disposable
Jobs were removed; the production PVC and v8 CronJob were left unchanged.

## Rollback

Do not run v8 and v9 against the same PVC concurrently. With explicit operational
approval, stop v9 before restoring the pre-upgrade PVC snapshot or backup.
Revert this migration through a PR to restore the v8.8.1 digest, daily CronJob,
old configuration and Secret. Coordinate ArgoCD reconciliation so v8 starts only
after v9 has stopped and the original state is restored; do not delete the PVC.

A manifest revert does not undo changes already synced to Sonarr or Radarr.
Restore their pre-upgrade backups if their settings also need rollback.
Restoring the former manifests also restores daily unused-profile cleanup;
review that deletion behavior before resuming the v8 schedule.

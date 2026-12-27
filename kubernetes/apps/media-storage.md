# Media storage: download staging cutover

**Do not merge the client mount PR before operator maintenance.** Both Applications
track `main` with self-heal. The destination was absent at inspection. A premature
sync can fail to mount it; an old pod recreated after relocation can cause kubelet
to create empty subdirectories in the library. Never mask or recreate the old path.
This plan authorizes no storage changes, rollouts or write probes.

## Mount contract

Both clients use `nas.lan.peterson.com.ar`. Only the staging source changes.
Keep runtime settings on the configuration PVCs unchanged.

| Client | Staging subPath under `/nibbler/media/incomplete-downloads/` | Container path | Unchanged completed path (relative to `/nibbler/media/library/` on NAS and `/data/` in container) |
| --- | --- | --- | --- |
| qBittorrent | `torrents` | `/data/incomplete-downloads/torrents` | `downloads/torrents` |
| SABnzbd | `usenet` | `/data/incomplete-downloads/usenet` | `downloads/usenet/complete` |

Completion intentionally remains non-atomic across datasets. Allow space for
both copies during transfer; do not assume rename or hardlink semantics.

## Operator-only maintenance

1. Obtain separate approval for the same-pool rename and an outage covering
   both clients, including seeding. Inventory all users, mounts, automation,
   export rules and backup/replication references to the dataset and its paths.
   Verify recoverable backups of data and client state, restore procedure and
   rollback revision. Record the dataset GUID, ownership, ACLs, properties and
   their sources. At inspection `nibbler/media/library/incomplete-downloads`
   had a default mountpoint, local `16K` recordsize, NFS sharing inherited from
   `nibbler/media`, 147G referenced and zero snapshots. The library uses `1M`.
   Recheck these facts and confirm `nibbler/media/incomplete-downloads` and its
   filesystem destination are absent, with no conflicting mounts or exports.
   Stop on any discrepancy.
2. Stop intake from all sources. Record queues, categories, paths, paused jobs
   and active seeds. Drain active transfers, completion, unpacking, repairs,
   post-processing and hooks. Preserve paused jobs and their partial files.
3. Confirm an effective Argo CD hold for both apps and their parent hierarchy,
   including self-heal. Verify no pending sync or other controller can undo the
   stop. Gracefully stop both clients and quiesce every other user. Confirm no
   pods can restart on the old spec and no open files, users or stale mounts
   remain on the NAS or nodes. Recheck vacancy before proceeding.
4. Under separate storage approval, have the NAS operator rename the existing
   dataset to `nibbler/media/incomplete-downloads` on the same pool. Do not
   copy, delete or replace it. Verify the same GUID, data, ACLs, ownership,
   recordsize, new default mountpoint and inherited NFS sharing. Reconcile
   export and backup references with the new name. Confirm the old location
   is clear and no underlying files have surfaced.
5. From every eligible node verify the new export and existing `torrents` and
   `usenet` directories, expected partial files and client access using read-only
   checks. Verify completed paths still resolve. Do not rely on kubelet to
   create directories. If any check fails, stay stopped and held.
6. **Only now merge the client PR, still under hold.** Confirm both rendered
   Deployments at the merged revision match the table. Under operator approval,
   manually coordinate both updates at that revision without starting either
   old template. Verify actual mounts and file visibility before resuming work.
   Compare queues, categories, paused state and seeds against the inventory.
   Confirm seeding resumes and observe approved normal jobs through completion,
   post-processing and cross-seed hooks. Check backups target the relocated
   dataset. Only then release the holds and restore intake. Keep the separate
   three-app library PR gated until this cutover is verified.

## Rollback

Keep or re-establish the parent and client holds, stop intake, drain and
gracefully stop both clients again. Preserve current jobs and files. Verify
all users and mounts are gone and the original destination is vacant. If the
rename occurred, obtain separate approval for the reverse same-pool rename.
Restore matching exports and backup references and verify identity, properties,
ACLs, data and node access as above. Coordinate the matching original manifests
under hold, including a Git revert if merged, before restarting. Repeat the
client checks before releasing holds. Never delete conflicting files or
directories; stop and investigate rather than forcing a rollback.

## Separate streaming retirement gate

`/nibbler/media/streaming` is a sibling, not `library/streaming`. Leave it
untouched. Any cleanup requires a full data and dependency inventory, including
backups and consumers of the parent `/nibbler/media` NFS export. Confirm no
consumers remain, verify recovery and obtain explicit separate approval.

# Media storage: download staging and library cutovers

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

## Staging rollback

If the common library mount is deployed, complete its rollback first.

Keep or re-establish the parent and client holds, stop intake, drain and
gracefully stop both clients again. Preserve current jobs and files. Verify
all users and mounts are gone and the original destination is vacant. If the
rename occurred, obtain separate approval for the reverse same-pool rename.
Restore matching exports and backup references and verify identity, properties,
ACLs, data and node access as above. Coordinate the matching original manifests
under hold, including a Git revert if merged, before restarting. Repeat the
client checks before releasing holds. Never delete conflicting files or
directories; stop and investigate rather than forcing a rollback.

## Common library mount

**Do not merge the three-app PR until [#1181](https://github.com/mpeterson/homelab/pull/1181)
is on `main`, the staging relocation and live client checks above have passed,
and the writable library root is safe to expose.** Do not merge the stack
together. Confirm the second PR targets `main` after the first lands and
review the rendered diff again. No temporary mask.

The old `subPath` mounts had distinct mount IDs even on the same device.
That boundary can prevent hardlinks and atomic renames. Keep both paths
inside one mount per app, without moving media or changing app settings.
Final library mounts relative to `/nibbler/media/library/`:

| App | Library source | Container path |
| --- | --- | --- |
| Sonarr | root | `/data` |
| Radarr | root | `/data` |
| cross-seed | root | `/data` |
| Plex | `streaming` | `/data/streaming` |
| Bazarr | `streaming` | `/data/streaming` |
| TQM | `downloads/torrents` | `/data/downloads/torrents` |
| qBittorrent | `downloads/torrents` | `/data/downloads/torrents` |
| SABnzbd | `downloads/usenet/complete` | `/data/downloads/usenet/complete` |

### Before merging the library PR

1. Inspect the NAS dataset tree, exports and client-visible root, including
   hidden entries, symlinks and directly addressable `.zfs/snapshot` paths
   even if not listed. Require only the expected `downloads` and `streaming`
   trees on one filesystem, no staging data or old mountpoint, unexpected
   children, nested datasets or snapshot exposure. Verify ownership, ACLs
   and effective access for all three app identities, including the newly
   writable root. Stop on excess access or missing permissions.
2. Obtain explicit approval for a quiet window and rollout. Verify recoverable
   app state and record the client-only rollback revision, paths, queues,
   jobs and seeds. Hold reconciliation for the three apps and their parents.
   Pause intake and scheduled work, drain imports, injections and hooks;
   track missed events for reconciliation. Keep clients and seeds running.
   Confirm both Arr apps still have `copyUsingHardlinks=true` and cross-seed
   uses strict reflinks. Do not change settings.
3. Only after these gates pass, merge under hold. Coordinate one replacement
   at a time at the merged revision. Confirm readiness and the read-only
   checks below before proceeding. Keep routine work paused until all gates
   pass; allow only explicitly approved test jobs and probes.

### Operator acceptance gates

No write probe, import, injection or recheck is authorized by this plan.
Obtain separate approval first. Use the running app identities and unique,
disposable test paths outside existing jobs. Never overwrite existing files.

1. In each changed container inspect `/proc/self/mountinfo` (fields 1 and 5:
   mount ID and mountpoint). Require one writable NFS library mount at `/data`,
   no mounts below it and the same effective mount ID for both resolved trees
   and test paths. Verify actual ACLs and path visibility. Check both clients'
   staging and completed paths against the mount contract and confirm
   qBittorrent sees `/data/downloads/torrents/cross-seed`.
2. Import a fresh, still-seeding torrent through **each** of Sonarr and Radarr.
   Compare `stat -c '%d:%i %h'` on the original download and imported media
   in that container. Require identical device and inode, at least two links
   on both and continued seeding. Success messages alone can hide copies.
3. In **each** Arr container, use a fresh disposable regular file under
   `/data/downloads/usenet/complete` as `src` and an absent destination `dst`
   in that app's `/data/streaming` tree. Record `stat -c '%d:%i' "$src"`.
   Run `mv --no-copy -n -T -- "$src" "$dst"` and require success, an absent
   source and identical `stat -c '%d:%i' "$dst"`. A skipped move is not a pass.
   This tests completed imports, not staging transfers.
4. In cross-seed run the following twice, with a nonempty disposable `src`
   first under `/data/downloads` and then under `/data/streaming`. Use a
   different absent `dst` under `/data/downloads/torrents/cross-seed` each
   time. Require success, matching contents and distinct inodes.

   ```sh
   node -e 'const fs = require("node:fs");
     const { COPYFILE_FICLONE_FORCE, COPYFILE_EXCL } = fs.constants;
     fs.copyFileSync(process.argv[1], process.argv[2],
       COPYFILE_FICLONE_FORCE | COPYFILE_EXCL)' "$src" "$dst"
   ```

   Active ZFS cloning and four NFSv4.2 CLONE calls with zero reported errors
   do not establish both paths. Like cross-seed 6.13.10, require forced
   cloning; no copy fallback. Verify a real injection and successful
   qBittorrent recheck at the expected save path, with seeding intact.
5. Stop on any failure or fallback. Otherwise reconcile missed hooks against
   job history, replay only missing work, verify queues, paths and seeds,
   then release holds and resume normal work. Do not retroactively relink
   existing copies.

### Library rollback

Keep work quiet and reconciliation held. Preserve files, jobs and seeds;
record any partial imports or injections before retrying. Under approval,
revert only the library PR through GitOps, restore the two original subPath
mounts in all three apps and verify paths, readiness, queues and hooks.
Keep staging on its sibling export. Only after confirming no common library
mount remains may a separately approved staging rollback proceed.

## Separate streaming retirement gate

`/nibbler/media/streaming` is a sibling, not `library/streaming`. Leave it
untouched. Any cleanup requires a full data and dependency inventory, including
backups and consumers of the parent `/nibbler/media` NFS export. Confirm no
consumers remain, verify recovery and obtain explicit separate approval.

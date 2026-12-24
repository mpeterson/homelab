set quiet := true
set shell := ['bash', '-euo', 'pipefail', '-c']

[private]
default:
    @just --list zfs

[doc('Create or restore an emergency reserve on an imported ZFS pool (size in GiB)')]
reserve host pool gib="64": (_reservation host pool "reserve" gib)

[doc('Release emergency space without deleting the reserve dataset')]
unreserve host pool: (_reservation host pool "release" "0")

[private]
_reservation $host $pool $action $gib:
    #!/usr/bin/env bash
    set -euo pipefail
    if [[ ! "$host" =~ ^([a-zA-Z0-9_.-]+@)?[a-zA-Z0-9][a-zA-Z0-9_.-]*$ || ! "$pool" =~ ^[a-zA-Z][a-zA-Z0-9_.:-]*$ ]]; then
      echo "Expected one SSH host and a pool name, not a dataset path" >&2
      exit 1
    fi
    if [[ ! ( "$action" == reserve && "$gib" =~ ^[1-9][0-9]*$ ) && ! ( "$action" == release && "$gib" == 0 ) ]]; then
      echo "Expected reserve with positive whole GiB or release with zero" >&2
      exit 1
    fi

    ssh -- "$host" bash -s -- "$pool" "$action" "$gib" <<'REMOTE'
    set -euo pipefail
    pool=$1
    dataset="$pool/.reserved-space"
    size="${3}G"
    if [[ $2 == release ]]; then size=none; fi
    zfs=(zfs)
    if (( EUID != 0 )); then zfs=(sudo -n zfs); fi

    # A failed lookup (including an inactive NAS peer) must not trigger creation.
    children=$("${zfs[@]}" list -H -d 1 -o name "$pool")
    if grep -Fxq "$dataset" <<<"$children"; then
      properties=$("${zfs[@]}" list -Hp -o type,mountpoint,canmount,refreservation,reservation "$dataset")
      IFS=$'\t' read -r type mountpoint canmount refreservation current <<<"$properties"
      if [[ "$type" != filesystem || "$mountpoint" != none || "$canmount" != off || "$refreservation" != 0 ]]; then
        echo "Refusing to modify unexpected dataset: $dataset" >&2
        exit 1
      fi
      if ! awk -v bytes="$current" -v gib="$3" 'BEGIN { exit bytes != gib * 1073741824 }'; then
        "${zfs[@]}" set "reservation=$size" "$dataset"
      fi
    elif [[ $2 == reserve ]]; then
      "${zfs[@]}" create -o mountpoint=none -o canmount=off -o "reservation=$size" "$dataset"
    else
      echo "No emergency reserve on $pool" >&2
      exit 1
    fi
    "${zfs[@]}" get -H -o name,value reservation "$dataset"
    REMOTE

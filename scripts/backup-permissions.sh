#!/usr/bin/env bash
# M10.1.2 - single Linux owner/group/mode policy for the canonical backup root.
# Source this file; it is not meant to be executed directly.
#
# Policy (Linux only):
#   backup root and tier dirs: operator-owned, group = backend GID,
#                              mode 2750 (setgid, group r-x, no group write)
#   backup artifacts:          mode 0640 (group read, no group write)
#   staging:                   mode 0700 while plaintext exists (caller umask)
#
# The backend container runs as DOCKER_UID:DOCKER_GID and mounts the root
# read-only. Group read is what lets /system/capabilities verify a set; group
# write is never granted, and no private key lives under the backup root.
#
# On non-Linux hosts (Git Bash / NTFS) chgrp/chmod are meaningless and skipped.

backup_is_linux() { [[ "$(uname -s)" == "Linux" ]]; }

backup_group_gid() {
    local gid="${BACKUP_GROUP_GID:-}"
    if [[ -z "$gid" && -n "${BACKUP_CONFIG_FILE:-}" && -f "${BACKUP_CONFIG_FILE}" ]]; then
        gid="$(sed -n 's/^DOCKER_GID=//p' "$BACKUP_CONFIG_FILE" | head -1)"
    fi
    if [[ -z "$gid" && -n "${REPO_ROOT:-}" && -f "$REPO_ROOT/config.env" ]]; then
        gid="$(sed -n 's/^DOCKER_GID=//p' "$REPO_ROOT/config.env" | head -1)"
    fi
    printf '%s\n' "${gid:-1000}"
}

backup_apply_group() {  # <path>...
    backup_is_linux || return 0
    local gid current path
    gid="$(backup_group_gid)"
    for path in "$@"; do
        current="$(stat -c '%g' "$path")" || return 1
        [[ "$current" == "$gid" ]] && continue
        if ! chgrp "$gid" "$path"; then
            echo "ERROR: cannot set backup group $gid on $path" >&2
            echo "       re-run install-local.sh or fix ownership; the API cannot read this otherwise" >&2
            return 1
        fi
    done
}

backup_apply_dir_policy() {  # <dir>...
    backup_is_linux || return 0
    local dir
    for dir in "$@"; do
        backup_apply_group "$dir" || return 1
        chmod 2750 "$dir" || return 1
    done
}

backup_apply_artifact_policy() {  # <file>...
    backup_is_linux || return 0
    local file
    for file in "$@"; do
        backup_apply_group "$file" || return 1
        chmod 0640 "$file" || return 1
    done
}

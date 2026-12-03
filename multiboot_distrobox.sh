#!/bin/sh
set -eu

current_os_file="/etc/multiboot/os-id"
pool_mount="/mnt/multiboot-pool"
projects_dir="/srv/projects"

usage() {
    printf '%s\n' \
        "Usage:" \
        "  multiboot-distrobox list" \
        "  multiboot-distrobox enter <installed-os-id> [--installed-home] [-- command [args...]]" \
        "  multiboot-distrobox remove <installed-os-id>"
}

if [ "$#" -eq 0 ]; then
    usage >&2
    exit 2
fi

action="$1"
if [ "$action" = "help" ] || [ "$action" = "--help" ] || [ "$action" = "-h" ]; then
    usage
    exit 0
fi

if [ "$(id -u)" -eq 0 ]; then
    echo "Run multiboot-distrobox as the initial user, not root." >&2
    exit 1
fi

if [ ! -r "$current_os_file" ]; then
    echo "Missing current OS identity. Run the Distrobox setup maintenance action first." >&2
    exit 1
fi
current_os_id="$(cat "$current_os_file")"

ensure_pool_mounted() {
    if ! awk -v mount="$pool_mount" '$2 == mount { found=1 } END { exit !found }' /proc/mounts; then
        sudo mount "$pool_mount"
    fi
}

os_image() {
    os_id="$1"
    os_root="$pool_mount/$os_id/@"
    [ -d "$os_root" ] || return 1
    case "$os_id" in
        fedora_*)
            family="Fedora"
            version="$(awk -F= '$1 == "VERSION_ID" { gsub(/"/, "", $2); print $2; exit }' "$os_root/etc/os-release")"
            [ "$version" ] || return 1
            image="registry.fedoraproject.org/fedora:$version"
            ;;
        debian_*)
            family="Debian"
            version="$(awk -F= '$1 == "VERSION_CODENAME" { gsub(/"/, "", $2); print $2; exit }' "$os_root/etc/os-release")"
            [ "$version" ] || return 1
            image="docker.io/library/debian:$version"
            ;;
        alpine_*)
            family="Alpine"
            version="$(cut -d. -f1,2 "$os_root/etc/alpine-release")"
            [ "$version" ] || return 1
            image="docker.io/library/alpine:$version"
            ;;
        *)
            return 1
            ;;
    esac
}

list_targets() {
    ensure_pool_mounted
    found=0
    for os_root in "$pool_mount"/*/@; do
        [ -d "$os_root" ] || continue
        os_id="${os_root%/@}"
        os_id="${os_id##*/}"
        [ "$os_id" != "$current_os_id" ] || continue
        if os_image "$os_id"; then
            printf '  %-18s %s (%s)\n' "$os_id" "$family" "$image"
            found=1
        fi
    done
    if [ "$found" -eq 0 ]; then
        printf 'No other installed supported OS is available in the pool.\n'
    fi
}

validate_target_os() {
    target_os_id="$1"
    case "$target_os_id" in
        ""|*[!A-Za-z0-9_-]*)
            echo "Invalid installed OS ID: $target_os_id" >&2
            exit 2
            ;;
    esac
    [ "$target_os_id" != "$current_os_id" ] || {
        echo "Refusing to run the currently booted OS '$current_os_id' in a container." >&2
        exit 1
    }
    os_image "$target_os_id" || {
        echo "OS '$target_os_id' is not an installed supported OS in the pool." >&2
        exit 1
    }
    target_os_root="$pool_mount/$target_os_id/@"
}

target_container() {
    validate_target_os "$1"
    use_installed_home="$2"
    if [ "$use_installed_home" -eq 1 ]; then
        target_username="$(awk -F: '$3 == 1000 { print $1; exit }' "$target_os_root/etc/passwd")"
        [ "$target_username" ] || {
            echo "Could not find the initial user (UID 1000) in '$target_os_id'." >&2
            exit 1
        }
        target_home="$pool_mount/$target_os_id/@home/$target_username"
        [ -d "$target_home" ] || {
            echo "Target home directory is missing: $target_home" >&2
            exit 1
        }
        container_name="multiboot-$target_os_id-installed-home"
    else
        container_name="multiboot-$target_os_id"
    fi
}

ensure_container() {
    ensure_pool_mounted
    target_container "$1" "$2"
    if ! podman container exists "$container_name" >/dev/null 2>&1; then
        if [ "$use_installed_home" -eq 1 ]; then
            DBX_CONTAINER_MANAGER=podman distrobox create \
                --name "$container_name" \
                --image "$image" \
                --home "$target_home" \
                --volume "$projects_dir:$projects_dir:rw,z" \
                --yes \
                --no-entry
        else
            DBX_CONTAINER_MANAGER=podman distrobox create \
                --name "$container_name" \
                --image "$image" \
                --volume "$projects_dir:$projects_dir:rw,z" \
                --yes \
                --no-entry
        fi
    fi
}

case "$action" in
    list)
        [ "$#" -eq 1 ] || { usage >&2; exit 2; }
        list_targets
        ;;
    enter)
        [ "$#" -ge 2 ] || { usage >&2; exit 2; }
        target_os_id="$2"
        shift 2
        use_installed_home=0
        while [ "$#" -gt 0 ]; do
            case "$1" in
                --installed-home)
                    [ "$use_installed_home" -eq 0 ] || { usage >&2; exit 2; }
                    use_installed_home=1
                    shift
                    ;;
                --)
                    shift
                    break
                    ;;
                *)
                    echo "Unknown enter option: $1" >&2
                    usage >&2
                    exit 2
                    ;;
            esac
        done
        ensure_container "$target_os_id" "$use_installed_home"
        if [ "$#" -gt 0 ]; then
            DBX_CONTAINER_MANAGER=podman distrobox enter --name "$container_name" -- "$@"
        else
            DBX_CONTAINER_MANAGER=podman distrobox enter --name "$container_name"
        fi
        ;;
    remove)
        [ "$#" -eq 2 ] || { usage >&2; exit 2; }
        ensure_pool_mounted
        validate_target_os "$2"
        removed=0
        for container_name in "multiboot-$target_os_id" "multiboot-$target_os_id-installed-home"; do
            if podman container exists "$container_name" >/dev/null 2>&1; then
                DBX_CONTAINER_MANAGER=podman distrobox rm --force "$container_name"
                removed=1
            fi
        done
        [ "$removed" -eq 1 ] || {
            echo "No Distrobox container exists for '$target_os_id'." >&2
            exit 1
        }
        ;;
    *)
        usage >&2
        exit 2
        ;;
esac

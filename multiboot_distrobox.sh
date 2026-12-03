#!/bin/sh
set -eu

current_os_file="/etc/multiboot/os-id"
pool_mount="/mnt/multiboot-pool"
projects_dir="/srv/projects"

usage() {
    printf '%s\n' \
        "Usage:" \
        "  multiboot-distrobox list [--live-root]" \
        "  multiboot-distrobox enter <installed-os-id> [--live-root | --installed-home] [-- command [args...]]" \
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
[ "$current_os_id" ] || {
    echo "Current OS identity is empty. Run the Distrobox setup maintenance action again." >&2
    exit 1
}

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
    live_root_listing="$1"
    ensure_pool_mounted
    found=0
    for os_root in "$pool_mount"/*/@; do
        [ -d "$os_root" ] || continue
        os_id="${os_root%/@}"
        os_id="${os_id##*/}"
        if [ "$live_root_listing" -eq 1 ] && [ "$os_id" = "$current_os_id" ]; then
            continue
        fi
        if os_image "$os_id"; then
            if [ "$live_root_listing" -eq 1 ]; then
                printf '  %-18s %s (installed root; write-through)\n' "$os_id" "$family"
            else
                printf '  %-18s %s (%s)\n' "$os_id" "$family" "$image"
            fi
            found=1
        fi
    done
    if [ "$found" -eq 0 ]; then
        if [ "$live_root_listing" -eq 1 ]; then
            printf 'No other installed supported OS is available in the pool.\n'
        else
            printf 'No installed supported OS is available in the pool.\n'
        fi
    fi
}

validate_os_id() {
    target_os_id="$1"
    case "$target_os_id" in
        ""|*[!A-Za-z0-9_-]*)
            echo "Invalid installed OS ID: $target_os_id" >&2
            exit 2
            ;;
    esac
}

validate_target_os() {
    validate_os_id "$1"
    target_mode="$2"
    case "$target_mode" in
        image) ;;
        live)
            [ "$target_os_id" != "$current_os_id" ] || {
                echo "Live-root mode cannot target the currently booted OS." >&2
                exit 1
            }
            ;;
        any) ;;
        *)
            echo "Invalid target validation mode: $target_mode" >&2
            exit 2
            ;;
    esac
    os_image "$target_os_id" || {
        echo "OS '$target_os_id' is not an installed supported OS in the pool." >&2
        exit 1
    }
    target_os_root="$pool_mount/$target_os_id/@"
}

target_container() {
    validate_target_os "$1" image
    use_installed_home="$2"
    if [ "$use_installed_home" -eq 1 ]; then
        initial_user_file="$target_os_root/etc/multiboot/initial-user"
        [ -r "$initial_user_file" ] || {
            echo "Initial-user metadata is missing for '$target_os_id'; run Distrobox setup from maintenance." >&2
            exit 1
        }
        target_username="$(cat "$initial_user_file")"
        [ "$target_username" ] || {
            echo "Initial-user metadata is empty for '$target_os_id'." >&2
            exit 1
        }
        case "$target_username" in
            ""|.|..|*[!A-Za-z0-9_.-]*)
                echo "Invalid initial username in '$target_os_id'." >&2
                exit 1
                ;;
        esac
        target_uid="$(awk -F: -v username="$target_username" '$1 == username { print $3; exit }' "$target_os_root/etc/passwd")"
        case "$target_uid" in
            0|*[!0-9]*|"")
                echo "Initial user '$target_username' is missing from '$target_os_id'." >&2
                exit 1
                ;;
        esac
        host_uid="$(id -u)"
        [ "$target_uid" = "$host_uid" ] || {
            echo "Cannot mount '$target_username' home (UID $target_uid) in rootless Distrobox: host UID is $host_uid." >&2
            echo "Use the default host home or make the UID values match." >&2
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

run_live_root() {
    ensure_pool_mounted
    validate_target_os "$1" live
    shift

    target_shell="$(awk -F: '$3 == 0 { print $7; exit }' "$target_os_root/etc/passwd")"
    target_home="$pool_mount/$target_os_id/@home"
    [ -d "$target_home" ] || {
        echo "Target home subvolume is missing: $target_home" >&2
        exit 1
    }
    [ -d "$target_os_root/root" ] || {
        echo "Root home directory is missing in '$target_os_id'." >&2
        exit 1
    }
    for subvolume in @snapshots @var_log @var_cache @var_tmp; do
        [ -d "$pool_mount/$target_os_id/$subvolume" ] || {
            echo "Required installed-root subvolume is missing: $pool_mount/$target_os_id/$subvolume" >&2
            exit 1
        }
    done
    [ -d "$pool_mount/shared/@projects" ] || {
        echo "Shared projects subvolume is missing: $pool_mount/shared/@projects" >&2
        exit 1
    }
    case "$target_shell" in
        /*) ;;
        *) target_shell="/bin/sh" ;;
    esac
    [ -x "$target_os_root$target_shell" ] || target_shell="/bin/sh"
    [ -x "$target_os_root$target_shell" ] || {
        echo "No usable login shell was found in '$target_os_id'." >&2
        exit 1
    }

    if [ "$#" -eq 0 ]; then
        set -- "$target_shell" -l
    fi

    printf '%s\n' \
        "WARNING: --live-root runs a rootful container against '$target_os_id' and writes directly to its installed root." \
        "SELinux labeling is disabled for this container."
    live_container_name="multiboot-live-$target_os_id"
    if sudo podman container exists "$live_container_name" >/dev/null 2>&1; then
        echo "A live-root session already exists for '$target_os_id'; remove it before starting another." >&2
        exit 1
    fi
    run_live_root_podman "$@"
}

run_live_root_podman() {
    if [ -t 0 ] && [ -t 1 ]; then
        sudo podman run --rm --interactive --tty \
            --name "$live_container_name" \
            --rootfs "$target_os_root" \
            --env HOME=/root \
            --workdir /root \
            --security-opt label=disable \
            --volume "$target_home:/home:rw" \
            --volume "$pool_mount/$target_os_id/@snapshots:/.snapshots:rw" \
            --volume "$pool_mount/$target_os_id/@var_log:/var/log:rw" \
            --volume "$pool_mount/$target_os_id/@var_cache:/var/cache:rw" \
            --volume "$pool_mount/$target_os_id/@var_tmp:/var/tmp:rw" \
            --volume "$pool_mount/shared/@projects:/srv/projects:rw" \
            "$@"
    else
        sudo podman run --rm --interactive \
            --name "$live_container_name" \
            --rootfs "$target_os_root" \
            --env HOME=/root \
            --workdir /root \
            --security-opt label=disable \
            --volume "$target_home:/home:rw" \
            --volume "$pool_mount/$target_os_id/@snapshots:/.snapshots:rw" \
            --volume "$pool_mount/$target_os_id/@var_log:/var/log:rw" \
            --volume "$pool_mount/$target_os_id/@var_cache:/var/cache:rw" \
            --volume "$pool_mount/$target_os_id/@var_tmp:/var/tmp:rw" \
            --volume "$pool_mount/shared/@projects:/srv/projects:rw" \
            "$@"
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
        if [ "$#" -eq 1 ]; then
            list_targets 0
        elif [ "$#" -eq 2 ] && [ "$2" = "--live-root" ]; then
            list_targets 1
        else
            usage >&2
            exit 2
        fi
        ;;
    enter)
        [ "$#" -ge 2 ] || { usage >&2; exit 2; }
        target_os_id="$2"
        shift 2
        use_installed_home=0
        use_live_root=0
        while [ "$#" -gt 0 ]; do
            case "$1" in
                --installed-home)
                    [ "$use_installed_home" -eq 0 ] && [ "$use_live_root" -eq 0 ] || { usage >&2; exit 2; }
                    use_installed_home=1
                    shift
                    ;;
                --live-root)
                    [ "$use_live_root" -eq 0 ] && [ "$use_installed_home" -eq 0 ] || { usage >&2; exit 2; }
                    use_live_root=1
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
        if [ "$use_live_root" -eq 1 ]; then
            run_live_root "$target_os_id" "$@"
        else
            ensure_container "$target_os_id" "$use_installed_home"
            if [ "$#" -gt 0 ]; then
                DBX_CONTAINER_MANAGER=podman distrobox enter --name "$container_name" -- "$@"
            else
                DBX_CONTAINER_MANAGER=podman distrobox enter --name "$container_name"
            fi
        fi
        ;;
    remove)
        [ "$#" -eq 2 ] || { usage >&2; exit 2; }
        ensure_pool_mounted
        validate_os_id "$2"
        removed=0
        for container_name in "multiboot-$target_os_id" "multiboot-$target_os_id-installed-home"; do
            if podman container exists "$container_name" >/dev/null 2>&1; then
                DBX_CONTAINER_MANAGER=podman distrobox rm --force "$container_name"
                removed=1
            fi
        done
        live_container_name="multiboot-live-$target_os_id"
        if sudo podman container exists "$live_container_name" >/dev/null 2>&1; then
            sudo podman rm --force "$live_container_name"
            removed=1
        fi
        [ "$removed" -eq 1 ] || {
            echo "No managed container exists for '$target_os_id'." >&2
            exit 1
        }
        ;;
    *)
        usage >&2
        exit 2
        ;;
esac

#!/bin/sh
set -eu

if [ "$#" -ne 2 ]; then
    printf '%s\n' 'Usage: run-trial.sh ABSOLUTE_JAIL_PATH ABSOLUTE_RUNNER_PATH' >&2
    exit 2
fi
jail=$1
runner=$2
case "$jail" in /*) ;; *) exit 2 ;; esac
case "$runner" in /*) ;; *) exit 2 ;; esac
test -d "$jail"
test -x "$runner"
test -x "$jail$runner"
exec systemd-run --quiet --wait --pipe --collect \
    --property=DynamicUser=yes \
    --property=NoNewPrivileges=yes \
    --property=PrivateNetwork=yes \
    --property=PrivateDevices=yes \
    --property="RootDirectory=$jail" \
    --property=ProtectSystem=strict \
    --property=InaccessiblePaths=+/proc \
    --property=WorkingDirectory=/ \
    --property=ProtectHome=yes \
    --property=RestrictNamespaces=yes \
    --property=RestrictAddressFamilies=AF_UNIX \
    --property=LimitCORE=0 \
    --property=MemoryMax=64M \
    --property=MemorySwapMax=0 \
    --property=TasksMax=16 \
    --property=CPUQuota=100% \
    --property=RuntimeMaxSec=5s \
    "$runner"

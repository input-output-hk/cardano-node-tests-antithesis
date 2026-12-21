#!/bin/sh

key=/configs/keys/bls.skey
state=/p1-bls-rotation
child=

key_hash() {
    sha256sum "$key" | cut -d' ' -f1
}

shutdown() {
    if [ -n "$child" ] && kill -0 "$child" 2>/dev/null; then
        kill -TERM "$child"
        wait "$child" || true
    fi
    exit 0
}

trap shutdown TERM INT

current_hash=$(key_hash) || exit 1
while :; do
    current_hash=$(key_hash) || exit 1
    /usr/local/bin/cardano-node "$@" &
    child=$!
    changed=0
    sleep 10
    if ! kill -0 "$child" 2>/dev/null; then
        if wait "$child"; then
            exit 0
        else
            exit $?
        fi
    fi
    printf '%s\n' "$current_hash" > "$state/loaded-key.sha256.tmp"
    mv "$state/loaded-key.sha256.tmp" "$state/loaded-key.sha256"
    while kill -0 "$child" 2>/dev/null; do
        sleep 1
        next_hash=$(key_hash) || exit 1
        if [ "$next_hash" != "$current_hash" ]; then
            kill -TERM "$child"
            wait "$child" || true
            child=
            changed=1
            break
        fi
    done
    if [ "$changed" -eq 1 ]; then
        continue
    fi
    if wait "$child"; then
        exit 0
    else
        exit $?
    fi
done

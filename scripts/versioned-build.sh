#!/bin/bash
set -euo pipefail

build_root="$1/builds"
source_root="$2"
shift 2
mkdir -p "$build_root"

build=0
for record in "$build_root"/[0-9]*; do
    number="${record##*/}"
    if [[ "$number" =~ ^[1-9][0-9]{0,14}$ ]] && (( number > build )); then
        build="$number"
    fi
done
build=$((build + 1))

built_at="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
revision=""
working_tree=""
if [[ -e "$source_root/.git" ]]; then
    revision="$(git -C "$source_root" rev-parse --short=12 HEAD 2>/dev/null || true)"
    working_tree="$(git --no-optional-locks -C "$source_root" status --porcelain 2>/dev/null || true)"
fi

# Reserve the number once, even if the build fails or another build begins concurrently.
until (set -o noclobber; printf '%s\t%s\n' "$built_at" "$revision" >"$build_root/$build") 2>/dev/null; do
    if [[ ! -f "$build_root/$build" ]]; then
        echo "build: cannot reserve build number in $build_root" >&2
        exit 1
    fi
    build=$((build + 1))
done

echo "CARLO build #$build"
export VITE_CARLO_BUILD_NUMBER="$build"
export VITE_CARLO_BUILD_TIME="$built_at"
export VITE_CARLO_BUILD_REVISION="$revision"
export VITE_CARLO_BUILD_DIRTY="${working_tree:+1}"
exec "$@"

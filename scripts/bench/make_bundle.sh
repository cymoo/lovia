#!/bin/sh
# Pack each agent with its dependencies and a Python of its own for the
# benchmark containers (Linux x86-64, glibc): this checkout's lovia, and
# mini-swe-agent as the control. Needs uv; runs on any host.
#   make_bundle.sh [lovia|mini]...   (default: both)
set -eu

here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../.." && pwd)
out="$here/build"
py=cpython-3.12-linux-x86_64-gnu
mini=3.1.0

mkdir -p "$out"
stage=$(mktemp -d "$out/stage.XXXXXX")
trap 'rm -rf "$stage"' EXIT

uv python install --no-bin --install-dir "$stage/pythons" "$py"
# The versioned directory; uv also leaves a symlink to it under the short name.
python=$(find "$stage/pythons" -mindepth 1 -maxdepth 1 -type d -name 'cpython-3.12.*')

# bundle <name> <version> <requirement>...
bundle() {
    name=$1 version=$2
    shift 2
    mkdir "$stage/$name"
    cp -R "$python" "$stage/$name/python"
    uv pip install --quiet --python-platform x86_64-manylinux_2_28 --python-version 3.12 \
        --only-binary :all: --target "$stage/$name/python/lib/python3.12/site-packages" "$@"
    echo "$version" > "$stage/$name/VERSION"
    if [ "$name" = lovia ]; then cp "$here/run_lovia.py" "$stage/$name/"; fi
    # macOS metadata would only make GNU tar warn.
    COPYFILE_DISABLE=1 tar -czf "$out/$name-bundle.tar.gz" -C "$stage/$name" .
    echo "$out/$name-bundle.tar.gz ($version)"
}

for agent in ${*:-lovia mini}; do
    case $agent in
    lovia)
        uv build --wheel --quiet --out-dir "$stage/wheel" "$repo"
        bundle lovia "$(git -C "$repo" describe --always --dirty --tags)" "$stage"/wheel/lovia-*.whl
        ;;
    # The extras are the ones Harbor's own installer adds.
    mini) bundle mini "$mini" "mini-swe-agent==$mini" 'litellm[mcp]' orjson fastapi ;;
    *) echo "unknown agent: $agent" >&2 && exit 2 ;;
    esac
done

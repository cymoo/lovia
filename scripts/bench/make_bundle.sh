#!/bin/sh
# Pack each agent with its dependencies and a Python of its own for the
# benchmark containers (Linux x86-64, glibc): this checkout's lovia,
# mini-swe-agent as the control, and OpenCode and Pi, which bring a Node or a
# binary instead of a Python. Needs uv, and npm for the last two; runs on any host.
#   make_bundle.sh [lovia|mini|opencode|pi]...   (default: lovia mini)
set -eu

here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../.." && pwd)
out="$here/build"
py=cpython-3.12-linux-x86_64-gnu
mini=3.1.0
opencode=1.19.6
pi=1.12.0
node=v22.24.0

mkdir -p "$out"
stage=$(mktemp -d "$out/stage.XXXXXX")
trap 'rm -rf "$stage"' EXIT

pack() {
    # macOS metadata would only make GNU tar warn.
    COPYFILE_DISABLE=1 tar -czf "$out/$1-bundle.tar.gz" -C "$stage/$1" .
    echo "$out/$1-bundle.tar.gz ($(cat "$stage/$1/VERSION"))"
}

# npm_bundle <name> <version> <package> [npm option]: its Linux files, in the bundle's root
npm_bundle() {
    mkdir -p "$stage/$1/bin"
    npm install --silent --ignore-scripts --no-audit --no-fund \
        --os=linux --cpu=x64 --libc=glibc --prefix "$stage/$1" ${4:-} "$3@$2"
    echo "$2" > "$stage/$1/VERSION"
}

# bundle <name> <version> <requirement>...
bundle() {
    name=$1 version=$2
    shift 2
    uv python install --no-bin --install-dir "$stage/pythons" "$py"
    # The versioned directory; uv also leaves a symlink to it under the short name.
    python=$(find "$stage/pythons" -mindepth 1 -maxdepth 1 -type d -name 'cpython-3.12.*')
    mkdir "$stage/$name"
    cp -R "$python" "$stage/$name/python"
    uv pip install --quiet --python-platform x86_64-manylinux_2_28 --python-version 3.12 \
        --only-binary :all: --target "$stage/$name/python/lib/python3.12/site-packages" "$@"
    echo "$version" > "$stage/$name/VERSION"
    if [ "$name" = lovia ]; then cp "$here/run_lovia.py" "$stage/$name/"; fi
    pack "$name"
}

for agent in ${*:-lovia mini}; do
    case $agent in
    lovia)
        uv build --wheel --quiet --out-dir "$stage/wheel" "$repo"
        bundle lovia "$(git -C "$repo" describe --always --dirty --tags)" "lovia[web] @ file://$(echo "$stage"/wheel/lovia-*.whl)"
        ;;
    # The extras are the ones Harbor's own installer adds.
    mini) bundle mini "$mini" "mini-swe-agent==$mini" 'litellm[mcp]' orjson fastapi ;;
    opencode)
        # opencode-ai is only a launcher for this binary, which npm refuses to
        # install by name on another platform unless forced.
        npm_bundle opencode "$opencode" opencode-linux-x64 --force
        ln -s ../node_modules/opencode-linux-x64/bin/opencode "$stage/opencode/bin/opencode"
        pack opencode
        ;;
    pi)
        npm_bundle pi "$pi" @earendil-works/pi-coding-agent
        ln -s ../node_modules/.bin/pi "$stage/pi/bin/pi"
        curl -sSfL "https://nodejs.org/dist/$node/node-$node-linux-x64.tar.gz" |
            tar -xzf - -C "$stage/pi/bin" --strip-components=2 "node-$node-linux-x64/bin/node"
        pack pi
        ;;
    *) echo "unknown agent: $agent" >&2 && exit 2 ;;
    esac
done

#!/bin/sh
set -eu

app_home=${MY_HANDWRITING_HOME:-"$HOME/.my-handwriting"}
bin=${MY_HANDWRITING_BIN:-"$HOME/.local/bin"}
app="$app_home/app"
mkdir -p "$app_home" "$bin"
stage=$(mktemp -d "$app_home/install.XXXXXX")
cleanup() {
    if [ -e "$stage/previous" ] && [ ! -e "$app" ]; then
        mv "$stage/previous" "$app" || return
    fi
    rm -rf "$stage"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

if [ -x "$bin/uv" ]; then
    uv_bin="$bin/uv"
elif command -v uv >/dev/null 2>&1; then
    uv_bin=$(command -v uv)
else
    printf '%s\n' 'Installing uv to start My Handwriting…'
    curl -fsSL https://astral.sh/uv/install.sh -o "$stage/uv-install.sh"
    UV_INSTALL_DIR="$bin" UV_NO_MODIFY_PATH=1 sh "$stage/uv-install.sh"
    uv_bin="$bin/uv"
fi

printf '%s\n' 'Installing My Handwriting…'
mkdir "$stage/app"
if [ -n "${MY_HANDWRITING_SOURCE:-}" ]; then
    for item in server.py handwriting.py shapes.npz web run run.cmd install.sh install.ps1; do
        cp -R "$MY_HANDWRITING_SOURCE/$item" "$stage/app/"
    done
else
    curl -fsSL https://github.com/HaseebUllahButt/my-handwriting/archive/refs/heads/main.tar.gz -o "$stage/source.tar.gz"
    tar -xzf "$stage/source.tar.gz" --strip-components=1 -C "$stage/app"
fi
if [ ! -f "$stage/app/server.py" ] || [ ! -f "$stage/app/handwriting.py" ] ||
    [ ! -f "$stage/app/shapes.npz" ] || [ ! -f "$stage/app/web/index.html" ]; then
    printf '%s\n' 'The download is incomplete. Run the install command again.' >&2
    exit 1
fi
if [ -e "$app" ]; then
    mv "$app" "$stage/previous"
fi
mv "$stage/app" "$app"

cat > "$bin/my-handwriting" <<'LAUNCHER'
#!/bin/sh
set -eu
app=${MY_HANDWRITING_HOME:-"$HOME/.my-handwriting"}/app
bin=${MY_HANDWRITING_BIN:-"$HOME/.local/bin"}
if [ -x "$bin/uv" ]; then
    uv_bin="$bin/uv"
elif command -v uv >/dev/null 2>&1; then
    uv_bin=uv
else
    printf '%s\n' 'Install uv first:' 'curl -fsSL https://astral.sh/uv/install.sh | sh' >&2
    exit 1
fi
cd "$app"
exec "$uv_bin" run --offline server.py "$@"
LAUNCHER
chmod +x "$bin/my-handwriting"

if command -v my-handwriting >/dev/null 2>&1; then
    printf '%s\n' 'Next time, run my-handwriting.'
else
    printf '%s\n' "Next time, run $bin/my-handwriting."
fi
printf '%s\n' 'Opening My Handwriting. Keep this window open while you use it.'
cd "$app"
cleanup
trap - EXIT HUP INT TERM
exec "$uv_bin" run server.py "$@"

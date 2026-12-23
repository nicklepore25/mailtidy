#!/usr/bin/env bash
# mailtidy installer and launcher.
#   curl -fsSL https://raw.githubusercontent.com/nicklepore25/mailtidy/main/install.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/nicklepore25/mailtidy/main/install.sh | bash -s undo
# Everything lives in ~/.mailtidy. To remove it all: rm -rf ~/.mailtidy
set -euo pipefail

REPO_RAW="https://raw.githubusercontent.com/nicklepore25/mailtidy/main"
DIR="$HOME/.mailtidy"
BIN="$DIR/bin"
mkdir -p "$BIN"

# uv supplies a modern Python and the Anthropic SDK, without touching the system Python.
if ! command -v uv >/dev/null 2>&1 && [ ! -x "$BIN/uv" ]; then
  echo "Setting up (one time, about a minute)..."
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$BIN" UV_NO_MODIFY_PATH=1 sh >/dev/null
fi
UV="$(command -v uv || echo "$BIN/uv")"

curl -fsSL "$REPO_RAW/mailtidy.py" -o "$DIR/mailtidy.py.new"
mv "$DIR/mailtidy.py.new" "$DIR/mailtidy.py"

# Leave a short command behind so later runs don't need the long line.
cat > "$BIN/mailtidy" <<EOF
#!/usr/bin/env bash
exec "$UV" run --quiet --script "$DIR/mailtidy.py" "\$@"
EOF
chmod +x "$BIN/mailtidy"

# stdin is the curl pipe, so read answers from the keyboard instead.
if (exec </dev/tty) 2>/dev/null; then
  exec "$UV" run --quiet --script "$DIR/mailtidy.py" "$@" </dev/tty
fi
echo "Installed. Open Terminal and run: $BIN/mailtidy"

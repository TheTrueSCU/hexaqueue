#!/usr/bin/env bash
set -euo pipefail

RULES_DIR="${HEXAQUEUE_YARA_RULES_DIR:-/home/ubuntu/.config/hexaqueue/yara-rules}"
UV_BIN="${UV_BIN:-/home/ubuntu/.local/bin/uv}"
REPO_DIR="${HEXAQUEUE_REPO_DIR:-/home/ubuntu/hexaqueue}"
STAGE_DIR="$(mktemp -d)"
trap 'rm -rf "$STAGE_DIR"' EXIT

mkdir -p "$RULES_DIR"
curl -fsSL \
  "https://github.com/YARAHQ/yara-forge/releases/latest/download/yara-forge-rules-core.zip" \
  -o "$STAGE_DIR/yara-forge-rules-core.zip"

python3 -c "
import sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as zf:
    zf.extractall(sys.argv[2])
" "$STAGE_DIR/yara-forge-rules-core.zip" "$STAGE_DIR/extracted"

CORE_YAR="$(find "$STAGE_DIR/extracted" -type f \( -name '*.yar' -o -name '*.yara' \) | head -n 1)"
if [ -z "$CORE_YAR" ]; then
    echo "ERROR: No .yar/.yara file found in yara-forge-rules-core.zip" >&2
    exit 1
fi

cp "$CORE_YAR" "$STAGE_DIR/yara-forge-core.yar"
"$UV_BIN" run --directory "$REPO_DIR" python -c "
import pathlib, sys, yara_x
rules_dir = pathlib.Path(sys.argv[1])
staged = pathlib.Path(sys.argv[2])
compiler = yara_x.Compiler()
paths = sorted(p for p in rules_dir.glob('*.yar*') if p.name != 'yara-forge-core.yar')
paths.append(staged)
for idx, path in enumerate(paths):
    compiler.new_namespace(f'ns_{idx}')
    compiler.add_source(path.read_text(encoding='utf-8', errors='replace'))
compiler.build()
print(f'YARA-X compile check OK ({len(paths)} file(s))')
" "$RULES_DIR" "$STAGE_DIR/yara-forge-core.yar"

mv "$STAGE_DIR/yara-forge-core.yar" "$RULES_DIR/yara-forge-core.yar"
chmod 0644 "$RULES_DIR/yara-forge-core.yar"
echo "Updated $RULES_DIR/yara-forge-core.yar"

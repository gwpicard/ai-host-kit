#!/bin/sh
# Renders assets/og.png (1200 x 630) and assets/hero.png (1920 x 960) from .agents/brand/social-image.html with headless Chrome.
# Usage, from the repository root: .agents/tools/render-brand-images.sh
# Set CHROME to the browser binary when it is not at the macOS default path.
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
chrome=${CHROME:-"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"}
font_dir="$root/.agents/tmp/brand-font"
font="$font_dir/package/files/host-grotesk-latin-wght-normal.woff2"

if [ ! -f "$font" ]; then
	mkdir -p "$font_dir"
	: > "$font_dir/npm-global.npmrc"
	npm pack @fontsource-variable/host-grotesk@5.3.1 --ignore-scripts \
		--userconfig /dev/null --globalconfig "$font_dir/npm-global.npmrc" \
		--cache "$root/.agents/tmp/npm-cache" --pack-destination "$font_dir"
	python3 - "$font_dir/fontsource-variable-host-grotesk-5.3.1.tgz" <<'PY'
import base64
import hashlib
from pathlib import Path
import sys

expected = 'sha512-tIMo3xWZ8VIZTXdnD7RGBTb4AuiyGOeoyaMLAbPu1bH1hM4mH9HZTHRv3rvg6HsJ3TTHTpKqdKafV+tmN74GAg=='
actual = 'sha512-' + base64.b64encode(hashlib.sha512(Path(sys.argv[1]).read_bytes()).digest()).decode('ascii')
if actual != expected:
    sys.exit('Host Grotesk integrity mismatch: refusing to unpack the font.')
print('Verified Host Grotesk 5.3.1 tarball integrity.')
PY
	tar -xzf "$font_dir/fontsource-variable-host-grotesk-5.3.1.tgz" -C "$font_dir"
	if [ ! -f "$font" ]; then
		echo "Host Grotesk is missing after unpacking: $font" >&2
		exit 1
	fi
fi

if [ ! -x "$chrome" ]; then
	echo "Chrome not found at $chrome: set CHROME to its binary." >&2
	exit 1
fi
mkdir -p "$root/.agents/tmp" "$root/assets"
profile=$(mktemp -d "$root/.agents/tmp/brand-chrome.XXXXXX")
trap 'rm -rf "$profile"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# render <output> <width> <height> <device scale> <query> <pixel width> <pixel height>
render() {
	log="$root/.agents/tmp/brand-$(basename "$1" .png)-chrome.log"
	rm -f "$1"
	if ! "$chrome" --headless=new --disable-gpu --hide-scrollbars --allow-file-access-from-files \
		--user-data-dir="$profile" --force-device-scale-factor="$4" --window-size="$2,$3" \
		--virtual-time-budget=5000 --screenshot="$1" "file://$root/.agents/brand/social-image.html?$5" 2>"$log"; then
		echo "Chrome failed to render $1. See $log" >&2
		exit 1
	fi
	if ! python3 - "$1" "$6" "$7" <<'PY'
from pathlib import Path
import struct
import sys

path = Path(sys.argv[1])
if not path.is_file():
    sys.exit(f'Render failed: PNG was not created: {path}')
data = path.read_bytes()
if len(data) < 24 or data[:8] != b'\x89PNG\r\n\x1a\n' or data[8:16] != b'\x00\x00\x00\rIHDR':
    sys.exit(f'Render failed: invalid PNG IHDR: {path}')
size = struct.unpack('>II', data[16:24])
expected = (int(sys.argv[2]), int(sys.argv[3]))
if size != expected:
    sys.exit(f'Render failed: {path} is {size[0]}x{size[1]}, expected {expected[0]}x{expected[1]}.')
PY
	then
		echo "PNG verification failed. See $log" >&2
		exit 1
	fi
	echo "Wrote $1"
}

render "$root/assets/og.png" 1200 630 1 'w=1200&h=630&k=1&dw=470' 1200 630
render "$root/assets/hero.png" 1280 640 1.5 'w=1280&h=640&k=1.04&dw=500' 1920 960

python3 - "$root/assets/og.png" "$root/assets/hero.png" <<'PY'
import hashlib
from pathlib import Path
import sys

for name in sys.argv[1:]:
    path = Path(name)
    print(f'{hashlib.sha256(path.read_bytes()).hexdigest()}  assets/{path.name}')
PY

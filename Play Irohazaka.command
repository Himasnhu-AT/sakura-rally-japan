#!/bin/zsh
# Starts a free roam of the Irohazaka place pack (docs/JAPAN.md: one region compiled ahead, in
# assets/maps/irohazaka/) with Summer Engine, or with Godot 4.7 when Summer is not installed in
# /Applications. Build the pack first: tools/mapgen/japan.py --place irohazaka.
# "Play Japan.command" drives the same roads, and any others, from sheets built on demand.
set -eu
project_dir="${0:A:h}"
if [[ ! -f "$project_dir/assets/maps/irohazaka/map.json" ]]; then
	echo "No Irohazaka pack yet. Build it: uv run --with numpy --with pillow python tools/mapgen/japan.py --place irohazaka" >&2
	exit 1
fi
for engine in /Applications/Summer.app/Contents/MacOS/Summer /Applications/Godot.app/Contents/MacOS/Godot; do
	if [[ -x $engine ]]; then
		exec "$engine" --path "$project_dir" -- --pack=irohazaka
	fi
done
echo "Sakura Rally needs Summer Engine or Godot 4.7 in /Applications." >&2
exit 1

#!/bin/zsh
# Starts a free roam anywhere in Japan (docs/JAPAN.md) with Summer Engine, or with Godot 4.7 when
# Summer is not installed in /Applications. The maps live in assets/maps/japan (sheets built so
# far, and the data new ones are built from); a place not built yet is built on the first visit
# (the compiler runs: uv is needed). In the game: F is a free camera, Esc gives up a long build.
#
#   "Play Japan.command"                 Irohazaka
#   "Play Japan.command" hakone          a named place: irohazaka chuzenji haruna hakone tokyo kyoto aso bihoro
#   "Play Japan.command" 35.36,138.73    a latitude and longitude
#   add "stream" to also serve the picture to a browser at http://localhost:8930/ (the game
#   prints the address: it takes the next free ports when those are in use)
set -eu
project_dir="${0:A:h}"
where="${1:-irohazaka}"
extra=()
for a in "$@"; do
	[[ $a == stream ]] && extra+=(--stream)
done
[[ $where == stream ]] && where=irohazaka
if [[ $where == *,* ]]; then
	place_arg="--at=$where"
else
	place_arg="--place=$where"
fi
for engine in /Applications/Summer.app/Contents/MacOS/Summer /Applications/Godot.app/Contents/MacOS/Godot; do
	if [[ -x $engine ]]; then
		exec "$engine" --path "$project_dir" -- "$place_arg" "${extra[@]}"
	fi
done
echo "Sakura Rally needs Summer Engine or Godot 4.7 in /Applications." >&2
exit 1

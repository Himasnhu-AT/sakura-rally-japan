#!/usr/bin/env bash
# GTM footage capture: runs tools/gtm_capture/shoot.gd in the real game, offscreen and silent.
#   rec.sh <width> <height> <movie.avi or -> <spec.json> <limit seconds> [game arguments ...]
# With a movie file Movie Maker renders 60 fps footage (MJPEG + PCM in an AVI, slower than
# real time); with "-" the game runs in real time (stills only).
# A temporary override.cfg sets the size and the movie quality; it is removed on every exit.
set -uo pipefail
cd "$(dirname "$0")/../.."
W="$1"; H="$2"; MOVIE="$3"; SPEC="$4"; LIMIT="$5"; shift 5
SUMMER="${SUMMER:-/Applications/Summer.app/Contents/MacOS/Summer}"
if [ -e override.cfg ]; then
	echo "override.cfg already exists; not touching it" >&2
	exit 3
fi
trap 'rm -f override.cfg' EXIT
trap 'exit 130' INT TERM HUP
cat > override.cfg <<EOF
; gtm_capture temporary file (tools/gtm_capture/rec.sh). Safe to delete.
[display]

window/size/window_width_override=$W
window/size/window_height_override=$H

[editor]

movie_writer/video_quality=0.95
movie_writer/disable_vsync=true
EOF
MOV=()
if [ "$MOVIE" != "-" ]; then
	MOV=(--write-movie "$MOVIE")
fi
nice -n 10 "$SUMMER" --summer-offscreen --audio-driver Dummy --disable-crash-handler --path . \
	${MOV[@]+"${MOV[@]}"} -s res://tools/gtm_capture/shoot.gd -- spec="$SPEC" "$@" &
PID=$!
( sleep "$LIMIT"; echo "rec.sh: time limit, stopping the game" >&2; kill -9 "$PID" 2>/dev/null ) &
WD=$!
wait "$PID"
RC=$?
kill "$WD" 2>/dev/null
rm -f override.cfg
exit $RC

#!/bin/bash
# Starts the Human Sense sensor (if it isn't running) and opens its window.
DIR="$(cd "$(dirname "$0")" && pwd)"
URL="http://127.0.0.1:8765"
if ! curl -s -o /dev/null "$URL"; then
  nohup python3 "$DIR/humansense.py" >"$DIR/humansense.log" 2>&1 &
  for _ in $(seq 1 40); do curl -s -o /dev/null "$URL" && break; sleep 0.1; done
fi
# open the window at the screen's real (scaled) size, so it isn't oversized at first
SIZE=$(kscreen-doctor -o 2>/dev/null | sed 's/\x1b\[[0-9;]*m//g' | awk '/Geometry:/ {print $3; exit}')
[ -n "$SIZE" ] || SIZE=1280x800
WIN="--window-size=${SIZE/x/,} --window-position=0,0 --start-maximized"
if flatpak info com.google.Chrome >/dev/null 2>&1; then
  exec flatpak run com.google.Chrome --app="$URL" $WIN
elif flatpak info com.brave.Browser >/dev/null 2>&1; then
  exec flatpak run com.brave.Browser --app="$URL" $WIN
else
  exec xdg-open "$URL"
fi

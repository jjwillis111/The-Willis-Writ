#!/bin/sh
# Build pixel-registered responsive derivatives with ImageMagick 7.
set -eu
cd "$(dirname "$0")/.."
for scale in 2 4; do
  for plate in library-v2 library-m; do
    magick "$plate.jpg" -filter RobidouxSharp -resize "$((100*scale))%" \
      -unsharp "0x$scale+0.52+0.012" -define webp:method=5 -quality 91 "$plate-${scale}x.webp"
  done
done

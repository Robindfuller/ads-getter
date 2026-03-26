#!/bin/bash
# Download all classic TV ads from classictvads.co.uk
# Videos are saved to ./videos/

set -euo pipefail

DOWNLOAD_DIR="./videos"
URL="https://classictvads.co.uk/classic-tv-ads/"
URL_LIST="./video_urls.txt"

mkdir -p "$DOWNLOAD_DIR"

echo "Fetching page and extracting MP4 URLs..."
curl -s "$URL" \
  | grep -oP 'https://classictvads\.co\.uk/[^"'\''<>\s]+\.mp4' \
  | sort -u \
  > "$URL_LIST"

COUNT=$(wc -l < "$URL_LIST")
echo "Found $COUNT unique MP4 URLs."
echo "URLs saved to $URL_LIST"
echo ""

# Download with wget - skips already downloaded files
echo "Starting downloads to $DOWNLOAD_DIR/ ..."
wget --no-verbose \
     --no-clobber \
     --directory-prefix="$DOWNLOAD_DIR" \
     --content-disposition \
     --input-file="$URL_LIST" \
     2>&1 | while IFS= read -r line; do
  echo "$line"
done

echo ""
echo "Done! Videos saved in $DOWNLOAD_DIR/"
ls "$DOWNLOAD_DIR" | wc -l | xargs -I{} echo "{} files downloaded."

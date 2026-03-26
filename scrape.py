#!/usr/bin/env python3
"""Scrape classictvads.co.uk and produce ads.json with name + url for each video."""

import json
import re
import subprocess
from html import unescape
from pathlib import Path
from urllib.parse import urlparse


def name_from_filename(url: str) -> str:
    """Derive a human-readable name from the MP4 filename."""
    stem = Path(urlparse(url).path).stem
    name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", stem)
    name = re.sub(r"(?<=[A-Za-z])(?=\d)", " ", name)
    name = re.sub(r"(?<=\d)(?=[A-Z])", " ", name)
    name = name.replace("-", " - ")
    name = re.sub(r"\s+", " ", name).strip()
    return name


def main():
    url = "https://classictvads.co.uk/classic-tv-ads/"
    print(f"Fetching {url} ...")
    result = subprocess.run(["curl", "-s", url], capture_output=True, text=True, check=True)
    html = result.stdout

    # The page embeds a JSON-like structure with &quot; encoding.
    # Decode &quot; to " to parse the gallery data.
    decoded = html.replace("&quot;", '"').replace("&#039;", "'").replace("\\/", "/")

    # Extract (name, url) pairs from the premium gallery JSON structure:
    # "premium_gallery_img_name":"Action Man - 1978" ... "premium_gallery_video_self":{"url":"...mp4"
    url_to_name: dict[str, str] = {}

    # Find all gallery item blocks: name followed by video URL
    for m in re.finditer(
        r'"premium_gallery_img_name"\s*:\s*"([^"]+)".*?"premium_gallery_video_self"\s*:\s*\{\s*"url"\s*:\s*"([^"]+\.mp4)"',
        decoded
    ):
        name, mp4_url = unescape(m.group(1).strip()), m.group(2).strip()
        if name and mp4_url:
            url_to_name[mp4_url] = name

    # Extract all unique MP4 URLs
    mp4_urls = sorted(set(re.findall(r'https://classictvads\.co\.uk/[^"\'<>\s]+\.mp4', html)))
    print(f"Found {len(mp4_urls)} unique videos.")
    print(f"Matched {len(url_to_name)} titles from HTML.")

    ads = []
    for mp4_url in mp4_urls:
        name = url_to_name.get(mp4_url, name_from_filename(mp4_url))
        ads.append({"name": name, "url": mp4_url})

    out = Path("ads.json")
    out.write_text(json.dumps(ads, indent=2))
    print(f"Saved to {out}")


if __name__ == "__main__":
    main()

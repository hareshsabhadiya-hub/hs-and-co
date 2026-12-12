#!/usr/bin/env python3
"""Fetch official Income Tax RSS feeds and GST Portal news into a static JSON file."""
import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

HEADERS = {"User-Agent": "HSandCO-TaxUpdates/1.0 (+https://hsandco.in)"}
FEEDS = {
    "circulars": "https://wm.incometaxindia.gov.in/circular-rss-feed/-/asset_publisher/bxhj/rss",
    "notifications": "https://wm.incometaxindia.gov.in/notification-rss-feed/-/asset_publisher/bxhj/rss",
}
GST_NEWS_URL = "https://selfservice.gstsystem.in/?TB_iframe=true&height=512.1&width=921.6"

def get(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as response:
        return response.read()

def clean(value):
    return re.sub(r"\\s+", " ", re.sub(r"<[^>]+>", " ", value or "")).strip()

def parse_rss(url):
    root = ET.fromstring(get(url))
    items = []
    for item in root.findall(".//item")[:10] or root.findall(".//{*}entry")[:10]:
        title = clean(item.findtext("title"))
        link_node = item.find("link")\n        link = ((link_node.get("href") if link_node is not None else "") or item.findtext("link") or "").strip()
        date = (item.findtext("pubDate") or "").strip()
        description = clean(item.findtext("description"))
        if title and link:
            items.append({"title": title, "date": date, "url": link, "description": description})
    return items

class GSTParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.current = None
    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            a = dict(attrs)
            href = a.get("href", "")
            if href and ("gst.gov.in" in href or "services.gst.gov.in" in href):
                self.current = {"url": href, "text": ""}
    def handle_data(self, data):
        if self.current is not None:
            self.current["text"] += data
    def handle_endtag(self, tag):
        if tag.lower() == "a" and self.current is not None:
            title = clean(self.current["text"])
            if title and not title.lower() in ("image", "news"):
                self.links.append({"title": title, "url": self.current["url"]})
            self.current = None

def parse_gst():
    parser = GSTParser()
    parser.feed(get(GST_NEWS_URL).decode("utf-8", "replace"))
    items = []
    seen = set()
    for entry in parser.links:
        text = entry["title"]
        match = re.match(r"^(.{6,35}?),?\\s*(.+)$", text)
        date = ""
        title = text
        if match and re.search(r"\\b20\\d{2}\\b", match.group(1)):
            date, title = match.group(1).strip(" ,:-"), match.group(2).strip()
        key = (title, entry["url"])
        if key in seen:
            continue
        seen.add(key)
        items.append({"title": title, "date": date, "url": entry["url"], "description": ""})
    return items[:10]

def main():
    result = {"updatedAt": datetime.now(timezone.utc).isoformat(), "sources": {}, "items": {}}
    for key, url in FEEDS.items():
        try:
            result["items"][key] = parse_rss(url)
            result["sources"][key] = {"url": url, "ok": True}
        except Exception as exc:
            result["items"][key] = []
            result["sources"][key] = {"url": url, "ok": False, "error": str(exc)}
    try:
        result["items"]["gst"] = parse_gst()
        result["sources"]["gst"] = {"url": "https://www.gst.gov.in/newsandupdates", "ok": True}
    except Exception as exc:
        result["items"]["gst"] = []
        result["sources"]["gst"] = {"url": "https://www.gst.gov.in/newsandupdates", "ok": False, "error": str(exc)}
    Path("data").mkdir(exist_ok=True)
    Path("data/tax-updates.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Fetched counts:", {k: len(v) for k, v in result["items"].items()})
    if not any(result["sources"].get(k, {}).get("ok") for k in result["items"]):
        raise SystemExit("All official sources failed")

if __name__ == "__main__":
    main()

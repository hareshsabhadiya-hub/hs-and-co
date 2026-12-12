#!/usr/bin/env python3
"""Fetch official Income Tax RSS/Atom feeds and GST Portal news."""
import json, re, urllib.request, xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36", "Accept": "application/rss+xml, application/xml, text/xml, text/html, */*", "Accept-Language": "en-US,en;q=0.9", "Referer": "https://www.incometaxindia.gov.in/"}
FEEDS = {
    "circulars": "https://www.incometaxindia.gov.in/circular-rss-feed/-/asset_publisher/bxhj/rss",
    "notifications": "https://www.incometaxindia.gov.in/notification-rss-feed/-/asset_publisher/bxhj/rss",
}
GST_NEWS_URL = "https://selfservice.gstsystem.in/?TB_iframe=true&height=512.1&width=921.6"

def get(url):
    request = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()

def clean(value):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", value or "")).strip()

def child_text(node, names):
    for name in names:
        found = node.find(name)
        if found is not None and found.text:
            return found.text.strip()
    return ""

def parse_rss(url):
    root = ET.fromstring(get(url))
    nodes = [node for node in root.iter() if node.tag.rsplit("}", 1)[-1].lower() in ("item", "entry")]
    items = []
    for node in nodes[:10]:
        fields = {}
        for child in list(node):
            fields[child.tag.rsplit("}", 1)[-1].lower()] = child
        title_node = fields.get("title")
        title = clean(title_node.text if title_node is not None else "")
        link_node = fields.get("link")
        link = ((link_node.get("href") or link_node.text or "") if link_node is not None else "")
        date_node = next((fields[k] for k in ("pubdate", "published", "updated", "date") if k in fields), None)
        date = (date_node.text or "").strip() if date_node is not None else ""
        desc_node = next((fields[k] for k in ("description", "summary", "content") if k in fields), None)
        description = clean(desc_node.text if desc_node is not None else "")
        if title and link:
            items.append({"title": title, "date": date, "url": link, "description": description})
    return items

class GSTParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.current = [], None
    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            href = dict(attrs).get("href", "")
            if href and ("/newsandupdates/read/" in href or "/services/advisoryandreleases/read/" in href):
                self.current = {"url": href, "text": ""}
    def handle_data(self, data):
        if self.current is not None:
            self.current["text"] += data
    def handle_endtag(self, tag):
        if tag.lower() == "a" and self.current is not None:
            title = clean(self.current["text"])
            if title and title.lower() not in ("image", "news"):
                self.links.append({"title": title, "url": self.current["url"]})
            self.current = None

def parse_gst():
    parser = GSTParser()
    parser.feed(get(GST_NEWS_URL).decode("utf-8", "replace"))
    items, seen = [], set()
    for entry in parser.links:
        raw = entry["title"]
        match = re.match(r"^(.{6,35}?),?\s*(.+)$", raw)
        date, title = "", raw
        if match and re.search(r"\b20\d{2}\b", match.group(1)):
            date, title = match.group(1).strip(" ,:-"), match.group(2).strip()
        key = (title, entry["url"])
        if key not in seen:
            seen.add(key)
            items.append({"title": title, "date": date, "url": entry["url"], "description": ""})
    return items[:10]

def main():
    result = {"updatedAt": datetime.now(timezone.utc).isoformat(), "sources": {}, "items": {}}
    for key, url in FEEDS.items():
        try:
            result["items"][key] = parse_rss(url)
            result["sources"][key] = {"url": url, "ok": bool(result["items"][key])}
        except Exception as exc:
            result["items"][key] = []
            result["sources"][key] = {"url": url, "ok": False, "error": str(exc)}
    try:
        result["items"]["gst"] = parse_gst()
        result["sources"]["gst"] = {"url": "https://www.gst.gov.in/newsandupdates", "ok": bool(result["items"]["gst"])}
    except Exception as exc:
        result["items"]["gst"] = []
        result["sources"]["gst"] = {"url": "https://www.gst.gov.in/newsandupdates", "ok": False, "error": str(exc)}
    Path("data").mkdir(exist_ok=True)
    Path("data/tax-updates.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    counts = {key: len(value) for key, value in result["items"].items()}
    print("Fetched counts:", counts)
    if not any(counts.values()):
        raise SystemExit("No updates retrieved from official sources")

if __name__ == "__main__":
    main()

# Refresh workflow trigger.

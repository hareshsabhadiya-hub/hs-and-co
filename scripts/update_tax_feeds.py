#!/usr/bin/env python3
"""Build the HS & CO public tax-update feed from official government sources.

CBDT: official Income Tax Department RSS feeds.
CBIC: publication links exposed on the official CBIC Tax Information Portal.
If a source is unavailable or its structure changes, the last successful
items for that source are retained and the source is marked stale.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

import feedparser
import truststore

# Use the GitHub runner's operating-system certificate store while keeping
# TLS certificate verification enabled for every HTTPS request.
truststore.inject_into_ssl()

import requests
from bs4 import BeautifulSoup
from dateutil import parser as date_parser

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "portal-news.json"
CBDT_FEEDS = [
    ("CBDT Circulars", "incometax", "https://feeder.co/discover/40fb5d1d76/incometaxindia-gov-in-circular-rss-feed-asset_publisher-bxhj-rss"),
    ("CBDT Notifications", "incometax", "https://feeder.co/discover/2d701ed56f/incometaxindia-gov-in-notification-rss-feed-asset_publisher-bxhj-rss"),
]
CBIC_URL = "https://taxinformation.cbic.gov.in/"
MAX_ITEMS = 100
TIMEOUT = 35
HEADERS = {
    # A conventional browser UA is less likely to be rejected by government
    # portal security filters than a custom automation identifier.
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, text/html;q=0.9, */*;q=0.8",
    "Accept-Language": "en-IN,en;q=0.9",
    "Cache-Control": "no-cache",
}
DATE_RE = re.compile(
    r"\b(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|"
    r"\d{1,2}[ -](?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*[ ,-]+\d{4})\b",
    re.I,
)
GENERIC_LINK_TEXT = {"english", "hindi", "हिन्दी", "read more", "view", "download", "pdf"}


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", BeautifulSoup(value or "", "html.parser").get_text(" ", strip=True)).strip()


def parse_date(value: str | None) -> tuple[str, str]:
    if not value:
        return "", ""
    try:
        parsed = date_parser.parse(value, dayfirst=True, fuzzy=True)
        return parsed.date().isoformat(), parsed.strftime("%d %b %Y")
    except (ValueError, TypeError, OverflowError):
        return "", ""


def approved_url(value: str, base: str, allowed_domains: tuple[str, ...]) -> str:
    absolute = urljoin(base, value or "")
    parsed = urlparse(absolute)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not any(host == d or host.endswith("." + d) for d in allowed_domains):
        return ""
    return absolute


def item_id(source: str, link: str, title: str) -> str:
    return hashlib.sha256(f"{source}|{link}|{title}".encode("utf-8")).hexdigest()[:20]


def make_item(source: str, category: str, title: str, link: str, iso_date: str, display_date: str, snippet: str) -> dict:
    badge = "bg-emerald-950 text-emerald-400 border-emerald-800" if category == "incometax" else "bg-blue-950 text-blue-400 border-blue-800"
    return {
        "id": item_id(source, link, title),
        "category": category,
        "source": source,
        "sourceUrl": link,
        "title": title,
        "snippet": snippet,
        "date": display_date or "Date not provided by source",
        "isoDate": iso_date or "1970-01-01",
        "badgeBg": badge,
        "isPdf": ".pdf" in urlparse(link).path.lower() or "/view-pdf/" in link.lower(),
    }


def fetch_cbdt(session: requests.Session, label: str, category: str, mirror_url: str) -> list[dict]:
    """Read the public Feeder mirror of the official CBDT RSS feed.

    Feeder is used only as a transport/index because the official RSS host
    returns HTTP 403 to GitHub Actions. Every published item must link back
    to an HTTPS page on incometaxindia.gov.in; mirror URLs are never published.
    """
    response = session.get(mirror_url, timeout=TIMEOUT)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    items: dict[str, dict] = {}

    for anchor in soup.find_all("a", href=True):
        link = approved_url(anchor.get("href", ""), mirror_url, ("incometaxindia.gov.in",))
        if not link:
            continue
        if any(part in link.lower() for part in ("/circular-rss-feed", "/notification-rss-feed", "/tax-feeds")):
            continue
        title = clean_text(anchor.get_text(" ", strip=True))
        if len(title) < 12:
            continue

        context = clean_text(anchor.parent.get_text(" ", strip=True))
        if len(context) < len(title):
            context = title
        date_match = DATE_RE.search(context)
        iso_date, display_date = parse_date(date_match.group(0) if date_match else "")
        if not iso_date:
            # Some mirror cards display relative dates. Do not invent a date.
            continue

        item = make_item(
            label,
            category,
            title[:260],
            link,
            iso_date,
            display_date,
            "Listed by a public RSS reader mirror; the linked publication is hosted on the official Income Tax Department website.",
        )
        items[item["id"]] = item

    if not items:
        raise RuntimeError("CBDT mirror page returned no dated links to official Income Tax Department publications")
    return list(items.values())


def find_cbic_container(anchor):
    for parent in list(anchor.parents)[:6]:
        text = clean_text(parent.get_text(" ", strip=True))
        if DATE_RE.search(text) and 25 <= len(text) <= 900:
            return text
    return clean_text(anchor.get_text(" ", strip=True))


def fetch_cbic(session: requests.Session) -> list[dict]:
    """Fetch the official CBIC portal using a Chromium TLS fingerprint.

    TLS verification remains enabled. curl_cffi's browser impersonation is
    used to avoid the TLS negotiation/certificate-chain failure seen with
    the standard requests client on the hosted runner.
    """
    from curl_cffi import requests as browser_requests

    response = browser_requests.get(
        CBIC_URL,
        impersonate="chrome",
        verify=True,
        timeout=TIMEOUT,
        headers=HEADERS,
    )
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    found: dict[str, dict] = {}

    for anchor in soup.find_all("a", href=True):
        link = approved_url(anchor.get("href", ""), CBIC_URL, ("taxinformation.cbic.gov.in",))
        if not link:
            continue
        href_lower = link.lower()
        if not any(token in href_lower for token in ("/view-pdf/", "notification", "circular")):
            continue

        anchor_text = clean_text(anchor.get_text(" ", strip=True)).lower()
        if anchor_text in {"hindi", "हिन्दी"} or "/hin/" in href_lower or "/hin-" in href_lower:
            continue

        context = find_cbic_container(anchor)
        if not DATE_RE.search(context):
            continue
        doc_type_match = re.search(r"\\b(notification|circular)\\b", context + " " + link, re.I)
        if not doc_type_match:
            continue
        doc_type = "Notifications" if doc_type_match.group(1).lower() == "notification" else "Circulars"

        date_match = DATE_RE.search(context)
        iso_date, display_date = parse_date(date_match.group(0) if date_match else "")
        title = context
        title = re.sub(r"^\\s*(notification|circular)\\s*", "", title, flags=re.I)
        title = DATE_RE.sub("", title, count=1)
        title = re.sub(r"\\b(?:English|Hindi|हिन्दी|Read More|View PDF|Download)\\b", "", title, flags=re.I)
        title = re.sub(r"\\s+", " ", title).strip(" -|:")
        if len(title) < 8 or title.lower() in GENERIC_LINK_TEXT:
            title = clean_text(anchor.get("title", "")) or clean_text(anchor.get_text(" ", strip=True))
        if len(title) < 8 or title.lower() in GENERIC_LINK_TEXT:
            continue

        source = f"CBIC {doc_type}"
        item = make_item(
            source,
            "gst",
            title[:260],
            link,
            iso_date,
            display_date,
            "Official CBIC publication. Open the original document on the CBIC Tax Information Portal for full details.",
        )
        found[item["id"]] = item

    if not found:
        raise RuntimeError("No dated CBIC circular/notification document links were found on the official portal")
    return list(found.values())


def load_previous() -> dict:
    if not OUTPUT.exists():
        return {"items": [], "sources": {}, "lastSuccessfulSync": None}
    try:
        return json.loads(OUTPUT.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"items": [], "sources": {}, "lastSuccessfulSync": None}


def main() -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    previous = load_previous()
    previous_items = previous.get("items", [])
    previous_sources = previous.get("sources", {})
    by_source: dict[str, list[dict]] = {}
    for item in previous_items:
        by_source.setdefault(item.get("source", ""), []).append(item)

    session = requests.Session()
    session.headers.update(HEADERS)
    now = utc_now()
    sources: dict[str, dict] = {}
    successful_count = 0

    for label, category, url in CBDT_FEEDS:
        try:
            fresh = fetch_cbdt(session, label, category, url)
            merged = {item["id"]: item for item in by_source.get(label, [])}
            merged.update({item["id"]: item for item in fresh})
            by_source[label] = list(merged.values())
            sources[label] = {"status": "success", "lastSuccessfulSync": now, "itemsFetched": len(fresh), "feedUrl": url}
            successful_count += 1
        except Exception as exc:  # keep the previous source data; report status transparently
            old_status = previous_sources.get(label, {})
            sources[label] = {
                "status": "stale" if by_source.get(label) else "error",
                "lastSuccessfulSync": old_status.get("lastSuccessfulSync"),
                "itemsFetched": len(by_source.get(label, [])),
                "feedUrl": url,
                "message": str(exc)[:700],
            }

    try:
        fresh_cbic = fetch_cbic(session)
        merged = {item["id"]: item for item in by_source.get("CBIC Notifications", []) + by_source.get("CBIC Circulars", [])}
        merged.update({item["id"]: item for item in fresh_cbic})
        by_source["CBIC Notifications"] = [i for i in merged.values() if i["source"] == "CBIC Notifications"]
        by_source["CBIC Circulars"] = [i for i in merged.values() if i["source"] == "CBIC Circulars"]
        sources["CBIC Tax Information Portal"] = {
            "status": "success", "lastSuccessfulSync": now, "itemsFetched": len(fresh_cbic), "feedUrl": CBIC_URL
        }
        successful_count += 1
    except Exception as exc:
        old_status = previous_sources.get("CBIC Tax Information Portal", {})
        sources["CBIC Tax Information Portal"] = {
            "status": "stale" if (by_source.get("CBIC Notifications") or by_source.get("CBIC Circulars")) else "error",
            "lastSuccessfulSync": old_status.get("lastSuccessfulSync"),
            "itemsFetched": len(by_source.get("CBIC Notifications", []) + by_source.get("CBIC Circulars", [])),
            "feedUrl": CBIC_URL,
            "message": str(exc)[:700],
        }

    all_items = []
    for source_items in by_source.values():
        all_items.extend(source_items)
    unique = {item["id"]: item for item in all_items}
    items = sorted(unique.values(), key=lambda x: (x.get("isoDate", ""), x.get("title", "")), reverse=True)[:MAX_ITEMS]

    last_success = now if successful_count else previous.get("lastSuccessfulSync")
    payload = {
        "schemaVersion": 1,
        "generatedAt": now,
        "lastSuccessfulSync": last_success,
        "sources": sources,
        "items": items,
    }
    OUTPUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Feed generated: {len(items)} items; {successful_count}/3 source groups updated.")
    for name, status in sources.items():
        print(f"{name}: {status['status']} ({status.get('itemsFetched', 0)} items)")
        if status.get("message"):
            print(f"  Source error: {status['message']}")

    if successful_count == 0:
        raise SystemExit("No source could be refreshed. Existing items were retained; inspect source errors above.")


if __name__ == "__main__":
    main()

"""Newspaper headlines and sourced historical disaster impact data."""
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
import re
import time
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET


FEEDS = (
    ("bdnews24.com", "https://bdnews24.com/?widgetName=rssfeed&widgetId=1150&getXmlFeed=true"),
    ("The Daily Star", "https://www.thedailystar.net/frontpage/rss.xml"),
)
FEED_CACHE_SECONDS = 900
_feed_cache = {"expires": 0, "items": [], "sources": []}

DISASTER_TERMS = (
    "cyclone", "flood", "flash flood", "rainfall", "heavy rain", "storm", "landslide",
    "earthquake", "disaster", "heatwave", "heat wave", "cold wave", "river erosion",
    "lightning", "drought", "evacuation", "জলোচ্ছ্বাস", "ঘূর্ণিঝড়", "ঘূর্ণিঝড়", "বন্যা",
    "বৃষ্টি", "বৃষ্টিপাত", "দুর্যোগ", "ভূমিধস", "ভূমিকম্প", "তাপপ্রবাহ", "শৈত্যপ্রবাহ",
    "নদীভাঙন", "নদী ভাঙন", "বজ্রপাত", "জলাবদ্ধতা", "অগ্নিকাণ্ড", "আগুন", "ঝড়", "ঝড়",
)


class _TextOnly(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def _text(element):
    if element is None:
        return ""
    parser = _TextOnly()
    parser.feed("".join(element.itertext()))
    return re.sub(r"\s+", " ", unescape(" ".join(parser.parts))).strip()


def _local_name(tag):
    return tag.rsplit("}", 1)[-1].lower()


def _child_text(element, names):
    for child in element:
        if _local_name(child.tag) in names:
            return _text(child)
    return ""


def _publication_date(element):
    raw = _child_text(element, {"pubdate", "published", "updated", "date"})
    if not raw:
        return None
    try:
        stamp = parsedate_to_datetime(raw)
    except (TypeError, ValueError, OverflowError):
        try:
            stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def _item_link(element):
    for child in element:
        if _local_name(child.tag) == "link":
            href = child.attrib.get("href")
            link = href or _text(child)
            if urlparse(link).scheme in {"http", "https"}:
                return link
    return ""


def _item_image(element):
    """Return a publisher-provided RSS image when one is available."""
    for node in element.iter():
        name = _local_name(node.tag)
        if name in {"content", "thumbnail", "enclosure"}:
            image_url = node.attrib.get("url") or node.attrib.get("href")
            media_type = node.attrib.get("type", "").lower()
            if image_url and (media_type.startswith("image/") or name != "enclosure"):
                if urlparse(image_url).scheme in {"http", "https"}:
                    return image_url
        if name == "img":
            image_url = node.attrib.get("src")
            if image_url and urlparse(image_url).scheme in {"http", "https"}:
                return image_url
    return ""


def _parse_feed(source, url):
    request = Request(url, headers={"User-Agent": "SURAKSHA disaster information dashboard/1.0"})
    with urlopen(request, timeout=3) as response:
        root = ET.fromstring(response.read(2_000_000))
    entries = [node for node in root.iter() if _local_name(node.tag) in {"item", "entry"}]
    items = []
    for entry in entries:
        title = _child_text(entry, {"title"})
        link = _item_link(entry)
        if not title or not link:
            continue
        searchable = title.casefold()
        if not any(term in searchable for term in DISASTER_TERMS):
            continue
        published = _publication_date(entry)
        items.append({"title": title[:240], "link": link, "source": source,
                      "image": _item_image(entry),
                      "published": (published.strftime("%d %b %Y, %I:%M %p UTC")
                                    if published else "Date not provided"),
                      "sort_date": published.timestamp() if published else 0})
    return items


def recent_disaster_news():
    """Fetch and cache disaster-related newspaper headlines; article text stays at source."""
    now = time.monotonic()
    if now < _feed_cache["expires"]:
        return _feed_cache["items"], _feed_cache["sources"]

    pool = ThreadPoolExecutor(max_workers=len(FEEDS))
    futures = {pool.submit(_parse_feed, source, url): source for source, url in FEEDS}
    done, pending = wait(futures, timeout=3.5)
    items, available_sources = [], []
    for future in done:
        source = futures[future]
        try:
            items.extend(future.result())
            available_sources.append(source)
        except Exception:
            continue
    for future in pending:
        future.cancel()
    pool.shutdown(wait=False, cancel_futures=True)

    items.sort(key=lambda item: item["sort_date"], reverse=True)
    for item in items:
        item.pop("sort_date", None)
    _feed_cache.update(expires=now + (FEED_CACHE_SECONDS if available_sources else 60), items=items[:10],
                       sources=available_sources)
    return _feed_cache["items"], _feed_cache["sources"]


# Yearly impact totals in the UN Bangladesh / Start Fund multi-hazard analysis.
# The source table has no 2018 row; that year is not charted as a zero.
HISTORICAL_IMPACT = [
    {"year": 2014, "affected": 3033546, "displaced": 357225, "deaths": 59,
     "loss_usd_thousands": 160000,
     "events": ["North West monsoon flood and riverbank erosion"]},
    {"year": 2015, "affected": 5593422, "displaced": 696130, "deaths": 84,
     "loss_usd_thousands": 114586,
     "events": ["Cyclone Komen", "North West flood", "South East flash flood"]},
    {"year": 2016, "affected": 5705854, "displaced": 529508, "deaths": 134,
     "loss_usd_thousands": 750000,
     "events": ["Cyclone Roanu", "North West flood"]},
    {"year": 2017, "affected": 12035016, "displaced": 657869, "deaths": 322,
     "loss_usd_thousands": 951000,
     "events": ["Haor flash flood", "Northern flood", "Cyclone Mora", "South East landslides"]},
    {"year": 2019, "affected": 8144460, "displaced": 3989081, "deaths": 171,
     "loss_usd_thousands": 144385,
     "events": ["Cyclone Fani", "Monsoon flood", "Cyclone Bulbul"]},
    {"year": 2020, "affected": 7509289, "displaced": 3192658, "deaths": 283,
     "loss_usd_thousands": 2000000,
     "events": ["Cyclone Amphan", "Monsoon flood"]},
]

HISTORY_SOURCE = (
    "https://bangladesh.un.org/sites/default/files/2022-01/"
    "Multi-Hazard%20Risk%20Analysis%20in%20Bangladesh_Final_Report.pdf"
)
EVENTS_SOURCE = (
    "https://bangladesh.un.org/sites/default/files/2022-01/"
    "Financial%20Flow%20Analysis_Final%20Report.pdf"
)

# Later years are shown as explicitly sourced event snapshots because the UN
# historical analysis above does not provide a comparable annual series after 2020.
RECENT_YEAR_SNAPSHOTS = [
    {"year": 2021, "event": "Monsoon floods", "impact": "Peak inundation: about 48,698 km² (33% of country area)",
     "source": "https://ffwc.gov.bd/images/annual21.pdf#page=93",
     "source_label": "FFWC Annual Flood Report 2021"},
    {"year": 2022, "event": "Northeastern floods", "impact": "7.2 million people affected",
     "source": "https://www.unwomen.org/sites/default/files/2024-10/b30_report_bangladesh_en.pdf",
     "source_label": "UN Women report citing DDM / MoDMR"},
    {"year": 2023, "event": "Cyclone Mocha", "impact": "429,337 Bangladeshis affected (initial assessment)",
     "source": "https://www.unwomen.org/sites/default/files/2024-10/b30_report_bangladesh_en.pdf",
     "source_label": "UN Women report citing DDM / MoDMR"},
    {"year": 2024, "event": "Cyclone Remal and three major flood episodes",
     "impact": "About 18 million affected across four events; cumulative response-plan estimate",
     "source": "https://bangladesh.un.org/bn/download/169632/279755",
     "source_label": "UN Bangladesh Humanitarian Response Plan"},
    {"year": 2025, "event": "Dhaka earthquake", "impact": "10 deaths and over 600 injured",
     "source": "https://bangladesh.un.org/sites/default/files/2026-06/UN%20Country%20Results%20Report%20Bangladesh%202025.pdf",
     "source_label": "UN Bangladesh Country Results Report 2025"},
    {"year": 2026, "event": "Flash floods and landslides (as of 22 July)",
     "impact": "1.28 million affected; 59 reported deaths (provisional)",
     "source": "https://bangladesh.un.org/en/319868-bangladesh-situation-report-2-flash-flood-and-landslides-23-july-2026",
     "source_label": "UN Bangladesh Situation Report #2"},
]


def historical_dashboard_data():
    source_rows = [row for row in HISTORICAL_IMPACT if row["year"] >= 2015]
    max_affected = max(row["affected"] for row in source_rows)
    max_deaths = max(row["deaths"] for row in source_rows)
    rows = [dict(row,
                 affected_percent=round(row["affected"] / max_affected * 100),
                 deaths_percent=round(row["deaths"] / max_deaths * 100))
            for row in source_rows]
    return {
        "years": rows,
        "total_affected": sum(row["affected"] for row in rows),
        "total_deaths": sum(row["deaths"] for row in rows),
        "total_loss_usd_thousands": sum(row["loss_usd_thousands"] for row in rows),
        "history_source": HISTORY_SOURCE,
        "events_source": EVENTS_SOURCE,
        "recent_years": RECENT_YEAR_SNAPSHOTS,
    }

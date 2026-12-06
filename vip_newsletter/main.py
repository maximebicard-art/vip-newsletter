#!/usr/bin/env python3
"""VIP Newsletter main orchestrator."""
import os
from datetime import datetime

from . import __version__
from .config import (
    RSS_SOURCES, TMDB_API_KEY,
    fetch_feed, _clean_gn_title, _clean_gn_summary, escape_rss,
)
from .editorial_config import MAX_ITEMS
from .cache import (
    merge_and_persist_cache, get_sent_story_keys, is_item_fresh, story_key,
    mark_items_sent,
)
from .dedup import is_near_duplicate
from .fetchers import get_tmdb_films, get_tvmaze_premieres, get_music_from_rss, get_curated_events
from .ranking import GeminiRanker, editorial_score, build_top_stories, remove_top_story_repeats
from .classifiers import categorize_content, apply_limits, apply_industry_news_tier
from .senders import EmailSender
from .template import render_newsletter, generate_plain_text, save_newsletter


def _is_manual_workflow_run():
    """Manual test sends must not consume stories needed by the next test or weekly send."""
    return os.getenv("GITHUB_EVENT_NAME", "") == "workflow_dispatch"


def _is_music_product(item):
    """Music-adjacent merchandise is not a new release."""
    text = f"{item.get('title', '')} {item.get('summary', '')}".lower()
    return any(signal in text for signal in ("boombox", "merch"))


class NewsletterScraper:
    def __init__(self):
        self.gemini = GeminiRanker()
        self.raw_items = []
        self.data = {}
        self.sent_keys = set()

    def fetch_feeds(self):
        print("\n📡 Fetching RSS feeds...")
        total_new = 0
        for category, sources in RSS_SOURCES.items():
            for src in sources:
                print(f"   → {src['source']}")
                feed, note = fetch_feed(src["url"])
                if note:
                    print(f"      {note}")
                if not feed or not hasattr(feed, "entries"):
                    continue
                is_gnews = "news.google.com" in src["url"]
                for entry in feed.entries:
                    title = entry.get("title", "")
                    link = entry.get("link", "")
                    summary = entry.get("summary", entry.get("description", ""))
                    if is_gnews:
                        title = _clean_gn_title(title)
                        summary = _clean_gn_summary(summary, title)
                    pub = None
                    for field in ["published_parsed", "updated_parsed"]:
                        if hasattr(entry, field) and getattr(entry, field):
                            pub = datetime(*getattr(entry, field)[:6])
                            break
                    self.raw_items.append({
                        "title": escape_rss(title), "summary": escape_rss(summary),
                        "link": link, "published": pub, "source": src["source"],
                        "category_hint": category,
                    })
                    total_new += 1
        print(f"\n📥 Total raw items fetched: {total_new}")

    def build_cache(self):
        self.raw_items = merge_and_persist_cache(self.raw_items)
        if _is_manual_workflow_run():
            self.sent_keys = set()
            print("   🧪 Manual run: sent history ignored and left unchanged")
        else:
            self.sent_keys = get_sent_story_keys()

    def categorize(self):
        print("\n🗂️  Categorizing content...")
        self.data = categorize_content(self.raw_items, sent_keys=self.sent_keys)

    def fetch_external(self):
        print("\n🎬 Fetching external data...")
        self.data["inTheatersStatus"] = "ready" if TMDB_API_KEY else "missing_api_key"
        if TMDB_API_KEY:
            films = get_tmdb_films()
            self.data["inTheaters"] = [
                {"title": f["title"], "release_date": f["release_date"],
                 "status": f["status"], "cast": f.get("cast", [])}
                for f in films if f["status"] == "Now Playing"
            ][:MAX_ITEMS["inTheaters"]]
        else:
            self.data["inTheaters"] = []
            print("   ⚠️ In Theaters unavailable: add the TMDB_API_KEY GitHub secret to enable it")

        premieres = get_tvmaze_premieres()
        premiere_items = []
        for premiere in premieres:
            if story_key(premiere) in self.sent_keys:
                continue
            season = premiere.get("season")
            # TVmaze occasionally exposes a year-like season number. Do not
            # render artefacts such as "Season 2026".
            clean_season = season if isinstance(season, int) and 1 <= season <= 50 else None
            premiere_items.append({
                "title": premiere["title"],
                "date": datetime.strptime(premiere["date"], "%Y-%m-%d").strftime("%a, %b %d, %Y"),
                "platform": premiere["platform"], "season": clean_season,
                "is_new_series": clean_season == 1,
                "genres": premiere.get("genres", []), "rating": premiere.get("rating", 0),
                "summary": premiere.get("summary", ""), "link": premiere.get("link", ""),
            })
        self.data["tvPremieres"] = premiere_items

        music = get_music_from_rss()
        kept_music = []
        for item in music:
            if _is_music_product(item):
                continue
            if not is_item_fresh(item) or story_key(item) in self.sent_keys:
                continue
            if any(is_near_duplicate(item["title"], kept["title"]) for kept in kept_music):
                continue
            kept_music.append(item)
        self.data["newMusic"] = kept_music

    def rank_and_limit(self):
        print("\n⭐ Ranking and applying limits...")
        categories = ["industryNews", "ambassadors", "partnerships", "castings",
                      "filmProjects", "tvProjects", "newMusic", "tvPremieres"]
        for cat in categories:
            items = self.data.get(cat, [])
            if cat == "industryNews":
                items = apply_industry_news_tier(items)
            else:
                items = sorted(items, key=lambda item: editorial_score(item, cat), reverse=True)
            # Score before truncation too: a busy source can no longer push
            # the most important candidates outside Gemini's 40-item pool.
            items = items[:40]
            items = self.gemini.rank(items, cat, MAX_ITEMS[cat])
            self.data[cat] = apply_limits(items, MAX_ITEMS[cat])
            print(f"   {cat}: {len(self.data[cat])} items")
        self.data["topStories"] = build_top_stories(self.data, 5)
        remove_top_story_repeats(self.data)

    def fetch_events(self):
        print("\n📅 Fetching events...")
        self.data["events"] = get_curated_events(self.gemini)

    def render(self):
        print("\n🎨 Rendering newsletter...")
        now = datetime.now()
        self.data["week_of"] = now.strftime("%B %d, %Y")
        default_preheader = " · ".join(item.get("headline", "") for item in self.data.get("topStories", [])[:2])
        self.data["PREHEADER"] = os.getenv("PREHEADER", "") or default_preheader
        self.data["MONTH"] = now.strftime("%B")
        self.data["YEAR"] = now.strftime("%Y")
        for key in ("SENDER_NAME", "SENDER_TITLE", "SENDER_EMAIL", "SENDER_PHONE",
                    "COMPANY_NAME", "COMPANY_ADDRESS", "COMPANY_URL", "CALENDAR_LINK"):
            self.data[key] = os.getenv(key, "")
        return render_newsletter(self.data), generate_plain_text(self.data)

    def send(self, html, text):
        if os.getenv("SEND_EMAIL", "1") != "1":
            print("\n📭 SEND_EMAIL=0 — skipping send; sent history unchanged")
            save_newsletter(html, text)
            return
        sender = EmailSender()
        subject = f"VIP & Industry News — Week of {datetime.now().strftime('%B %d, %Y')}"
        success = sender.send(html, text, subject)
        if success:
            save_newsletter(html, text)
            sent_items = list(self.data.get("topStories", []))
            for category in ("industryNews", "ambassadors", "partnerships", "castings",
                             "filmProjects", "tvProjects", "newMusic", "tvPremieres"):
                sent_items.extend(self.data.get(category, []))
                for item in self.data.get(category, []):
                    sent_items.extend(item.get("related_items", []))
            if _is_manual_workflow_run():
                print("   🧪 Manual send: sent history unchanged")
            else:
                mark_items_sent(sent_items)

    def run(self):
        print("=" * 60)
        print(f"VIP & INDUSTRY NEWS v{__version__}")
        print("=" * 60)
        self.fetch_feeds()
        self.build_cache()
        self.categorize()
        self.fetch_external()
        self.fetch_events()
        self.rank_and_limit()
        html, text = self.render()
        self.send(html, text)
        print("\n✅ Done.")


def main():
    NewsletterScraper().run()


if __name__ == "__main__":
    main()

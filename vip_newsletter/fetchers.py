#!/usr/bin/env python3
"""
VIP Newsletter — Data Fetchers
v4.0: Extracted from monolithic v3.36.
Contains: EventsFetcher, TMDB, TVmaze, Music RSS, and real-data selectors.
v4.0.2: Music RSS drops aggregator "best of" curation posts via
MUSIC_EXCLUDE_SIGNALS (they kept leaking into the New Music section).
v4.0.5: Recurring events (fashion weeks, award shows) now carry a stable
official link — fashion weeks point to their official calendar/schedule
page, award shows to their nominees page — so every event in the
newsletter is clickable even when the live source (TVmaze, semi-static
list) provides no URL.
v4.0.6: Event sourcing fixed after the 2026-11-28 issue showed a phantom
"Dec 01 New York Fashion Week". Two compounded bugs: (1) the CFDA-page
scraper matched a "December 1" date sitting near NYFW keywords, and (2)
live scraping ran BEFORE the semi-static calendar, so _add()'s name-based
dedup let the phantom date suppress the real one (Feb 11). Now the
semi-static calendar (maintained official dates) is added first, and
scraped fashion-week dates are validated against official month windows.
"""
import os
import re
import requests
import feedparser
from datetime import datetime, timedelta

try:
    from bs4 import BeautifulSoup
    BS4 = True
except ImportError:
    BS4 = False

from .config import (
    TMDB_API_KEY, TMDB_BASE, MUSIC_RSS_SOURCES, MUSIC_EXCLUDE_SIGNALS, _BROWSER_UA,
)
from .editorial_config import MUSIC_RELEASE_SIGNALS, SEMI_STATIC_EVENTS, MAX_ITEMS


_EVENT_RESOURCES = {
    "paris men's fashion week":   "https://www.fhcm.paris/en/paris-fashion-week/calendar",
    "paris haute couture week":   "https://www.fhcm.paris/en/paris-fashion-week/calendar",
    "paris fashion week":         "https://www.fhcm.paris/en/paris-fashion-week/calendar",
    "milan men's fashion week":   "https://milanofashionweek.cameramoda.it/en/",
    "milan fashion week":         "https://milanofashionweek.cameramoda.it/en/",
    "london men's fashion week":  "https://londonfashionweek.co.uk/",
    "london fashion week":        "https://londonfashionweek.co.uk/",
    "new york fashion week":      "https://cfda.com/fashion-calendar",
    "copenhagen fashion week":    "https://copenhagenfashionweek.com/schedule",
    "pitti uomo":                 "https://www.pittimmagine.com/",
    "tony awards":                "https://www.tonyawards.com/nominees/",
    "grammy awards":              "https://www.grammy.com/awards",
    "emmy awards":                "https://www.emmys.com/awards/nominees-winners",
    "golden globe awards":        "https://www.goldenglobes.com/",
    "academy awards (oscars)":    "https://www.oscars.org/99th-oscars-and-academy-key-dates",
    "bafta film awards":          "https://www.bafta.org/awards",
    "sundance film festival":     "https://www.sundance.org/blogs/what-to-know-about-the-2027-sundance-film-festival/",
    "berlinale":                  "https://www.berlinale.de/en/dates.html",
    "cannes film festival":       "https://www.festival-cannes.com/en/f/kalendar/",
    "tribeca film festival":      "https://www.tribecafilm.com/festival",
    "mtv vmas":                   "https://www.mtv.com/vma",
    "american music awards":      "https://www.theamas.com/nominees/",
    "cfda fashion awards":        "https://cfda.com/awards",
    "met gala":                   "https://www.vogue.com/tag/met-gala",
    "gotham tv awards":           "https://thegotham.org/category/gotham-awards/",
    "bet awards":                 "https://www.bet.com/bet-awards",
    "british fashion awards":     "https://www.britishfashionawards.com/",
    "lacma art+film gala":        "https://www.lacma.org/ArtPlusFilmGala",
}

_FASHION_WEEK_MONTH_WINDOWS = {
    "Milan Men's Fashion Week": {1, 6},
    "Paris Men's Fashion Week": {1, 6},
    "Paris Haute Couture Week": {1, 7},
    "Paris Fashion Week": {2, 3, 6, 9, 10},
    "London Fashion Week": {2, 9},
    "New York Fashion Week": {2, 9},
    "Copenhagen Fashion Week": {2, 8},
}

_NOW_PLAYING_MAX_AGE_DAYS = 45
_UPCOMING_MAX_DAYS = 120


def filter_tmdb_by_release_window(films, now=None):
    """TMDB endpoints can contain re-releases and stale catalogue entries."""
    current_date = (now or datetime.now()).date()
    kept = []
    for film in films:
        try:
            release_date = datetime.strptime(film.get("release_date", ""), "%Y-%m-%d").date()
        except (TypeError, ValueError):
            continue
        age_days = (current_date - release_date).days
        status = film.get("status")
        if status == "Now Playing" and 0 <= age_days <= _NOW_PLAYING_MAX_AGE_DAYS:
            kept.append(film)
        elif status == "Upcoming" and -_UPCOMING_MAX_DAYS <= age_days <= 0:
            kept.append(film)
    return kept


def get_tmdb_films():
    if not TMDB_API_KEY:
        print("   ⚠️ In Theaters unavailable: add the TMDB_API_KEY GitHub secret to enable it")
        return []

    films = {}
    for endpoint in ["now_playing", "upcoming"]:
        try:
            resp = requests.get(
                f"{TMDB_BASE}/movie/{endpoint}",
                params={"api_key": TMDB_API_KEY, "language": "en-US", "region": "US", "page": 1},
                timeout=10,
            )
            if resp.status_code == 401:
                print("   ❌ TMDB API key invalid")
                return []
            if resp.status_code != 200:
                print(f"   ⚠️ TMDB {endpoint} returned {resp.status_code}")
                continue
            for movie in resp.json().get("results", []):
                title = movie.get("title", "")
                if not title:
                    continue
                if title not in films or endpoint == "now_playing":
                    films[title] = {
                        "title": title,
                        "release_date": movie.get("release_date", ""),
                        "popularity": movie.get("popularity", 0),
                        "vote_count": movie.get("vote_count", 0),
                        "tmdb_id": movie["id"],
                        "status": "Now Playing" if endpoint == "now_playing" else "Upcoming",
                        "cast": [],
                    }
        except Exception as e:
            print(f"   ⚠️ TMDB {endpoint} fetch error: {e}")

    if not films:
        return []

    fetched_films = list(films.values())
    fresh_films = filter_tmdb_by_release_window(fetched_films)
    excluded = len(fetched_films) - len(fresh_films)
    sorted_films = sorted(fresh_films, key=lambda x: x["popularity"], reverse=True)
    for film in sorted_films[:12]:
        try:
            resp = requests.get(
                f"{TMDB_BASE}/movie/{film['tmdb_id']}/credits",
                params={"api_key": TMDB_API_KEY, "language": "en-US"},
                timeout=10,
            )
            if resp.status_code == 200:
                cast = resp.json().get("cast", [])
                film["cast"] = [c["name"] for c in cast[:3]]
        except Exception:
            pass

    print(f"   🎬 TMDB: fetched {len(sorted_films)} films ({excluded} outside release window)")
    return sorted_films


def get_tvmaze_premieres(days_ahead=14):
    MAJOR_PLATFORMS = {
        "netflix", "hbo", "max", "hulu", "apple tv+", "apple tv",
        "amazon", "prime video", "disney+", "peacock", "paramount+",
        "fx", "starz", "showtime", "amc+",
    }

    premieres = []
    seen_shows = set()
    now = datetime.now()

    for i in range(days_ahead):
        date_str = (now + timedelta(days=i)).strftime("%Y-%m-%d")
        try:
            resp = requests.get(
                f"https://api.tvmaze.com/schedule/web?date={date_str}",
                timeout=8,
            )
            if resp.status_code == 429:
                print("   ⚠️ TVmaze rate limited — stopping early")
                break
            if resp.status_code != 200:
                continue

            for ep in resp.json():
                if ep.get("number") != 1:
                    continue
                show = ep.get("_embedded", {}).get("show") or ep.get("show") or {}
                show_name = show.get("name", "")
                if not show_name or show_name in seen_shows:
                    continue

                web_channel = show.get("webChannel") or {}
                network = show.get("network") or {}
                platform_name = web_channel.get("name", "") or network.get("name", "")
                platform_lower = platform_name.lower()

                if not any(p in platform_lower for p in MAJOR_PLATFORMS):
                    continue

                genres = show.get("genres", [])
                genres_lower = " ".join(genres).lower()
                if any(g in genres_lower for g in ("reality", "game show", "talk show")) \
                        or show_name.lower() in {"selling sunset", "the real housewives"}:
                    continue

                seen_shows.add(show_name)
                season_num = ep.get("season", 1)
                premieres.append({
                    "title": show_name,
                    "date": date_str,
                    "platform": platform_name,
                    "season": season_num,
                    "is_new_series": season_num == 1,
                    "genres": genres,
                    "rating": (show.get("rating") or {}).get("average") or 0,
                    "summary": re.sub(r"<[^>]+>", "", (show.get("summary") or ""))[:200],
                    "link": show.get("officialSite") or show.get("url") or "",
                })
        except Exception as e:
            print(f"   ⚠️ TVmaze error for {date_str}: {e}")

    print(f"   📺 TVmaze: fetched {len(premieres)} TV premieres")
    return premieres


def get_music_from_rss():
    now = datetime.now()
    cutoff = now - timedelta(days=7)
    items = []
    seen_titles = set()

    for source in MUSIC_RSS_SOURCES:
        try:
            feed = feedparser.parse(source["url"])
            for entry in feed.entries:
                title = entry.get("title", "")
                summary = entry.get("summary", entry.get("description", ""))
                text_lower = f"{title} {summary}".lower()

                if not any(sig in text_lower for sig in MUSIC_RELEASE_SIGNALS):
                    continue
                if any(sig in text_lower for sig in MUSIC_EXCLUDE_SIGNALS):
                    continue
                release_specific = (
                    "new album", "debut album", "releases album", "album out",
                    "announces album", "new single", "new song", "new ep",
                    "shares new", "drops new", "out now", "music video",
                )
                if any(sig in text_lower for sig in ("tour", "tour dates", "residency", "concert")) \
                        and not any(sig in text_lower for sig in release_specific):
                    continue
                if title in seen_titles:
                    continue

                pub_date = None
                for field in ["published_parsed", "updated_parsed"]:
                    if hasattr(entry, field) and getattr(entry, field):
                        pub_date = datetime(*getattr(entry, field)[:6])
                        break

                if pub_date and pub_date < cutoff:
                    continue

                seen_titles.add(title)
                items.append({
                    "title": title,
                    "summary": re.sub(r"<[^>]+>", "", summary)[:200],
                    "link": entry.get("link", ""),
                    "source": source["source"],
                    "published": pub_date,
                })
        except Exception as e:
            print(f"   ⚠️ Music RSS {source['source']} error: {e}")

    print(f"   🎵 Music RSS: fetched {len(items)} release-signal items")
    return items


class EventsFetcher:
    _MONTHS = [
        "january", "february", "march", "april", "may", "june",
        "july", "august", "september", "october", "november", "december",
    ]

    _AWARD_SHOWS = [
        ("tony awards",              "Tony Awards"),
        ("the grammy awards",        "Grammy Awards"),
        ("emmy awards",              "Emmy Awards"),
        ("golden globe awards",      "Golden Globe Awards"),
        ("bafta film awards",        "BAFTA Film Awards"),
        ("academy awards",           "Academy Awards (Oscars)"),
        ("mtv video music awards",   "MTV VMAs"),
        ("american music awards",    "American Music Awards"),
        ("cfda fashion awards",      "CFDA Fashion Awards"),
        ("met gala",                 "Met Gala"),
    ]

    _WIKI_FESTIVALS = [
        ("Cannes Film Festival",                    "Cannes Film Festival"),
        ("Venice International Film Festival",      "Venice Film Festival"),
        ("Toronto International Film Festival",     "Toronto International Film Festival (TIFF)"),
        ("Tribeca Film Festival",                   "Tribeca Film Festival"),
        ("Sundance Film Festival",                  "Sundance Film Festival"),
        ("Telluride Film Festival",                 "Telluride Film Festival"),
        ("Berlin International Film Festival",      "Berlinale"),
    ]

    _FASHION_BODIES = [
        {
            "url":      "https://milanofashionweek.cameramoda.it/en/",
            "name":     "Milan Men's Fashion Week",
            "source":   "Camera Nazionale",
            "keywords": ["fashion week", "june", "moda", "spring", "summer"],
        },
        {
            "url":      "https://www.fhcm.paris/en/paris-fashion-week/calendar",
            "name":     "Paris Men's Fashion Week",
            "source":   "FHCM",
            "keywords": ["men", "homme", "menswear", "june", "juin", "ss27"],
        },
        {
            "url":      "https://www.fhcm.paris/en/paris-fashion-week/calendar",
            "name":     "Paris Haute Couture Week",
            "source":   "FHCM",
            "keywords": ["haute couture", "couture", "july", "juillet"],
        },
        {
            "url":      "https://www.fhcm.paris/en/paris-fashion-week/calendar",
            "name":     "Paris Fashion Week",
            "source":   "FHCM",
            "keywords": ["women", "femme", "womenswear", "september", "septembre"],
        },
        {
            "url":      "https://londonfashionweek.co.uk/",
            "name":     "London Fashion Week",
            "source":   "BFC",
            "keywords": ["london fashion week", "september", "spring summer 2027", "ss27"],
        },
        {
            "url":      "https://cfda.com/fashion-calendar",
            "name":     "New York Fashion Week",
            "source":   "CFDA",
            "keywords": ["new york fashion week", "nyfw", "september"],
        },
    ]

    _UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

    def __init__(self, tmdb_api_key=""):
        self.now = datetime.now()
        self.cutoff = self.now - timedelta(days=3)
        self.lookahead = self.now + timedelta(days=270)
        self.tmdb_api_key = tmdb_api_key
        self._seen = set()

    def fetch_all(self):
        events = []
        semi = self._fetch_semi_static()
        print(f"   📌 Semi-static annual events: {len(semi)}")
        events.extend(semi)

        award = self._fetch_award_shows()
        print(f"   🏆 TVmaze award shows: {len(award)}")
        events.extend(award)

        fashion = self._fetch_fashion_weeks()
        print(f"   👗 Fashion weeks: {len(fashion)}")
        events.extend(fashion)

        festivals = self._fetch_film_festivals_wiki()
        print(f"   🎥 Film festivals (Wikipedia): {len(festivals)}")
        events.extend(festivals)

        if self.tmdb_api_key:
            premieres = self._fetch_tmdb_premieres()
            print(f"   🎬 TMDB film premieres: {len(premieres)}")
            events.extend(premieres)

        events.sort(key=lambda x: x["_sort_dt"])
        for e in events:
            e.pop("_sort_dt", None)

        linked = sum(1 for e in events if e.get("link"))
        print(f"   📅 Events total: {len(events)} ({linked} with link)")
        return events

    def _get(self, url, timeout=12):
        try:
            r = requests.get(url, timeout=timeout, headers={"User-Agent": self._UA})
            return r.text if r.status_code == 200 else None
        except Exception as e:
            print(f"      ⚠️ GET {url[:60]}: {e}")
            return None

    def _extract_dates(self, raw):
        text = re.sub(r"<[^>]+>", " ", raw).lower()
        text = re.sub(r"\s+", " ", text)

        month_re = (
            r"(?:january|february|march|april|may|june|july|august"
            r"|september|october|november|december)"
        )
        patterns = [
            rf"from\s+(\d{{1,2}})\s+to\s+\d{{1,2}}\s+({month_re})\s+(\d{{4}})",
            rf"(\d{{1,2}})\s*[-–]\s*\d{{1,2}}\s+({month_re})\s+(\d{{4}})",
            rf"({month_re})\s+(\d{{1,2}})\s*[-–]\s*\d{{1,2}},?\s+(\d{{4}})",
            rf"({month_re})\s+(\d{{1,2}})\s+(?:to|through)\s+\d{{1,2}},?\s+(\d{{4}})",
            rf"(\d{{1,2}})\s+({month_re})\s+(\d{{4}})",
            rf"({month_re})\s+(\d{{1,2}}),?\s+(\d{{4}})",
        ]

        found = []
        for pat in patterns:
            for m in re.finditer(pat, text):
                g = m.groups()
                try:
                    if g[0].isdigit():
                        day_s, month_s, year_s = g[0], g[1], g[2]
                    else:
                        month_s, day_s, year_s = g[0], g[1], g[2]
                    idx = self._MONTHS.index(month_s.strip()) + 1
                    found.append(datetime(int(year_s), idx, int(day_s)))
                except Exception:
                    continue

        return sorted({d for d in found if self.cutoff <= d <= self.lookahead})

    def _add(self, events, dt, name, source, link=""):
        if not (self.cutoff <= dt <= self.lookahead):
            return
        key = re.sub(r"\s+", " ", name.lower().strip())
        if key in self._seen:
            return
        self._seen.add(key)
        resource = _EVENT_RESOURCES.get(key)
        events.append({
            "date": dt.strftime("%b %d, %Y"),
            "name": name,
            "link": resource or link,
            "source": source,
            "_sort_dt": dt,
        })

    def _fetch_award_shows(self):
        events = []
        for query, display in self._AWARD_SHOWS:
            try:
                r = requests.get(
                    "https://api.tvmaze.com/singlesearch/shows",
                    params={"q": query}, timeout=8,
                )
                if r.status_code != 200:
                    continue
                show_id = r.json().get("id")
                if not show_id:
                    continue

                r2 = requests.get(
                    f"https://api.tvmaze.com/shows/{show_id}",
                    params={"embed": "nextepisode"}, timeout=8,
                )
                if r2.status_code != 200:
                    continue

                data = r2.json()
                ep = (data.get("_embedded") or {}).get("nextepisode")
                if ep and ep.get("airdate"):
                    dt = datetime.strptime(ep["airdate"], "%Y-%m-%d")
                    site = data.get("officialSite") or data.get("url", "")
                    self._add(events, dt, display, "TVmaze", site)
            except Exception as e:
                print(f"      ⚠️ TVmaze '{display}': {e}")
        return events

    def _fetch_fashion_weeks(self):
        events = []
        fetched_urls = {}

        for src in self._FASHION_BODIES:
            url = src["url"]
            if url not in fetched_urls:
                html = self._get(url)
                if not html:
                    fetched_urls[url] = ""
                    continue
                if BS4:
                    try:
                        fetched_urls[url] = BeautifulSoup(html, "html.parser").get_text(" ")
                    except Exception:
                        fetched_urls[url] = html
                else:
                    fetched_urls[url] = html

            text = fetched_urls.get(url, "")
            if not text:
                continue

            text_lower = text.lower()
            dates_found = set()

            for keyword in src["keywords"]:
                pos = 0
                hit = 0
                while hit < 4:
                    pos = text_lower.find(keyword, pos)
                    if pos == -1:
                        break
                    snippet = text[max(0, pos - 80): min(len(text), pos + 300)]
                    for dt in self._extract_dates(snippet):
                        dates_found.add(dt)
                    pos += len(keyword)
                    hit += 1

            allowed = _FASHION_WEEK_MONTH_WINDOWS.get(src["name"])
            for dt in sorted(dates_found):
                if allowed and dt.month not in allowed:
                    continue
                self._add(events, dt, src["name"], src["source"], url)
                break

        return events

    def _fetch_film_festivals_wiki(self):
        events = []
        for base_query, display_name in self._WIKI_FESTIVALS:
            for year in (self.now.year, self.now.year + 1):
                search_q = f"{year} {base_query}"
                try:
                    r = requests.get(
                        "https://en.wikipedia.org/w/api.php",
                        params={"action": "query", "list": "search",
                                "srsearch": search_q, "format": "json", "srlimit": 5},
                        timeout=10,
                    )
                    if r.status_code != 200:
                        continue
                    results = r.json().get("query", {}).get("search", [])
                    if not results:
                        continue
                    best = next((res for res in results if str(year) in res.get("title", "")), results[0])
                    r2 = requests.get(
                        "https://en.wikipedia.org/w/api.php",
                        params={"action": "query", "titles": best["title"],
                                "prop": "extracts", "exintro": True,
                                "explaintext": True, "format": "json"},
                        timeout=10,
                    )
                    if r2.status_code != 200:
                        continue
                    pages = r2.json().get("query", {}).get("pages", {})
                    for page in pages.values():
                        extract = page.get("extract", "")
                        if not extract:
                            continue
                        dates = self._extract_dates(extract)
                        for dt in dates:
                            self._add(events, dt, display_name, "Wikipedia")
                            break
                        break
                except Exception as e:
                    print(f"      ⚠️ Wikipedia '{display_name} {year}': {e}")
        return events

    def _fetch_semi_static(self):
        events = []
        for name, date_str in SEMI_STATIC_EVENTS:
            if not date_str:
                continue
            try:
                dt = datetime.strptime(date_str, "%Y-%m-%d")
                self._add(events, dt, name, "Annual Calendar")
            except Exception:
                continue
        return events

    def _fetch_tmdb_premieres(self):
        events = []
        films = get_tmdb_films()
        for film in films:
            if film["status"] != "Upcoming" or film["popularity"] < 100:
                continue
            try:
                dt = datetime.strptime(film["release_date"], "%Y-%m-%d")
            except Exception:
                continue
            self._add(events, dt, f"{film['title']} (Film Premiere)", "TMDB")
        return events


def _sort_events_chronologically(events):
    def parse_date(event):
        try:
            return datetime.strptime(event.get("date", ""), "%b %d, %Y")
        except ValueError:
            return datetime(2099, 1, 1)
    return sorted(events, key=parse_date)


def get_curated_events(gemini_ranker=None):
    from .ranking import _gemini_select, _deterministic_fallback
    fetcher = EventsFetcher(tmdb_api_key=TMDB_API_KEY)
    all_events = fetcher.fetch_all()

    if not all_events:
        print("   ⚠️ No events found from any live source")
        return []

    candidates = all_events[:40]
    if gemini_ranker and gemini_ranker.is_available() and len(candidates) > MAX_ITEMS["events"]:
        item_lines = [
            f"[{i}] {e['name']} | {e['date']} | Source: {e['source']}"
            for i, e in enumerate(candidates)
        ]
        priority = """Select only six useful upcoming dates for luxury/entertainment leaders.
PRIORITIZE the next 120 days first, then major fashion weeks, Oscars, BAFTAs,
Golden Globes, Cannes, Sundance, Berlinale and the Met Gala. Later editions
may fill remaining slots only. SKIP duplicates, minor events and sports."""
        selected = _gemini_select(
            gemini_ranker, item_lines, "industry events",
            MAX_ITEMS["events"], priority, candidates,
        )
    else:
        selected = _deterministic_fallback(candidates, "industry events", MAX_ITEMS["events"])

    return _sort_events_chronologically(selected)

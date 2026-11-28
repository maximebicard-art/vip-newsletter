#!/usr/bin/env python3
"""
VIP Newsletter — Gemini Ranking Engine
v4.0: Extracted from monolithic v3.36.
v4.0.2: GeminiRanker.rank() takes a caller-controlled max_items (the
newsletter's MAX_ITEMS[category]) instead of a hardcoded 10.
v4.0.4: transient Gemini errors (429/503 "high demand") are retried with
exponential backoff instead of degrading every category to an unranked
first-N fallback in a single burst of 503s.
v4.0.6: request timeout 30s → 60s (read timeouts were exhausting retries
before backoff could help), and the failure fallback is now a deterministic
quality score instead of raw feed order — the 2026-11-28 cold-cache run
shipped Burger King x Deschamps in Brand Partnerships straight from the
first-N fallback.
"""
import os
import re
import time
import requests

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

# v4.0.4: status codes worth retrying. 503 is Gemini's "high demand" spike;
# 429 is rate limiting; the 5xx set covers gateway blips. Anything else
# (400/401/403) fails immediately — retrying a bad request is pointless.
_RETRIABLE_STATUS = {429, 500, 502, 503, 504}
_MAX_ATTEMPTS = 4
_BASE_BACKOFF_S = 5
_MAX_BACKOFF_S = 45


def _deterministic_fallback(items, category, max_items):
    """v4.0.6: last-resort selection when Gemini is down. The old fallback
    returned original_items[:max_items] — raw feed order — which is how QSR
    campaigns and casting noise leaked into the newsletter whenever Gemini
    failed. Scores per category; sorted() is stable, so ties keep feed order
    and behavior is reproducible run-to-run."""
    def _score(it):
        s = 0.0
        src = (it.get("source") or "").lower()
        s += {"gn ambassadors": 6, "gn campaigns": 5, "wwd": 3,
              "wwd beauty": 3, "bof": 3, "vogue": 3}.get(src, 0)
        if category == "ambassadors":
            s += {"explicit": 4, "campaign": 2}.get(it.get("confidence", ""), 0)
        if category in ("partnerships", "industryNews"):
            s += it.get("prestige", 0)
        text = (it.get("headline") or it.get("title") or "").lower()
        if any(k in text for k in ("lvmh", "kering", "chanel", "dior",
                                   "hermès", "hermes", "prada", "gucci",
                                   "cartier", "tiffany")):
            s += 3
        return s

    print(f"      ↳ deterministic fallback for {category}")
    return sorted(items, key=_score, reverse=True)[:max_items]


class GeminiRanker:
    def __init__(self, api_key=""):
        self.api_key = api_key or GEMINI_API_KEY
        self.model = "gemini-3.8-flash"
        self.base = "https://generativelanguage.googleapis.com/v1beta/models"
        self._available = None

    def is_available(self):
        if self._available is None:
            self._available = bool(self.api_key)
        return self._available

    def rank(self, items, category, max_items=10):
        """v4.0.2: max_items is caller-controlled (MAX_ITEMS[category])
        instead of a hardcoded 10 — industryNews/events legitimately want
        more items than partnerships, and Gemini previously ignored that."""
        if not items:
            return []

        item_lines = []
        for i, item in enumerate(items):
            line = f"[{i}] {item.get('headline', item.get('title', ''))}"
            if item.get("source"):
                line += f" | Source: {item['source']}"
            if item.get("summary"):
                line += f" | {item['summary'][:120]}"
            item_lines.append(line)

        priority = self._get_priority(category)
        return _gemini_select(self, item_lines, category, max_items, priority, items)

    def _get_priority(self, category):
        priorities = {
            "industryNews": (
                "PRIORITIZE: 1) C-suite changes, acquisitions, mergers, IPOs, "
                "restructurings, bankruptcy filings 2) Creative-director appointments "
                "3) New store openings, flagship launches, pop-ups 4) Earnings, "
                "revenue results, financial performance 5) Major investment rounds "
                "6) Layoffs, workforce changes. SKIP: routine product launches, "
                "minor collabs, casting-only stories, interviews, profiles, "
                "festival coverage, runway reviews."
            ),
            "ambassadors": (
                "PRIORITIZE: 1) Luxury & prestige brand ambassadors (LVMH, Kering, "
                "Chanel, Dior, Hermès, Prada, Gucci, Cartier, Tiffany, Bulgari, "
                "YSL, Balenciaga, Bottega Veneta, Valentino, Celine, Fendi, "
                "Givenchy, Loewe, Moncler, Burberry, Versace, Armani, Brunello "
                "Cucinelli, Estée Lauder, Lancôme, Shiseido) 2) Mid-tier brand "
                "ambassadors (Nike, Adidas, New Balance, Puma, Uniqlo, Gap, Levi's, "
                "Lacoste, Diesel, Coach, Michael Kors, Kate Spade, Marc Jacobs, "
                "Tommy Hilfiger, Calvin Klein, Fenty, Savage X Fenty, Rihanna, "
                "Puma, Adidas, Nike) 3) High-profile celebrity campaigns "
                "4) Global/house ambassador announcements. SKIP: routine product "
                "launches without ambassador, minor collabs, casting-only stories, "
                "interviews, profiles, festival coverage, runway reviews, "
                "executive appointments, people-moves, store openings."
            ),
            "partnerships": (
                "PRIORITIZE: 1) Luxury brand collabs (LVMH, Kering, Chanel, Dior, "
                "Hermès, Prada, Gucci, Cartier, Tiffany, Bulgari, YSL, Balenciaga, "
                "Bottega Veneta, Valentino, Celine, Fendi, Givenchy, Loewe, Moncler, "
                "Burberry, Versace, Armani, Brunello Cucinelli) 2) Mid-tier brand "
                "collabs (Nike, Adidas, New Balance, Puma, Uniqlo, Gap, Levi's, "
                "Lacoste, Diesel, Coach, Michael Kors, Kate Spade, Marc Jacobs, "
                "Tommy Hilfiger, Calvin Klein, Fenty, Savage X Fenty) 3) Celebrity "
                "x brand capsule collections 4) Limited-edition drops with cultural "
                "significance. SKIP: routine product launches, minor collabs, "
                "casting-only stories, interviews, profiles, festival coverage, "
                "runway reviews, executive appointments, people-moves, store openings."
            ),
            "castings": (
                "PRIORITIZE: 1) A-list talent in major projects 2) Prestige TV/streaming "
                "series 3) Major studio films 4) Notable director attachments "
                "5) High-profile replacements. SKIP: minor roles, background casting, "
                "commercials, music videos, reality TV, web series, student films."
            ),
            "filmProjects": (
                "PRIORITIZE: 1) Major studio productions 2) Prestige indie films "
                "3) Notable director projects 4) Franchise entries 5) Biopics of "
                "significant figures. SKIP: minor indie projects, student films, "
                "short films, direct-to-streaming without notable talent."
            ),
            "tvProjects": (
                "PRIORITIZE: 1) Major streaming platform series 2) Prestige cable "
                "shows 3) Notable creator attachments 4) Franchise/sequel series "
                "5) Limited series with A-list talent. SKIP: reality TV, game shows, "
                "talk shows, minor web series, pilots without notable attachments."
            ),
            "inTheaters": (
                "PRIORITIZE: 1) Major studio releases 2) Prestige indie films "
                "3) Notable director projects 4) Franchise entries 5) Films with "
                "significant cultural buzz. SKIP: minor releases, direct-to-video, "
                "films with limited theatrical runs."
            ),
            "newMusic": (
                "PRIORITIZE: 1) Major artist album releases 2) Notable single drops "
                "3) World/arena tour announcements 4) Residency announcements "
                "5) Significant music video releases. SKIP: minor indie releases, "
                "local shows, club performances, mixtapes without notable artists."
            ),
            "tvPremieres": (
                "PRIORITIZE: 1) Major streaming platform premieres 2) Prestige cable "
                "premieres 3) Notable creator-driven series 4) Franchise/sequel "
                "premieres 5) Limited series with A-list talent. SKIP: reality TV, "
                "game shows, talk shows, minor web series."
            ),
        }
        return priorities.get(category, "")


def _gemini_select(ranker, item_lines, category, max_items, priority, original_items):
    if not item_lines:
        return []

    prompt = f"""You are curating VIP & Industry News for a high-end fashion and entertainment newsletter.

Category: {category}

Here are the candidate items (each line is [index] headline | source | summary):

{chr(10).join(item_lines)}

{priority}

Please select the TOP {max_items} most newsworthy items for this category.
Return ONLY a comma-separated list of the selected indices (e.g., "0, 3, 5, 7").
If fewer than {max_items} items are truly newsworthy, return fewer indices.
Do not include any explanation or commentary."""

    # v4.0.4: retry transient failures. The 2026-11-16 run logged four 503s
    # in one burst ("high demand") and every category silently fell back to
    # unranked first-N items. Gemini spikes are short-lived, so we retry
    # with exponential backoff (5s → 10s → 20s, honoring Retry-After when
    # provided) before giving up. Worst-case added latency ≈ 35s.
    resp = None
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            resp = requests.post(
                f"{ranker.base}/{ranker.model}:generateContent?key={ranker.api_key}",
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=60,
            )
        except requests.RequestException as e:
            # Network-level failure (DNS, timeout, reset) — also retriable.
            if attempt < _MAX_ATTEMPTS:
                delay = min(_BASE_BACKOFF_S * (2 ** (attempt - 1)), _MAX_BACKOFF_S)
                print(f"      ⚠️ Gemini request error for {category} (attempt {attempt}/{_MAX_ATTEMPTS}): {e} — retrying in {delay}s")
                time.sleep(delay)
                continue
            print(f"      ⚠️ Gemini ranking error for {category}: {e}")
            return _deterministic_fallback(original_items, category, max_items)

        if resp.status_code == 200:
            break

        if resp.status_code in _RETRIABLE_STATUS and attempt < _MAX_ATTEMPTS:
            retry_after = resp.headers.get("Retry-After", "").strip()
            delay = int(retry_after) if retry_after.isdigit() else \
                min(_BASE_BACKOFF_S * (2 ** (attempt - 1)), _MAX_BACKOFF_S)
            print(f"      ⚠️ Gemini API error {resp.status_code} for {category} (attempt {attempt}/{_MAX_ATTEMPTS}) — retrying in {delay}s")
            time.sleep(delay)
        else:
            print(f"      ⚠️ Gemini API error {resp.status_code}: {resp.text[:200]}")
            return _deterministic_fallback(original_items, category, max_items)
    else:
        # Loop exhausted without a 200 (only reachable if the last response
        # was retriable but we were out of attempts — the in-loop branch
        # already returned for that case, so this is a safety net).
        return _deterministic_fallback(original_items, category, max_items)

    try:
        text = resp.json().get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
    except (ValueError, IndexError, KeyError, AttributeError) as e:
        print(f"      ⚠️ Gemini response parse error for {category}: {e}")
        return _deterministic_fallback(original_items, category, max_items)

    indices = [int(x.strip()) for x in re.findall(r"\b\d+\b", text) if int(x.strip()) < len(original_items)]
    selected = [original_items[i] for i in indices]
    print(f"      ✓ Gemini selected {len(selected)}/{len(original_items)} for {category}")
    return selected

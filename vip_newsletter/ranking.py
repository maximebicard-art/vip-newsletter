#!/usr/bin/env python3
"""Gemini selection followed by deterministic editorial hierarchy."""
import os
import re
import time
from datetime import datetime
import requests

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
_RETRIABLE_STATUS = {429, 500, 502, 503, 504}
_MAX_ATTEMPTS = 4
_BASE_BACKOFF_S = 5
_MAX_BACKOFF_S = 45
_SOURCE_CAPS = {
    "industryNews": 4, "ambassadors": 3, "partnerships": 3,
    "castings": 4, "filmProjects": 3, "tvProjects": 3, "newMusic": 2,
}


def _text(item):
    return f"{item.get('headline') or item.get('title') or item.get('name') or ''} {item.get('summary') or ''}".lower()


def _is_ceo_appointment(text):
    """Catch appointments even when the executive's name separates verb and title."""
    return bool(re.search(
        r"\b(?:names?|named|naming|appoints?|appointed|taps?|tapped|promotes?|promoted)\b"
        r"[^.]{0,100}\b(?:ceo|chief executive(?: officer)?)\b",
        text,
    ))


def _source_score(source):
    source = (source or "").lower()
    if source.startswith("bof") or source.startswith("business of fashion"):
        return 7
    if source.startswith("wwd") or source.startswith("vogue business"):
        return 6
    if source.startswith("variety") or source.startswith("thr") or source.startswith("the hollywood"):
        return 5
    if source.startswith("deadline") or source.startswith("drapers"):
        return 4
    if source.startswith("pitchfork") or source.startswith("rolling stone") or source.startswith("billboard"):
        return 4
    if source.startswith("fashionnetwork"):
        return 2
    return 1


_GLOBAL_FLAGSHIP_BRANDS = (
    "louis vuitton", "lvmh", "dior", "chanel", "hermès", "hermes", "gucci",
    "kering", "prada", "richemont", "cartier", "tiffany", "bulgari",
    "saint laurent", "balenciaga", "bottega veneta", "valentino", "celine",
    "fendi", "givenchy", "loewe", "burberry", "versace", "armani", "puig",
)
_REGIONAL_CEO_SCOPE = re.compile(
    r"\b(?:for|of|to lead)\b[^.]{0,45}\b(?:emea|europe|americas|north america|"
    r"asia[ -]pacific|apac|middle east|united kingdom|uk|france)\b"
)


def _is_global_flagship_ceo(text):
    """A flagship-house CEO move is more material than an unknown brand's CEO move."""
    return any(re.search(rf"\b{re.escape(brand)}\b", text) for brand in _GLOBAL_FLAGSHIP_BRANDS)


def _is_roundup_item(item):
    """Roundups recycle several announcements and must not compete with the originals."""
    return any(signal in _text(item) for signal in (
        "people moves", "this week's fashion retail", "this week’s fashion retail",
        "roundup", "collaborations to know", "december collaborations",
    ))


def _is_major_partnership_lead(item):
    """Seasonal capsules and routine product drops are never opening-story material."""
    text = _text(item)
    if any(signal in text for signal in (
        "holiday capsule", "holiday collection", "kithmas", "annual collection",
        "debut collaboration", "fresh take", "unveil the air max", "wallabee",
    )):
        return False
    strategic_signals = (
        "global collaboration", "global partnership", "strategic partnership",
        "long-term partnership", "long term partnership", "multi-year partnership",
        "multiyear partnership", "creative partnership",
    )
    return float(item.get("prestige") or 0) >= 3 and any(signal in text for signal in strategic_signals)


def editorial_score(item, category):
    """Transparent post-Gemini score: impact first, prestige and source second."""
    text = _text(item)
    score = float(_source_score(item.get("source")))
    score += 2 * float(item.get("prestige") or 0)

    if category == "industryNews":
        ceo_signals = ("names ceo", "named ceo", "new ceo", "appoints ceo", "chief executive")
        if _is_ceo_appointment(text) or any(signal in text for signal in ceo_signals):
            # The title alone is not the story: brand materiality and mandate scope matter.
            score += 42
            if _is_global_flagship_ceo(text):
                score += 20
            if _REGIONAL_CEO_SCOPE.search(text):
                score -= 16
        else:
            impact_groups = [
                (64, ("acquires", "acquisition", "merger", "majority stake", "takeover bid", "buys ")),
                (50, ("luxury division", "new division", "chief marketing", "chief communications", "to lead avenue")),
                (46, ("creative director", "artistic director", "design director")),
                (40, ("bankruptcy", "restructuring", "layoffs", "receivership", "insolvency")),
                (36, ("earnings", "revenue", "quarterly results", "fiscal", "ipo", "valuation")),
                (30, ("steps down", "resigns", "departs", "leaves", "named president", "managing director")),
                (10, ("new store", "opens store", "flagship", "boutique", "pop-up")),
            ]
            for points, signals in impact_groups:
                if any(signal in text for signal in signals):
                    score += points
                    break
        if any(signal in text for signal in ("real estate", "flipkart", "defshop", "secret sales", "iconix", "pony")):
            score -= 18
        if any(signal in text for signal in (
            "interview", "profile", "roundup", "collaboration", "capsule",
            "what makes a good", "why louis vuitton changed", "takes us to",
        )):
            score -= 30
    elif category == "ambassadors":
        score += {"explicit": 22, "campaign": 12}.get(item.get("confidence"), 0)
        if any(signal in text for signal in ("global ambassador", "house ambassador", "new face")):
            score += 10
    elif category == "partnerships":
        if any(signal in text for signal in ("capsule", "limited edition", "limited-edition", "collaboration")):
            score += 8
        if any(signal in text for signal in ("roundup", "collaborations to know", "december collaborations")):
            score -= 40
    elif category == "castings":
        if any(signal in text for signal in ("joins cast", "cast in", "set to star", "to star", "toplines", "to play")):
            score += 12
        if any(signal in text for signal in ("netflix", "hbo", "apple tv", "amazon", "marvel", "disney", "a24")):
            score += 5
    elif category in ("filmProjects", "tvProjects"):
        if any(signal in text for signal in ("greenlit", "in production", "in development", "ordered", "release date")):
            score += 12
        if any(signal in text for signal in ("sequel", "franchise", "limited series", "a24", "netflix", "hbo")):
            score += 5
    elif category == "newMusic":
        if any(signal in text for signal in ("new album", "announces album", "album out", "releases album", "debut album")):
            score += 22
        elif any(signal in text for signal in ("new single", "shares new", "drops new", "new song", "out now")):
            score += 16
        elif any(signal in text for signal in ("new ep", "music video", "new music")):
            score += 10
        if any(signal in text for signal in ("tour", "tour dates", "residency", "concert")):
            score -= 60
        if any(signal in text for signal in ("lana del rey", "damon albarn", "justice", "don toliver", "2 chainz", "king gizzard", "the distillers")):
            score += 8
    elif category == "tvPremieres":
        score += min(float(item.get("rating") or 0), 10) * 2
        if item.get("is_new_series"):
            score += 6
        genres = " ".join(item.get("genres") or []).lower()
        if any(g in genres for g in ("reality", "game show", "talk show")):
            score -= 100
        if any(g in genres for g in ("drama", "thriller", "science-fiction", "comedy")):
            score += 5

    published = item.get("published")
    if isinstance(published, datetime):
        age_days = max(0, (datetime.now() - published).days)
        score += max(0, 4 - age_days * 0.5)
    return score


def _event_score(item):
    text = _text(item)
    score = 0.0
    for points, signals in (
        (50, ("fashion week", "pitti uomo")),
        (46, ("oscars", "academy awards", "bafta", "grammy", "emmy", "golden globe")),
        (42, ("cannes", "venice film", "toronto international", "sundance", "berlinale", "tribeca")),
        (38, ("met gala", "british fashion awards", "cfda", "lacma")),
    ):
        if any(signal in text for signal in signals):
            score += points
            break
    try:
        dt = datetime.strptime(item.get("date", ""), "%b %d, %Y")
        days = max(0, (dt - datetime.now()).days)
        score += max(0, 35 - days / 4)
    except ValueError:
        pass
    return score


def _deterministic_fallback(items, category, max_items):
    print(f"      ↳ deterministic editorial ranking for {category}")
    scorer = _event_score if category == "industry events" else lambda item: editorial_score(item, category)
    return sorted(items, key=scorer, reverse=True)[:max_items]


def finalize_category(items, category, max_items):
    """Re-sort after Gemini, cap dominant sources, then backfill if necessary."""
    ranked = sorted(items, key=lambda item: editorial_score(item, category), reverse=True)
    cap = _SOURCE_CAPS.get(category)
    if not cap:
        return ranked[:max_items]
    selected, deferred, counts = [], [], {}
    for item in ranked:
        source = (item.get("source") or "Unknown").lower()
        if counts.get(source, 0) < cap:
            selected.append(item)
            counts[source] = counts.get(source, 0) + 1
        else:
            deferred.append(item)
        if len(selected) >= max_items:
            break
    if len(selected) < max_items:
        selected_ids = {id(item) for item in selected}
        selected.extend(item for item in ranked if id(item) not in selected_ids)
    return selected[:max_items]


def build_top_stories(data, max_items=5):
    """Lead with business news; add lifestyle leads only when they clear a quality bar."""
    categories = ("industryNews", "ambassadors", "partnerships")
    labels = {"industryNews": "Industry", "ambassadors": "Ambassador", "partnerships": "Partnership"}
    minimum_scores = {"industryNews": float("-inf"), "ambassadors": 25, "partnerships": 20}
    ranked = {
        category: sorted(
            (item for item in data.get(category, []) if not _is_roundup_item(item)),
            key=lambda item: editorial_score(item, category),
            reverse=True,
        )
        for category in categories
    }
    chosen = []
    existing = set()

    def identity(item):
        return item.get("link") or item.get("headline") or item.get("title")

    def add(category, item):
        chosen.append((category, item))
        existing.add(identity(item))

    def lead_eligible(category, item):
        if editorial_score(item, category) < minimum_scores[category]:
            return False
        return category != "partnerships" or _is_major_partnership_lead(item)

    for item in ranked["industryNews"][:min(3, max_items)]:
        add("industryNews", item)

    # Diversity is desirable, never mandatory: a routine capsule must not displace a major CEO move.
    for category in ("ambassadors", "partnerships"):
        if len(chosen) >= max_items:
            break
        if ranked[category] and lead_eligible(category, ranked[category][0]):
            add(category, ranked[category][0])

    if len(chosen) < max_items:
        candidates = []
        for category in categories:
            for item in ranked[category]:
                if identity(item) in existing:
                    continue
                score = editorial_score(item, category)
                if lead_eligible(category, item):
                    candidates.append((score, category, item))
        candidates.sort(key=lambda candidate: candidate[0], reverse=True)
        for _, category, item in candidates[:max_items - len(chosen)]:
            add(category, item)

    chosen.sort(key=lambda pair: editorial_score(pair[1], pair[0]), reverse=True)
    leads = []
    for category, item in chosen[:max_items]:
        lead = dict(item)
        lead["category_label"] = labels[category]
        leads.append(lead)
    return leads


def remove_top_story_repeats(data):
    """Show each lead once; the detailed sections contain only additional stories."""
    leads = data.get("topStories", [])
    lead_links = {item.get("link") for item in leads if item.get("link")}
    lead_headlines = {
        re.sub(r"\s+", " ", (item.get("headline") or "").strip().lower())
        for item in leads if item.get("headline")
    }
    for category in ("industryNews", "ambassadors", "partnerships"):
        kept = []
        for item in data.get(category, []):
            headline = re.sub(r"\s+", " ", (item.get("headline") or "").strip().lower())
            if _is_roundup_item(item):
                continue
            if (item.get("link") and item.get("link") in lead_links) or headline in lead_headlines:
                continue
            kept.append(item)
        data[category] = kept
    return data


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
        if not items:
            return []
        if not self.is_available():
            return finalize_category(_deterministic_fallback(items, category, max_items), category, max_items)
        item_lines = []
        for i, item in enumerate(items):
            line = f"[{i}] {item.get('headline', item.get('title', ''))}"
            if item.get("source"):
                line += f" | Source: {item['source']}"
            published = item.get("published") or item.get("date")
            if isinstance(published, datetime):
                published = published.strftime("%Y-%m-%d")
            if published:
                line += f" | Date: {published}"
            if item.get("summary"):
                line += f" | {item['summary'][:160]}"
            item_lines.append(line)
        selected = _gemini_select(self, item_lines, category, max_items, self._get_priority(category), items)
        return finalize_category(selected, category, max_items)

    def _get_priority(self, category):
        priorities = {
            "industryNews": "PRIORITIZE C-suite changes, acquisitions, restructurings, luxury-group strategy, creative-director appointments and major financial results. Demote store activity, installations, collaborations, interviews, profiles and peripheral retail stories.",
            "ambassadors": "PRIORITIZE only newly announced luxury/prestige ambassador appointments and new celebrity campaigns. SKIP retrospectives, style roundups, interviews, vintage edits, executive appointments and mere brand mentions.",
            "partnerships": "PRIORITIZE individual, newly announced luxury or culturally significant collaborations. SKIP roundups, interviews, ambassador appointments, earnings stories and routine product launches.",
            "castings": "PRIORITIZE confirmed A-list casting in major films and prestige series. SKIP corporate promotions, interviews, panels, controversies, screenplay stories, reality TV and commercials.",
            "filmProjects": "PRIORITIZE major studio and prestige films newly greenlit, financed, scheduled or entering production. SKIP casting-only stories, interviews, reviews and promotional panels.",
            "tvProjects": "PRIORITIZE major streaming/prestige series newly ordered, developed or entering production. SKIP casting-only stories, reality TV, interviews and promotional panels.",
            "newMusic": "PRIORITIZE major album, EP, single and song releases from the last seven days. SKIP tour dates, residencies, concerts, playlists and retrospective music coverage.",
            "tvPremieres": "PRIORITIZE notable scripted streaming and prestige cable premieres. SKIP reality TV, game shows, talk shows, minor web series and metadata artefacts.",
        }
        return priorities.get(category, "")


def _gemini_select(ranker, item_lines, category, max_items, priority, original_items):
    if not item_lines:
        return []
    prompt = f"""You are curating VIP & Industry News for luxury marketing and communications leaders.
Current date: {datetime.now().strftime('%Y-%m-%d')}. Category: {category}.
Candidates are [index] headline | source | publication date | summary.
{chr(10).join(item_lines)}
{priority}
Select the TOP {max_items} most newsworthy items. Prefer current-week announcements and reject old or misclassified items.
Return ONLY a comma-separated list of unique indices. Return fewer only when fewer items genuinely qualify."""
    resp = None
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            resp = requests.post(
                f"{ranker.base}/{ranker.model}:generateContent?key={ranker.api_key}",
                json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=60)
        except requests.RequestException as e:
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
            delay = int(retry_after) if retry_after.isdigit() else min(_BASE_BACKOFF_S * (2 ** (attempt - 1)), _MAX_BACKOFF_S)
            print(f"      ⚠️ Gemini API error {resp.status_code} for {category} (attempt {attempt}/{_MAX_ATTEMPTS}) — retrying in {delay}s")
            time.sleep(delay)
        else:
            print(f"      ⚠️ Gemini API error {resp.status_code}: {resp.text[:200]}")
            return _deterministic_fallback(original_items, category, max_items)
    else:
        return _deterministic_fallback(original_items, category, max_items)
    try:
        text = resp.json().get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
    except (ValueError, IndexError, KeyError, AttributeError) as e:
        print(f"      ⚠️ Gemini response parse error for {category}: {e}")
        return _deterministic_fallback(original_items, category, max_items)
    indices = []
    for value in re.findall(r"\b\d+\b", text):
        index = int(value)
        if index < len(original_items) and index not in indices:
            indices.append(index)
    selected = [original_items[i] for i in indices[:max_items]]
    if len(selected) < max_items:
        selected_ids = {id(item) for item in selected}
        for item in _deterministic_fallback(original_items, category, len(original_items)):
            if id(item) not in selected_ids:
                selected.append(item)
                selected_ids.add(id(item))
            if len(selected) >= max_items:
                break
    print(f"      ✓ Gemini selected {len(indices)}; {len(selected)} retained for {category}")
    return selected

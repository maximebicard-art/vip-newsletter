#!/usr/bin/env python3
"""Editorial routing, strict category gates and content formatting."""
import re
from .config import (
    CLASSIFIERS, ENTERTAINMENT_SOURCES, RSS_SOURCES, CATEGORY_MAP,
    classify_news_hardness, partnership_prestige, looks_like_explicit_ambassador,
    looks_like_ambassador_campaign, _clean_headline, is_job_listing,
    escape_rss, strip_html,
)
from .dedup import is_near_duplicate, _dedup_text
from .cache import get_sent_story_keys, is_item_fresh

MASS_MARKET_BLOCKLIST = (
    "burger king", "mcdonald", "kfc", "taco bell", "wendy's", "subway",
    "pizza hut", "domino's", "five guys", "lidl", "aldi", "primark",
    "shein", "temu", "action", "gifi", "carrefour", "auchan",
    "intermarché", "intermarche", "netto", "leader price", "cora",
    "leclerc", "système u", "systeme u", "sports direct", "cdiscount",
)

_NON_NEWS_SIGNALS = (
    "interview", "q&a", "in conversation", "talks about", "reflects on",
    "opens up about", "speaks with", "on working with", "on his career",
    "on her career", "best looks", "best celine looks", "style evolution",
    "fashion moments", "style file", "retrospective", "how jin wears",
    "how to wear", "wears fred", "vintage selection", "roundup",
    "december collaborations", "collaborations to know", "gift guide",
    "people moves", "this week's fashion retail", "this week’s fashion retail",
    "fit check", "on the art of", "stylish host", "embraces an", "new style at",
    "masters layering", "best dressed", "red carpet", "style evolution",
    "these are ", "favorite", "favourite", "perfect gift",
)
_ENTERTAINMENT_NOISE = _NON_NEWS_SIGNALS + (
    "apologizes", "apologises", "apology", "screenplay", "script page",
    "ccxp", "comic-con panel", "watch the panel", "studio promotions",
    "executive promotions", "named president", "names president", "promoted to",
)
_BUSINESS_SIGNALS = (
    "acquires", "acquisition", "merger", "majority stake", "takeover bid",
    "ipo", "bankruptcy", "restructuring", "earnings", "revenue", "results",
    "names ceo", "named ceo", "appoints ceo", "appointed ceo", "new ceo",
    "chief executive", "creative director", "artistic director", "steps down",
    "resigns", "leaves", "departs", "to lead", "to head", "named president",
    "names president", "chief marketing", "chief communications", "new division",
    "luxury division", "managing director", "general manager",
)
_AMBASSADOR_ACTIONS = (
    "names", "named", "appoints", "appointed", "joins", "becomes", "welcomes",
    "signs", "signed", "taps", "tapped", "fronts", "stars in", "new face",
    "new ambassador", "new global ambassador", "new house ambassador",
    "new campaign", "campaign starring", "campaign star", "debut campaign",
    "nouvelle égérie", "nouvel ambassadeur", "devient l'égérie",
)
_PARTNERSHIP_SIGNALS = (
    "collaborat", "capsule", "co-branded", "co-designed", "teams up",
    "team up", "joins forces", "partners with", "partnership with", "links up",
    "limited-edition", "limited edition", " x ", " × ", " x", "× ",
)
_CASTING_SIGNALS = (
    "cast in", "joins cast", "joins the cast", "set to star", "to star in",
    "lands role", "to play", "cast as", "to portray", "toplines", "boards",
    "boarded", "joins ", "added to cast", "cast additions", "reprises role",
    "returns for", "returning to", "to direct", "to produce", "to lead",
    "set for lead role", "lead role", "exits",
)
_PROJECT_SIGNALS = (
    "greenlit", "in development", "in production", "starts filming",
    "begins filming", "wraps production", "release date", "sets premiere",
    "ordered", "series order", "adaptation", "sequel", "prequel", "reboot",
    "spinoff", "feature film", "biopic", "picked up",
)


def _passes_classifier(text_lower, classifier):
    if not text_lower:
        return False
    if any(exc in text_lower for exc in classifier.get("exclude", [])):
        return False
    must_have = classifier.get("must_have", [])
    if must_have and not any(mh in text_lower for mh in must_have):
        return False
    return any(kw in text_lower for kw in classifier.get("keywords", []))


def _clean_summary(summary, title, source=""):
    text = strip_html(summary)
    title_plain = strip_html(title).strip()
    if title_plain and text.lower().startswith(title_plain.lower()):
        text = text[len(title_plain):].lstrip(" \t\r\n:-–—|")
    for boilerplate in (
        "The World’s Fashion Business News", "The World's Fashion Business News",
        "The post appeared first on", "Read more →", "Read more",
    ):
        text = text.replace(boilerplate, " ")
    if source:
        text = re.sub(rf"\s*[-–—|]?\s*{re.escape(source)}\s*$", "", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip(" :-–—|")
    norm = lambda s: re.sub(r"[^a-z0-9]+", "", (s or "").lower())
    if not text or (title_plain and norm(text) == norm(title_plain)):
        return ""
    if title_plain and norm(text).startswith(norm(title_plain)) and len(text) - len(title_plain) < 35:
        return ""
    return text[:360].strip()


def _is_non_news(text):
    return any(signal in text for signal in _NON_NEWS_SIGNALS)


def _has_any_signal(text, signals):
    """Avoid routing a person named Mergers as a mergers-and-acquisitions story."""
    return any(
        re.search(rf"(?<!\w){re.escape(signal.strip())}(?!\w)", text)
        for signal in signals
    )


def _is_partnership(text):
    return any(signal in text for signal in _PARTNERSHIP_SIGNALS) and not _is_non_news(text)


def _is_ambassador_announcement(text):
    if _is_non_news(text):
        return False
    has_role = looks_like_explicit_ambassador(text) or looks_like_ambassador_campaign(text)
    return has_role and any(action in text for action in _AMBASSADOR_ACTIONS)


def _route_lifestyle_category(text, target, headline=""):
    """Business news wins; a headline-level collaboration beats summary-only campaign wording."""
    if _has_any_signal(text, _BUSINESS_SIGNALS):
        return "industryNews"
    if headline and _is_partnership(headline):
        return "partnerships"
    if _is_ambassador_announcement(text):
        return "ambassadors"
    if _is_partnership(text):
        return "partnerships"
    return target


def _route_entertainment_category(text, target, source):
    if any(signal in text for signal in _ENTERTAINMENT_NOISE):
        return None
    is_casting = any(signal in text for signal in _CASTING_SIGNALS)
    is_project = any(signal in text for signal in _PROJECT_SIGNALS)
    if is_casting:
        return "castings"
    if is_project:
        if target == "castings":
            return "tvProjects" if "tv" in source.lower() or "series" in text else "filmProjects"
        return target
    return None


def _format_industry_news(item):
    title, summary = item.get("title", ""), item.get("summary", "")
    text_lower = f"{title} {summary}".lower()
    if is_job_listing(title, summary):
        return None
    if _is_non_news(text_lower):
        return None
    source = item.get("source", "")
    if source.lower() in {"stratégies", "la réclame"}:
        sector_signals = (
            "fashion", "mode", "luxury", "luxe", "beauty", "beauté", "parfum",
            "fragrance", "cosmetic", "cosmétique", "retail", "lvmh", "kering",
            "richemont", "dior", "chanel", "hermès", "hermes", "gucci", "prada",
        )
        if not any(signal in text_lower for signal in sector_signals):
            return None
    hardness = classify_news_hardness(text_lower)
    if any(s in text_lower for s in ("pop-up", "installation", "selfridges takeover", "exhibition", "content series")) \
            and not any(s in text_lower for s in _BUSINESS_SIGNALS):
        hardness = "soft"
    prestige = 0
    if hardness == "hard":
        prestige = 3 if any(b in text_lower for b in {
            "lvmh", "louis vuitton", "kering", "chanel", "dior", "hermès", "hermes", "prada",
            "gucci", "cartier", "tiffany", "bulgari", "ysl", "saint laurent",
            "balenciaga", "bottega veneta", "valentino", "celine", "fendi",
            "givenchy", "loewe", "moncler", "burberry", "versace", "armani",
        }) else 2
    return {"headline": escape_rss(title), "summary": escape_rss(_clean_summary(summary, title, item.get("source", ""))),
            "link": item.get("link", ""), "source": item.get("source", ""),
            "hardness": hardness, "prestige": prestige}


def _extract_ambassador(item):
    title, summary = item.get("title", ""), item.get("summary", "")
    text_lower = f"{title} {summary}".lower()
    if is_job_listing(title, summary) or not _is_ambassador_announcement(text_lower):
        return None
    # Generic Google News searches surface ambassadors for food, luggage and
    # other unrelated sectors. They need a recognized in-scope brand; editorial
    # fashion/beauty sources can still introduce emerging labels not listed yet.
    generic_aggregator = item.get("source", "").lower() in {"gn ambassadors", "gn campaigns"}
    if generic_aggregator and partnership_prestige(text_lower) == 0:
        return None
    confidence = "explicit" if looks_like_explicit_ambassador(text_lower) else "campaign"
    return {"headline": escape_rss(title), "summary": escape_rss(_clean_summary(summary, title, item.get("source", ""))),
            "link": item.get("link", ""), "source": item.get("source", ""),
            "talent": "", "brand": "", "confidence": confidence,
            "prestige": partnership_prestige(text_lower)}


def _extract_partnership(item):
    title, summary = item.get("title", ""), item.get("summary", "")
    text_lower = f"{title} {summary}".lower()
    if is_job_listing(title, summary) or not _is_partnership(text_lower):
        return None
    return {"headline": escape_rss(title), "summary": escape_rss(_clean_summary(summary, title, item.get("source", ""))),
            "link": item.get("link", ""), "source": item.get("source", ""),
            "prestige": partnership_prestige(text_lower)}


def _format_item(item, category):
    item = dict(item)
    item["title"] = _clean_headline(strip_html(item.get("title", ""))) or item.get("title", "")
    item["summary"] = strip_html(item.get("summary", ""))
    if category == "industryNews":
        formatted = _format_industry_news(item)
    elif category == "ambassadors":
        formatted = _extract_ambassador(item)
    elif category == "partnerships":
        formatted = _extract_partnership(item)
    elif category in ("castings", "filmProjects", "tvProjects"):
        formatted = {"headline": escape_rss(item.get("title", "")),
                     "summary": escape_rss(_clean_summary(item.get("summary", ""), item.get("title", ""), item.get("source", ""))),
                     "link": item.get("link", ""), "source": item.get("source", "")}
    else:
        return None
    if formatted:
        formatted["published"] = item.get("published")
        formatted["first_seen"] = item.get("first_seen")
    return formatted


def _is_duplicate(new_item, existing_items, category=None):
    new_text = _dedup_text(new_item)
    return bool(new_text) and any(is_near_duplicate(new_text, _dedup_text(existing)) for existing in existing_items)


def apply_limits(items, max_count):
    return items[:max_count]


def apply_industry_news_tier(items):
    from .ranking import editorial_score
    return sorted(items, key=lambda item: editorial_score(item, "industryNews"), reverse=True)


def valid_ambassador_brand(brand):
    if not brand or len(brand) <= 1:
        return False
    trivial = {"the", "a", "an", "new", "old", "big", "small", "his", "her",
               "first", "latest", "global", "official"}
    words = {w.strip(".'’").lower() for w in brand.split() if w.strip(".'’")}
    return bool(words) and not words <= trivial


def categorize_content(raw_items, now=None, sent_keys=None):
    """Categorize each story once, globally, inside the weekly freshness window."""
    categorized = {cat: [] for cat in CATEGORY_MAP.values()}
    categorized.update({"events": [], "inTheaters": [], "newMusic": [], "tvPremieres": []})
    sent_keys = get_sent_story_keys() if sent_keys is None else sent_keys
    seen_items = []
    seen_categories = {}
    stats = {"stale": 0, "sent": 0, "duplicates": 0, "rejected": 0, "grouped": 0}

    for item in raw_items:
        title, summary = item.get("title", ""), item.get("summary", "")
        source = item.get("source", "")
        text_lower = f"{title} {summary}".lower()
        if is_job_listing(title, summary):
            continue
        if not is_item_fresh(item, now=now):
            stats["stale"] += 1
            continue

        assigned = False
        for feed_key, original_cat in CATEGORY_MAP.items():
            if assigned:
                break
            if not any(src["source"] == source for src in RSS_SOURCES.get(feed_key, [])):
                continue
            if original_cat in ("industryNews", "ambassadors", "partnerships"):
                target_cat = _route_lifestyle_category(text_lower, original_cat, title.lower())
            else:
                target_cat = _route_entertainment_category(text_lower, original_cat, source)
            if not target_cat:
                stats["rejected"] += 1
                continue
            if target_cat in ("ambassadors", "partnerships") and any(p in text_lower for p in MASS_MARKET_BLOCKLIST):
                stats["rejected"] += 1
                continue
            if target_cat == "industryNews":
                passes = True
            elif target_cat == "partnerships" and _is_partnership(title.lower()):
                # A direct collaboration headline must not be rejected because its
                # RSS summary lacks one of the generic partnership keyword phrases.
                passes = True
            elif target_cat == "castings" and any(signal in title.lower() for signal in _CASTING_SIGNALS):
                passes = True
            else:
                passes = _passes_classifier(text_lower, CLASSIFIERS.get(target_cat, {}))
            if not passes:
                continue
            formatted = _format_item(item, target_cat)
            if not formatted:
                stats["rejected"] += 1
                continue
            from .cache import story_key
            if story_key(formatted) in sent_keys:
                stats["sent"] += 1
                assigned = True
                break
            if _is_duplicate(formatted, seen_items, target_cat):
                stats["duplicates"] += 1
                existing = next((old for old in seen_items
                                 if is_near_duplicate(_dedup_text(formatted), _dedup_text(old))), None)
                # Two different talents joining one project are related news,
                # not a duplicate. Keep one project entry with both announcements.
                if existing is not None and seen_categories.get(id(existing)) == target_cat \
                        and target_cat in ("castings", "filmProjects", "tvProjects"):
                    split = re.compile(r"\s+(?:joins|boards|cast in|set to star|to star|toplines|to direct|to produce)\s+", re.I)
                    old_subject = split.split(existing.get("headline", ""), maxsplit=1)[0]
                    new_subject = split.split(formatted.get("headline", ""), maxsplit=1)[0]
                    if old_subject and new_subject and old_subject.lower() != new_subject.lower():
                        existing.setdefault("related_items", []).append(formatted)
                        stats["grouped"] += 1
                assigned = True
                break
            categorized[target_cat].append(formatted)
            seen_items.append(formatted)
            seen_categories[id(formatted)] = target_cat
            assigned = True

        if not assigned and source in ENTERTAINMENT_SOURCES:
            for ent_cat in ("castings", "filmProjects", "tvProjects"):
                target_cat = _route_entertainment_category(text_lower, ent_cat, source)
                if target_cat != ent_cat or not _passes_classifier(text_lower, CLASSIFIERS.get(ent_cat, {})):
                    continue
                formatted = _format_item(item, ent_cat)
                if formatted and not _is_duplicate(formatted, seen_items, ent_cat):
                    from .cache import story_key
                    if story_key(formatted) not in sent_keys:
                        categorized[ent_cat].append(formatted)
                        seen_items.append(formatted)
                        seen_categories[id(formatted)] = ent_cat
                        assigned = True
                        break

    print("   🧹 Editorial gates: " + ", ".join(f"{k}={v}" for k, v in stats.items()))
    return categorized

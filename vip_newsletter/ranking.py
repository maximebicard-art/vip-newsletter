#!/usr/bin/env python3
"""Gemini selection followed by deterministic editorial hierarchy."""
import json
import os
import random
import re
import time
from datetime import datetime
import requests

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
_RETRIABLE_STATUS = {429, 500, 502, 503, 504}
_TRANSIENT_STATUS = {500, 502, 503, 504}
_MAX_ATTEMPTS = 4
_BASE_BACKOFF_S = 5
_MAX_BACKOFF_S = 45
_GEMINI_BUDGET_S = 240
_CIRCUIT_FAILURE_THRESHOLD = 2
_DAILY_QUOTA_SIGNALS = (
    "perday", "per_day", "per day", "daily", "requestsperday",
    "generate_requests_per_day", "rpd",
)
_SOURCE_CAPS = {
    "industryNews": 4, "ambassadors": 3, "partnerships": 3,
    "castings": 4, "filmProjects": 3, "tvProjects": 3, "newMusic": 2,
}


def _text(item):
    return f"{item.get('headline') or item.get('title') or item.get('name') or ''} {item.get('summary') or ''}".lower()


def _headline_text(item):
    """Editorial impact must come from the headline, not incidental RSS-summary words."""
    return (item.get("headline") or item.get("title") or item.get("name") or "").lower()


def _has_any(text, signals):
    """Match complete words/phrases: 'Mergers' is a surname, not a merger."""
    return any(
        re.search(rf"(?<!\w){re.escape(signal.strip())}(?!\w)", text)
        for signal in signals
    )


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


_PERIPHERAL_INDUSTRY_SIGNALS = (
    "walmart", "flipkart", "sportsshoes.com", "sports shoes", "real estate",
    "defshop", "secret sales", "iconix", "pony", "arkose", "orixa",
)
_NON_LEAD_ANALYSIS_SIGNALS = (
    "interview", "profile", "roundup", "signals", "booms", "inside ",
    "recent surge", "what makes", "why ", "explained", "analysis",
)
_MATERIAL_INDUSTRY_SIGNALS = (
    "acquires", "acquisition", "majority stake", "takeover bid", "buys",
    "chief marketing", "chief communications", "chief brand", "chief creative",
    "creative director", "artistic director", "design director", "new division",
    "luxury division", "bankruptcy", "restructuring", "layoffs", "receivership",
    "insolvency", "earnings", "revenue", "quarterly results", "fiscal", "ipo",
    "valuation", "steps down", "resigns", "departs", "named president",
)


def _is_material_industry_lead(item):
    """Only material, in-scope business news can open the newsletter."""
    text = _headline_text(item)
    if _has_any(text, _PERIPHERAL_INDUSTRY_SIGNALS) or _REGIONAL_CEO_SCOPE.search(text):
        return False
    if _has_any(text, _NON_LEAD_ANALYSIS_SIGNALS):
        return False
    return _is_ceo_appointment(text) or _has_any(text, _MATERIAL_INDUSTRY_SIGNALS)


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
    text = _headline_text(item)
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
                (64, ("acquires", "acquisition", "majority stake", "takeover bid", "buys")),
                (50, ("luxury division", "new division", "chief marketing", "chief communications", "to lead avenue")),
                (46, ("creative director", "artistic director", "design director")),
                (40, ("bankruptcy", "restructuring", "layoffs", "receivership", "insolvency")),
                (36, ("earnings", "revenue", "quarterly results", "fiscal", "ipo", "valuation")),
                (30, ("steps down", "resigns", "departs", "leaves", "named president", "managing director")),
                (10, ("new store", "opens store", "flagship", "boutique", "pop-up")),
            ]
            for points, signals in impact_groups:
                if _has_any(text, signals):
                    score += points
                    break
        if _has_any(text, _PERIPHERAL_INDUSTRY_SIGNALS):
            score -= 30
        if _has_any(text, (
            "interview", "profile", "roundup", "collaboration", "capsule",
            "what makes a good", "why louis vuitton changed", "takes us to",
            "signals", "booms", "inside ", "recent surge",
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
    """Select only material leads; never pad the opening block to reach five items."""
    categories = ("industryNews", "ambassadors", "partnerships")
    labels = {"industryNews": "Industry", "ambassadors": "Ambassador", "partnerships": "Partnership"}
    minimum_scores = {"industryNews": 30, "ambassadors": 25, "partnerships": 20}
    candidates = []
    existing = set()

    for category in categories:
        for item in data.get(category, []):
            if _is_roundup_item(item):
                continue
            identity = item.get("link") or item.get("headline") or item.get("title")
            if not identity or identity in existing:
                continue
            score = editorial_score(item, category)
            if score < minimum_scores[category]:
                continue
            if category == "industryNews" and not _is_material_industry_lead(item):
                continue
            if category == "partnerships" and not _is_major_partnership_lead(item):
                continue
            candidates.append((score, category, item))
            existing.add(identity)

    candidates.sort(key=lambda candidate: candidate[0], reverse=True)
    leads = []
    for _, category, item in candidates[:max_items]:
        lead = dict(item)
        lead["category_label"] = labels[category]
        leads.append(lead)
    return leads


def _lead_person_and_organization(headline):
    """Recognize the same appointment when a partner feed uses different wording."""
    match = re.search(
        r"\b(?:names?|appoints?|taps?|welcomes)\s+"
        r"([A-Z][\w'’.-]+(?:\s+[A-Z][\w'’.-]+){1,3})"
        r"(?=\s+(?:as|for|to|global|new|chief)\b)",
        headline or "",
    )
    if not match:
        return None
    organization = (headline or "")[:match.start()].strip(" :–—-")
    return match.group(1).lower(), organization.lower()


def remove_top_story_repeats(data):
    """Show each lead once; the detailed sections contain only additional stories."""
    leads = data.get("topStories", [])
    lead_links = {item.get("link") for item in leads if item.get("link")}
    lead_headlines = {
        re.sub(r"\s+", " ", (item.get("headline") or "").strip().lower())
        for item in leads if item.get("headline")
    }
    lead_people = [
        value for value in (_lead_person_and_organization(item.get("headline", "")) for item in leads)
        if value
    ]
    for category in ("industryNews", "ambassadors", "partnerships"):
        kept = []
        for item in data.get(category, []):
            raw_headline = item.get("headline") or ""
            headline = re.sub(r"\s+", " ", raw_headline.strip().lower())
            if _is_roundup_item(item):
                continue
            if (item.get("link") and item.get("link") in lead_links) or headline in lead_headlines:
                continue
            if any(
                person in headline and organization and organization in headline
                for person, organization in lead_people
            ):
                continue
            kept.append(item)
        data[category] = kept
    return data


def _response_error(resp):
    try:
        error = resp.json().get("error", {})
        return error if isinstance(error, dict) else {}
    except (ValueError, AttributeError):
        return {}


def _is_daily_quota(error):
    text = json.dumps(error, ensure_ascii=False).lower()
    return any(signal in text for signal in _DAILY_QUOTA_SIGNALS)


def _server_retry_delay(resp, error):
    """Honor Retry-After and google.rpc.RetryInfo when Google supplies either."""
    delays = []
    retry_after = resp.headers.get("Retry-After", "").strip()
    try:
        if retry_after:
            delays.append(max(0.0, float(retry_after)))
    except ValueError:
        pass
    for detail in error.get("details", []):
        if not isinstance(detail, dict):
            continue
        delay = detail.get("retryDelay")
        if isinstance(delay, str):
            match = re.fullmatch(r"(\d+(?:\.\d+)?)s", delay.strip())
            if match:
                delays.append(float(match.group(1)))
    return max(delays) if delays else None


def _retry_delay(attempt, server_delay=None):
    if server_delay is not None:
        return server_delay
    ceiling = min(_BASE_BACKOFF_S * (2 ** (attempt - 1)), _MAX_BACKOFF_S)
    return random.uniform(ceiling * 0.5, ceiling)


def _deterministic_with_log(items, category, max_items, reason):
    print(f"      ↳ Fallback déterministe — {category}: {reason}")
    return _deterministic_fallback(items, category, max_items)


class GeminiRanker:
    def __init__(self, api_key=""):
        self.api_key = api_key or GEMINI_API_KEY
        self.model = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
        self.fallback_model = os.getenv("GEMINI_FALLBACK_MODEL", "").strip()
        self.base = "https://generativelanguage.googleapis.com/v1beta/models"
        self._deadline = None
        self._circuit_reason = ""
        self._consecutive_transient_failures = 0

    def _start_budget(self):
        if self._deadline is None:
            self._deadline = time.monotonic() + _GEMINI_BUDGET_S

    def _remaining_budget(self):
        if self._deadline is None:
            return _GEMINI_BUDGET_S
        return max(0.0, self._deadline - time.monotonic())

    def _trip_circuit(self, reason):
        if not self._circuit_reason:
            self._circuit_reason = reason
            print(f"      ⏹ Gemini désactivé pour le reste du run: {reason}")

    def _can_request(self):
        if not self.api_key or self._circuit_reason:
            return False
        if self._deadline is not None and self._remaining_budget() <= 0:
            self._trip_circuit(f"budget global de {_GEMINI_BUDGET_S}s épuisé")
            return False
        return True

    def is_available(self):
        return self._can_request()

    def _record_success(self):
        self._consecutive_transient_failures = 0

    def _record_transient_failure(self):
        self._consecutive_transient_failures += 1
        if self._consecutive_transient_failures >= _CIRCUIT_FAILURE_THRESHOLD:
            self._trip_circuit(
                f"{_CIRCUIT_FAILURE_THRESHOLD} rubriques consécutives en échec 503/timeout"
            )

    def _sleep(self, delay):
        remaining = self._remaining_budget()
        if delay >= remaining:
            self._trip_circuit(f"budget global de {_GEMINI_BUDGET_S}s épuisé pendant une attente")
            return False
        time.sleep(delay)
        if self._remaining_budget() <= 0:
            self._trip_circuit(f"budget global de {_GEMINI_BUDGET_S}s épuisé")
            return False
        return True

    def rank(self, items, category, max_items=10):
        if not items:
            return []
        if len(items) <= max_items:
            print(
                f"      ↳ Gemini ignoré — {category}: {len(items)} candidats "
                f"pour {max_items} places; tri déterministe"
            )
            return finalize_category(items, category, max_items)
        if not self.is_available():
            reason = self._circuit_reason or "clé API absente"
            return finalize_category(
                _deterministic_with_log(items, category, max_items, reason),
                category, max_items,
            )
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
    ranker._start_budget()
    if not ranker._can_request():
        return _deterministic_with_log(
            original_items, category, max_items,
            ranker._circuit_reason or "clé API absente",
        )
    prompt = f"""You are curating VIP & Industry News for luxury marketing and communications leaders.
Current date: {datetime.now().strftime('%Y-%m-%d')}. Category: {category}.
Candidates are [index] headline | source | publication date | summary.
{chr(10).join(item_lines)}
{priority}
Select the TOP {max_items} most newsworthy items. Prefer current-week announcements and reject old or misclassified items.
Return ONLY a comma-separated list of unique indices. Return fewer only when fewer items genuinely qualify."""
    models = [ranker.model]
    if ranker.fallback_model and ranker.fallback_model != ranker.model:
        models.append(ranker.fallback_model)
    resp = None
    active_model = ranker.model
    failure_reason = "aucune réponse exploitable"
    saw_transient = False
    stop_all = False

    for model in models:
        active_model = model
        repeated_503 = 0
        try_next_model = False
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            if not ranker._can_request():
                failure_reason = ranker._circuit_reason
                stop_all = True
                break
            try:
                timeout = max(1.0, min(60.0, ranker._remaining_budget()))
                candidate = requests.post(
                    f"{ranker.base}/{model}:generateContent?key={ranker.api_key}",
                    json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=timeout)
            except requests.RequestException as e:
                saw_transient = True
                failure_reason = f"{type(e).__name__}: {e}"
                if attempt < _MAX_ATTEMPTS:
                    delay = _retry_delay(attempt)
                    print(
                        f"      ⚠️ Gemini {type(e).__name__} — {category}, {model} "
                        f"({attempt}/{_MAX_ATTEMPTS}); nouvel essai dans {delay:.1f}s"
                    )
                    if ranker._sleep(delay):
                        continue
                    stop_all = True
                break
            if candidate.status_code == 200:
                resp = candidate
                ranker._record_success()
                break

            error = _response_error(candidate)
            message = (error.get("message") or candidate.text[:200]).strip()
            status = candidate.status_code
            failure_reason = f"HTTP {status}: {message}"
            if status == 429 and _is_daily_quota(error):
                ranker._trip_circuit(f"quota quotidien épuisé — {category}")
                print(f"      ⚠️ Gemini quota quotidien — {category}: {message}")
                failure_reason = "quota quotidien épuisé"
                stop_all = True
                break
            if status in _RETRIABLE_STATUS:
                saw_transient = saw_transient or status in _TRANSIENT_STATUS
                if status == 503:
                    repeated_503 += 1
                if model == ranker.model and ranker.fallback_model and repeated_503 >= 2:
                    print(
                        f"      ↳ Fallback modèle Gemini — {category}: "
                        f"{ranker.fallback_model} après deux 503"
                    )
                    try_next_model = True
                    break
                if attempt < _MAX_ATTEMPTS:
                    server_delay = _server_retry_delay(candidate, error)
                    delay = _retry_delay(attempt, server_delay)
                    delay_source = "délai Google" if server_delay is not None else "backoff avec jitter"
                    print(
                        f"      ⚠️ Gemini HTTP {status} — {category}, {model} "
                        f"({attempt}/{_MAX_ATTEMPTS}); {delay_source}: {delay:.1f}s"
                    )
                    if ranker._sleep(delay):
                        continue
                    stop_all = True
                break
            print(f"      ⚠️ Gemini HTTP {status} non retentable — {category}: {message}")
            stop_all = True
            break
        if resp is not None or stop_all or not try_next_model:
            break

    if resp is None:
        if saw_transient and not ranker._circuit_reason:
            ranker._record_transient_failure()
        elif not ranker._circuit_reason:
            ranker._consecutive_transient_failures = 0
        reason = ranker._circuit_reason or failure_reason
        return _deterministic_with_log(original_items, category, max_items, reason)
    try:
        text = resp.json().get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
    except (ValueError, IndexError, KeyError, AttributeError) as e:
        return _deterministic_with_log(
            original_items, category, max_items, f"réponse illisible: {e}"
        )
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
    outcome = "Gemini OK" if active_model == ranker.model else "Fallback modèle Gemini OK"
    print(
        f"      ✓ {outcome} — {category} ({active_model}): "
        f"{len(indices)} sélectionnés; {len(selected)} retenus"
    )
    return selected

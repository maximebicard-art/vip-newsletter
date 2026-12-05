#!/usr/bin/env python3
"""Persistent item cache, editorial freshness and sent-story history."""
import os
import json
import re
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

CACHE_PATH = os.getenv("ITEM_CACHE_PATH", "item_cache.json")
CACHE_RETENTION_DAYS = int(os.getenv("CACHE_RETENTION_DAYS", "10"))
EDITORIAL_FRESHNESS_DAYS = int(os.getenv("EDITORIAL_FRESHNESS_DAYS", "7"))
SENT_HISTORY_DAYS = int(os.getenv("SENT_HISTORY_DAYS", "120"))
_META_KEY = "__newsletter_meta__"
_TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "gclid", "fbclid"}


def _load_item_cache(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def _save_item_cache(path, cache):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False)
    except OSError as e:
        print(f"   ⚠️ Could not write item cache ({path}): {e}")


def _parse_datetime(value):
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except (ValueError, TypeError):
        return None


def story_key(item):
    """Stable identity shared by cache, categories and sent history."""
    link = (item.get("link") or "").strip()
    if link:
        try:
            parts = urlsplit(link)
            query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                               if k.lower() not in _TRACKING_PARAMS])
            path = re.sub(r"/+", "/", parts.path).rstrip("/")
            return "link:" + urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))
        except ValueError:
            pass
    title = item.get("headline") or item.get("title") or item.get("name") or ""
    title = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
    return "title:" + title if title else ""


def get_sent_story_keys(cache_path=None):
    cache = _load_item_cache(cache_path or CACHE_PATH)
    meta = cache.get(_META_KEY, {})
    return set((meta.get("sent_stories") or {}).keys())


def is_item_fresh(item, now=None, max_age_days=None):
    """Rolling seven-day window; undated legacy items remain eligible once."""
    now = now or datetime.now()
    basis = _parse_datetime(item.get("published")) or _parse_datetime(item.get("first_seen"))
    if not basis:
        return True
    if basis > now + timedelta(days=2):
        return False
    return now - basis <= timedelta(days=max_age_days or EDITORIAL_FRESHNESS_DAYS)


def _prune_sent_history(meta, now):
    sent = meta.get("sent_stories") or {}
    kept = {}
    for key, value in sent.items():
        sent_at = _parse_datetime(value)
        if sent_at and now - sent_at <= timedelta(days=SENT_HISTORY_DAYS):
            kept[key] = value
    meta["sent_stories"] = kept
    return meta


def mark_items_sent(items, cache_path=None):
    """Persist sent stories only after a confirmed email delivery."""
    path = cache_path or CACHE_PATH
    cache = _load_item_cache(path)
    now = datetime.now()
    meta = _prune_sent_history(cache.pop(_META_KEY, {}), now)
    sent = meta.setdefault("sent_stories", {})
    marked = 0
    for item in items:
        key = story_key(item)
        if key:
            sent[key] = now.isoformat()
            marked += 1
    cache[_META_KEY] = meta
    _save_item_cache(path, cache)
    print(f"   🕘 Sent history: {marked} stories recorded ({SENT_HISTORY_DAYS}d retention)")


def merge_and_persist_cache(raw_items, cache_path=None):
    """Merge fresh items, prune old candidates and preserve sent history."""
    if cache_path is None:
        cache_path = CACHE_PATH
    from .config import is_job_listing, _clean_gn_summary, escape_rss

    now = datetime.now()
    retention = timedelta(days=CACHE_RETENTION_DAYS)
    cache = _load_item_cache(cache_path)
    meta = _prune_sent_history(cache.pop(_META_KEY, {}), now)

    migrated = 0
    for old_key in [k for k in cache if "||" not in k]:
        rec = cache.pop(old_key)
        new_key = f"{old_key}||{rec.get('category_hint', '')}"
        cache.setdefault(new_key, rec)
        migrated += 1
    if migrated:
        print(f"   ↻ Migrated {migrated} cache entries to per-category keys")

    added = 0
    for it in raw_items:
        base = (it.get("link") or "").strip() or (it.get("title") or "").strip()
        if not base:
            continue
        key = f"{base}||{it.get('category_hint', '')}"
        if key in cache:
            continue
        pub = _parse_datetime(it.get("published"))
        cache[key] = {
            "title": it.get("title", ""),
            "summary": it.get("summary", ""),
            "link": it.get("link", ""),
            "source": it.get("source", ""),
            "category_hint": it.get("category_hint", ""),
            "published_iso": pub.isoformat() if pub else None,
            "first_seen_iso": now.isoformat(),
        }
        added += 1

    kept, pruned = {}, 0
    for key, rec in cache.items():
        basis = _parse_datetime(rec.get("published_iso")) or _parse_datetime(rec.get("first_seen_iso")) or now
        if now - basis <= retention:
            kept[key] = rec
        else:
            pruned += 1

    purged_jobs = 0
    for key in [k for k, r in kept.items()
                if is_job_listing(r.get("title", ""), r.get("summary", ""))]:
        kept.pop(key)
        purged_jobs += 1

    recleaned = 0
    refixed = 0
    for rec in kept.values():
        new_summary = _clean_gn_summary(rec.get("summary", ""), rec.get("title", ""))
        if new_summary != rec.get("summary", ""):
            rec["summary"] = new_summary
            recleaned += 1
        for field in ("title", "summary"):
            old = rec.get(field, "")
            new = escape_rss(old)
            if new != old:
                rec[field] = new
                refixed += 1
    if refixed:
        print(f"   🔧 Repaired HTML entities in {refixed} cached field(s)")

    kept[_META_KEY] = meta
    _save_item_cache(cache_path, kept)
    kept.pop(_META_KEY, None)

    rebuilt = []
    for rec in kept.values():
        rebuilt.append({
            "title": rec.get("title", ""),
            "summary": rec.get("summary", ""),
            "link": rec.get("link", ""),
            "published": _parse_datetime(rec.get("published_iso")),
            "first_seen": _parse_datetime(rec.get("first_seen_iso")),
            "source": rec.get("source", ""),
            "category_hint": rec.get("category_hint", ""),
        })

    extra = ""
    if purged_jobs:
        extra += f", 🚫 {purged_jobs} cached job ads purged"
    if recleaned:
        extra += f", ✂️ {recleaned} summaries re-cleaned"
    print(f"\n🗃️  Item cache: +{added} new this run, {pruned} pruned, "
          f"{len(kept)} retained (retention {CACHE_RETENTION_DAYS}d){extra} → "
          f"{len(rebuilt)} items to categorize")
    return rebuilt

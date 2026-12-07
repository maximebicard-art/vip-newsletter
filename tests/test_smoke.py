#!/usr/bin/env python3
"""VIP Newsletter — Smoke and editorial regression tests."""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vip_newsletter.config import (
    is_job_listing, classify_news_hardness, escape_rss, _clean_headline,
    MUSIC_EXCLUDE_SIGNALS,
)
from vip_newsletter.dedup import is_near_duplicate
from vip_newsletter.cache import _load_item_cache


class TestConfig(unittest.TestCase):
    def test_job_filter_catches_listings(self):
        self.assertTrue(is_job_listing("Marketing Manager jobs in New York"))
        self.assertFalse(is_job_listing("LVMH names new CEO"))

    def test_hard_news_classification(self):
        self.assertEqual(classify_news_hardness("lvmh acquires brand"), "hard")
        self.assertEqual(classify_news_hardness("trend report spring colors"), "soft")


class TestEscapeRss(unittest.TestCase):
    def test_plain_text_escaped_once(self):
        self.assertEqual(escape_rss("Anne & Valentin"), "Anne &amp; Valentin")

    def test_pre_escaped_feed_title_repaired(self):
        self.assertEqual(escape_rss("KATSEYE&#x27;s campaign"), "KATSEYE&#x27;s campaign")

    def test_double_escaped_legacy_entry_repaired(self):
        self.assertEqual(escape_rss("Anne &amp;amp; Valentin"), "Anne &amp; Valentin")

    def test_idempotent(self):
        once = escape_rss("A & B &#x27;quoted&#x27;")
        self.assertEqual(escape_rss(once), once)


class TestCleanHeadline(unittest.TestCase):
    def test_strips_leading_exclusive(self):
        self.assertEqual(_clean_headline("EXCLUSIVE: Zendaya for Lancome"), "Zendaya for Lancome")

    def test_strips_trailing_exclusive_marker(self):
        self.assertEqual(_clean_headline("Dior Names New Ambassador (Exclusive)"), "Dior Names New Ambassador")

    def test_repairs_comma_spacing(self):
        self.assertEqual(_clean_headline("Dior,Tomorrow Collection Revealed"), "Dior, Tomorrow Collection Revealed")

    def test_normal_headline_untouched(self):
        self.assertEqual(_clean_headline("Saint Laurent Unveils Fall Collection, First Look"), "Saint Laurent Unveils Fall Collection, First Look")


class TestAmbassadorJobFilter(unittest.TestCase):
    def test_looking_for_new_brand_ambassador(self):
        self.assertTrue(is_job_listing("Anne & Valentin is looking for a new brand ambassador"))

    def test_seeking_global_ambassador(self):
        self.assertTrue(is_job_listing("The brand is seeking a new global ambassador"))


class TestMusicExcludeSignals(unittest.TestCase):
    def test_signals_present(self):
        self.assertIn("you should listen", MUSIC_EXCLUDE_SIGNALS)
        self.assertIn("best albums", MUSIC_EXCLUDE_SIGNALS)


class TestIndustryNewsRouting(unittest.TestCase):
    def test_curated_source_populates_industry_news(self):
        from vip_newsletter.classifiers import categorize_content
        raw = [
            {"title": "LVMH Appoints New CEO of Fashion Group", "summary": "LVMH has named a new chief executive.", "link": "http://x/1", "source": "WWD"},
            {"title": "Kering Reports Q3 Revenue Decline", "summary": "Kering posted quarterly results.", "link": "http://x/2", "source": "BoF"},
        ]
        categorized = categorize_content(raw)
        headlines = [i["headline"] for i in categorized["industryNews"]]
        self.assertEqual(len(headlines), 2)
        self.assertTrue(any("LVMH" in h for h in headlines))

    def test_job_listing_still_excluded_from_industry_news(self):
        from vip_newsletter.classifiers import categorize_content
        raw = [{"title": "Retail Jobs in Paris | 75001", "summary": "apply now", "link": "x", "source": "WWD"}]
        self.assertEqual(categorize_content(raw)["industryNews"], [])


class TestAmbassadorBrandValidation(unittest.TestCase):
    def test_trivial_brands_rejected(self):
        from vip_newsletter.classifiers import valid_ambassador_brand
        for bad in ["", "A", "The", "a new", "His"]:
            self.assertFalse(valid_ambassador_brand(bad), bad)

    def test_real_brand_accepted(self):
        from vip_newsletter.classifiers import valid_ambassador_brand
        self.assertTrue(valid_ambassador_brand("Lancome"))


class TestDedup(unittest.TestCase):
    def test_near_duplicate_detection(self):
        self.assertTrue(is_near_duplicate("Chanel names new ambassador for fragrance line", "Chanel appoints ambassador for new fragrance"))

    def test_non_duplicate(self):
        self.assertFalse(is_near_duplicate("Nike launches new running shoe", "Prada opens flagship store in Tokyo"))


class TestCache(unittest.TestCase):
    def test_load_missing_cache(self):
        self.assertEqual(_load_item_cache("/nonexistent/path.json"), {})


class TestTemplateRendering(unittest.TestCase):
    def _render(self, data):
        from jinja2 import Template
        tpl_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "newsletter_template.html")
        with open(tpl_path, encoding="utf-8") as f:
            return Template(f.read()).render(**data)

    def test_uppercase_signature_keys(self):
        html = self._render({"SENDER_NAME": "Max", "SENDER_TITLE": "VIP Director", "COMPANY_NAME": "Acme", "COMPANY_ADDRESS": "", "SENDER_EMAIL": "m@acme.com", "SENDER_PHONE": "", "COMPANY_URL": "", "CALENDAR_LINK": "", "MONTH": "October", "YEAR": "2026", "PREHEADER": ""})
        self.assertIn("Max", html)
        self.assertIn("October 2026", html)

    def test_castings_render_headline(self):
        html = self._render({"castings": [{"headline": "Ayo Edebiri Joins Cast", "summary": "", "link": "", "source": "Deadline"}]})
        self.assertIn("Ayo Edebiri Joins Cast", html)

    def test_music_and_premieres_inside_wrapper(self):
        html = self._render({"newMusic": [{"title": "New Album Announced", "source": "Pitchfork", "link": ""}], "tvPremieres": [{"title": "Nocturne", "date": "Fri, Oct 30", "platform": "Apple TV", "season": 1, "is_new_series": True}], "inTheaters": [{"title": "Nocturne Film", "release_date": "2026-12-18", "status": "Now Playing", "cast": []}]})
        self.assertIn("New Album Announced", html)
        self.assertIn("Nocturne", html)
        self.assertIn("This product uses the", html)
        self.assertIn("API but is not endorsed or certified by TMDB.", html)
        wrapper_end = html.index("end .email-wrapper")
        self.assertLess(html.index("New Music"), wrapper_end)
        self.assertLess(html.index("TV Premieres"), wrapper_end)

    def test_brevo_safe_font_and_compact_top_stories(self):
        html = self._render({"topStories": [{
            "headline": "Louis Vuitton Names Damien Bertrand CEO",
            "category_label": "Industry",
            "source": "BoF",
            "summary": "A long summary that must not be truncated inside the lead block.",
        }]})
        wrapper_tag = html.split('<table class="email-wrapper"', 1)[1].split('>', 1)[0]
        self.assertIn("font-family:Arial,Helvetica,sans-serif", wrapper_tag)
        self.assertNotIn('bgcolor="#ffffff"', wrapper_tag)
        self.assertNotIn("background-color:#ffffff", wrapper_tag)
        self.assertIn("Industry · BoF", html)
        self.assertIn('width="36"', html)
        self.assertNotIn("1 · Industry · BoF", html)
        self.assertNotIn("A long summary that must not be truncated", html)
        self.assertIn('role="presentation"', html)

    def test_industry_news_drops_noisy_feed_summaries(self):
        html = self._render({"industryNews": [{
            "headline": "Louis Vuitton Names Damien Bertrand CEO",
            "summary": "Summary LVMH has officially appointed Damien Bertrand.",
            "source": "Hypebeast",
        }]})
        self.assertIn("Louis Vuitton Names Damien Bertrand CEO", html)
        self.assertNotIn("Summary LVMH", html)
        self.assertNotIn("Read more", html)
        self.assertNotIn("source-tag", html)

    def test_all_sections_allow_the_email_client_dark_theme(self):
        html = self._render({
            "topStories": [{"headline": "LVMH Names CEO", "category_label": "Industry", "source": "WWD"}],
            "industryNews": [{"headline": "Kering Reports Earnings", "source": "BoF"}],
            "ambassadors": [{"headline": "Dior Names Global Ambassador", "source": "WWD"}],
            "partnerships": [{"headline": "Saint Laurent Global Collaboration", "source": "WWD"}],
            "castings": [{"headline": "Ayo Edebiri Joins Cast", "summary": "Noisy RSS summary", "source": "Deadline"}],
            "tvPremieres": [{"title": "Nocturne", "date": "Fri, Dec 18", "platform": "Apple TV", "season": 1, "is_new_series": True}],
            "events": [{"name": "Oscars", "date": "Mar 14, 2027"}],
        })
        self.assertIn('name="color-scheme" content="light dark"', html)
        self.assertIn('name="supported-color-schemes" content="light dark"', html)
        self.assertNotIn('content="light">', html)
        for color in ("#ffffff", "#fafafa", "#f5f5f5"):
            self.assertNotIn(f'bgcolor="{color}"', html)
            self.assertNotIn(f"background-color:{color}", html)
        self.assertNotIn("display:flex", html.replace(" ", ""))
        self.assertNotIn("display:grid", html.replace(" ", ""))
        self.assertNotIn("Noisy RSS summary", html)

    def test_no_empty_strong_tags(self):
        html = self._render({"castings": [{"headline": "Some Casting", "summary": "", "link": "", "source": ""}]})
        self.assertNotIn('<strong style="font-weight: bold; color: #000000;"></strong>', html)


class TestTMDBReleaseWindow(unittest.TestCase):
    now = datetime(2026, 12, 7, 12, 0, 0)

    def film(self, title, release_date, status="Now Playing", tmdb_id=1, popularity=100):
        return {
            "title": title, "release_date": release_date, "status": status,
            "tmdb_id": tmdb_id, "popularity": popularity, "vote_count": 10, "cast": [],
        }

    def test_sixth_real_email_drops_old_now_playing_films(self):
        with mock.patch.dict(sys.modules, {"feedparser": mock.Mock()}):
            from vip_newsletter.fetchers import filter_tmdb_by_release_window
        films = [
            self.film("Spider-Man: Brand New Day", "2026-07-31", tmdb_id=1),
            self.film("The Hunger Games: Sunrise on the Reaping", "2026-11-20", tmdb_id=2),
            self.film("Scene", "2026-11-05", tmdb_id=3),
            self.film("The Gallerist", "2026-12-04", tmdb_id=4),
            self.film("Dune: Part Two", "2024-03-01", tmdb_id=5),
        ]
        kept = filter_tmdb_by_release_window(films, now=self.now)
        self.assertEqual([film["title"] for film in kept], [
            "The Hunger Games: Sunrise on the Reaping", "Scene", "The Gallerist",
        ])

    def test_release_window_boundaries_and_invalid_dates(self):
        with mock.patch.dict(sys.modules, {"feedparser": mock.Mock()}):
            from vip_newsletter.fetchers import filter_tmdb_by_release_window
        films = [
            self.film("45 days", "2026-10-23", tmdb_id=1),
            self.film("46 days", "2026-10-22", tmdb_id=2),
            self.film("120 days ahead", "2027-04-06", "Upcoming", tmdb_id=3),
            self.film("121 days ahead", "2027-04-07", "Upcoming", tmdb_id=4),
            self.film("Future now playing", "2026-12-08", tmdb_id=5),
            self.film("Missing date", "", tmdb_id=6),
            self.film("Invalid date", "not-a-date", tmdb_id=7),
        ]
        kept = filter_tmdb_by_release_window(films, now=self.now)
        self.assertEqual([film["title"] for film in kept], ["45 days", "120 days ahead"])

    def test_fetcher_filters_stale_films_before_cast_requests(self):
        with mock.patch.dict(sys.modules, {"feedparser": mock.Mock()}):
            from vip_newsletter.fetchers import get_tmdb_films
        today = datetime.now().date()
        recent = (today - timedelta(days=2)).strftime("%Y-%m-%d")
        stale = (today - timedelta(days=400)).strftime("%Y-%m-%d")
        upcoming = (today + timedelta(days=30)).strftime("%Y-%m-%d")

        def response(results):
            resp = mock.Mock()
            resp.status_code = 200
            resp.json.return_value = {"results": results}
            return resp

        def fake_get(url, **kwargs):
            if url.endswith("/movie/now_playing"):
                return response([
                    {"id": 1, "title": "Old catalogue title", "release_date": stale, "popularity": 500},
                    {"id": 2, "title": "Current theatrical title", "release_date": recent, "popularity": 100},
                ])
            if url.endswith("/movie/upcoming"):
                return response([
                    {"id": 3, "title": "Upcoming title", "release_date": upcoming, "popularity": 90},
                ])
            if "/credits" in url:
                resp = mock.Mock()
                resp.status_code = 200
                resp.json.return_value = {"cast": [{"name": "Actor"}]}
                return resp
            raise AssertionError(url)

        with mock.patch("vip_newsletter.fetchers.TMDB_API_KEY", "test-key"), \
                mock.patch("vip_newsletter.fetchers.requests.get", side_effect=fake_get) as get:
            films = get_tmdb_films()
        self.assertEqual({film["title"] for film in films}, {"Current theatrical title", "Upcoming title"})
        requested_urls = [call.args[0] for call in get.call_args_list]
        self.assertFalse(any("/1/credits" in url for url in requested_urls))
        self.assertTrue(any("/2/credits" in url for url in requested_urls))
        self.assertTrue(any("/3/credits" in url for url in requested_urls))


class TestGeminiResilience(unittest.TestCase):
    items = [
        {"headline": "Louis Vuitton Names Damien Bertrand CEO", "source": "BoF"},
        {"headline": "Kering Reports Quarterly Results", "source": "WWD"},
    ]

    def response(self, status, indices="", error=None, headers=None):
        resp = mock.Mock()
        resp.status_code = status
        resp.headers = headers or {}
        resp.text = (error or {}).get("message", "") if error else ""
        if status == 200:
            resp.json.return_value = {
                "candidates": [{"content": {"parts": [{"text": indices}]}}]
            }
        else:
            resp.json.return_value = {"error": error or {"message": "request failed"}}
        return resp

    def test_small_candidate_pool_skips_gemini(self):
        from vip_newsletter.ranking import GeminiRanker
        ranker = GeminiRanker("test-key")
        with mock.patch("vip_newsletter.ranking.requests.post") as post:
            result = ranker.rank(self.items[:1], "industryNews", 1)
        self.assertEqual(len(result), 1)
        post.assert_not_called()

    def test_minute_quota_uses_retry_info_then_succeeds(self):
        from vip_newsletter.ranking import GeminiRanker
        ranker = GeminiRanker("test-key")
        quota = {
            "message": "Rate limit exceeded",
            "details": [{
                "@type": "type.googleapis.com/google.rpc.RetryInfo",
                "retryDelay": "7s",
            }],
        }
        responses = [
            self.response(429, error=quota, headers={"Retry-After": "3"}),
            self.response(200, indices="1"),
        ]
        with mock.patch("vip_newsletter.ranking.requests.post", side_effect=responses) as post, \
                mock.patch("vip_newsletter.ranking.time.sleep") as sleep:
            result = ranker.rank(self.items, "industryNews", 1)
        self.assertEqual(len(result), 1)
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(7.0)
        self.assertEqual(ranker._circuit_reason, "")

    def test_daily_quota_stops_all_later_categories(self):
        from vip_newsletter.ranking import GeminiRanker
        ranker = GeminiRanker("test-key")
        ranker.fallback_model = "fallback-flash"
        quota = {
            "message": "Quota exceeded",
            "details": [{
                "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                "violations": [{
                    "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                }],
            }],
        }
        with mock.patch(
            "vip_newsletter.ranking.requests.post",
            return_value=self.response(429, error=quota),
        ) as post, mock.patch("vip_newsletter.ranking.time.sleep") as sleep:
            first = ranker.rank(self.items, "industryNews", 1)
            second = ranker.rank(self.items, "partnerships", 1)
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        post.assert_called_once()
        sleep.assert_not_called()
        self.assertIn("quota quotidien", ranker._circuit_reason)

    def test_two_exhausted_transient_categories_open_circuit(self):
        import requests
        from vip_newsletter.ranking import GeminiRanker
        ranker = GeminiRanker("test-key")
        with mock.patch(
            "vip_newsletter.ranking.requests.post",
            side_effect=requests.Timeout("timeout"),
        ) as post, mock.patch("vip_newsletter.ranking.time.sleep"), \
                mock.patch("vip_newsletter.ranking.random.uniform", side_effect=lambda low, high: low):
            ranker.rank(self.items, "industryNews", 1)
            self.assertEqual(ranker._circuit_reason, "")
            ranker.rank(self.items, "tvProjects", 1)
            self.assertIn("2 rubriques consécutives", ranker._circuit_reason)
            calls_before_skip = post.call_count
            ranker.rank(self.items, "castings", 1)
        self.assertEqual(calls_before_skip, 8)
        self.assertEqual(post.call_count, calls_before_skip)

    def test_fallback_model_only_follows_repeated_503(self):
        from vip_newsletter.ranking import GeminiRanker
        ranker = GeminiRanker("test-key")
        ranker.fallback_model = "fallback-flash"
        responses = [
            self.response(503, error={"message": "high demand"}),
            self.response(503, error={"message": "high demand"}),
            self.response(200, indices="0"),
        ]
        with mock.patch("vip_newsletter.ranking.requests.post", side_effect=responses) as post, \
                mock.patch("vip_newsletter.ranking.time.sleep"), \
                mock.patch("vip_newsletter.ranking.random.uniform", return_value=2.0):
            result = ranker.rank(self.items, "industryNews", 1)
        self.assertEqual(len(result), 1)
        self.assertEqual(post.call_count, 3)
        self.assertIn("/fallback-flash:generateContent", post.call_args_list[2].args[0])
        self.assertEqual(ranker._circuit_reason, "")

    def test_transient_backoff_uses_jitter(self):
        from vip_newsletter.ranking import GeminiRanker
        ranker = GeminiRanker("test-key")
        responses = [
            self.response(503, error={"message": "high demand"}),
            self.response(200, indices="0"),
        ]
        with mock.patch("vip_newsletter.ranking.requests.post", side_effect=responses), \
                mock.patch("vip_newsletter.ranking.time.sleep") as sleep, \
                mock.patch("vip_newsletter.ranking.random.uniform", return_value=2.5):
            ranker.rank(self.items, "industryNews", 1)
        sleep.assert_called_once_with(2.5)

    def test_global_budget_prevents_new_requests(self):
        from vip_newsletter.ranking import GeminiRanker
        ranker = GeminiRanker("test-key")
        ranker._deadline = time.monotonic() - 1
        with mock.patch("vip_newsletter.ranking.requests.post") as post:
            result = ranker.rank(self.items, "industryNews", 1)
        self.assertEqual(len(result), 1)
        post.assert_not_called()
        self.assertIn("budget global", ranker._circuit_reason)


class TestEditorialRebuild(unittest.TestCase):
    now = datetime(2026, 12, 4, 12, 0, 0)

    def raw(self, title, summary="", source="WWD", link=None, age_days=1):
        return {"title": title, "summary": summary, "source": source, "link": link or "https://example.com/" + str(abs(hash(title))), "published": self.now - timedelta(days=age_days)}

    def categorize(self, items):
        from vip_newsletter.classifiers import categorize_content
        return categorize_content(items, now=self.now, sent_keys=set())

    def test_rolling_week_drops_stale_story(self):
        self.assertEqual(self.categorize([self.raw("Puig Acquires Parfums de Marly", age_days=9)])["industryNews"], [])

    def test_real_ambassador_kept_retrospectives_rejected(self):
        items = [
            self.raw("Dior Names Sabrina Carpenter Global Ambassador", "The singer joins Dior as its new global ambassador."),
            self.raw("BTS V's Best Celine Looks", "A retrospective of the global ambassador's best looks."),
            self.raw("How Jin Wears Fred Jewellery", "How the global ambassador wears Fred jewellery."),
            self.raw("Kirsten Dunst Talks About Khaite", "In this interview she discusses the campaign."),
        ]
        data = self.categorize(items)
        self.assertEqual([i["headline"] for i in data["ambassadors"]], ["Dior Names Sabrina Carpenter Global Ambassador"])

    def test_collaboration_routes_out_of_industry(self):
        data = self.categorize([self.raw("Levi's x Saint Laurent Launch Collaboration")])
        self.assertEqual(len(data["partnerships"]), 1)
        self.assertEqual(data["industryNews"], [])

    def test_cross_category_duplicate_appears_once(self):
        items = [
            self.raw("Guess x I.AM.GIA Taps Barbara Palvin for New Campaign", "Barbara Palvin fronts the collaboration campaign."),
            self.raw("Guess and I.AM.GIA Launch Collaboration With Barbara Palvin", "The collaboration features Barbara Palvin."),
        ]
        data = self.categorize(items)
        self.assertEqual(len(data["ambassadors"]) + len(data["partnerships"]) + len(data["industryNews"]), 1)

    def test_two_casting_names_grouped_on_one_project(self):
        items = [
            self.raw("Chiwetel Ejiofor Joins Trigger Point", "He joins the cast of the series.", "Deadline"),
            self.raw("Murray Bartlett Joins Trigger Point", "He joins the cast of the series.", "Deadline"),
        ]
        data = self.categorize(items)
        self.assertEqual(len(data["castings"]), 1)
        self.assertEqual(len(data["castings"][0].get("related_items", [])), 1)
        self.assertEqual(data["tvProjects"], [])

    def test_corporate_interview_and_controversy_rejected(self):
        items = [
            self.raw("Marvel Studios Promotes Two Executives", "The studio promotions were announced.", "Deadline"),
            self.raw("Ben Stiller Talks About His New Film", "An interview about his career.", "Deadline"),
            self.raw("Tomi Adeyemi Issues Apology", "The author apologizes for the controversy.", "Deadline"),
        ]
        data = self.categorize(items)
        self.assertEqual(data["castings"] + data["filmProjects"] + data["tvProjects"], [])

    def test_business_impact_outranks_installation(self):
        from vip_newsletter.ranking import finalize_category
        items = [
            {"headline": "Dior Takes Over Selfridges With Installation", "source": "WWD"},
            {"headline": "Louis Vuitton Names Damien Bertrand CEO", "source": "WWD", "prestige": 3},
            {"headline": "Puig Acquires Majority Stake in Parfums de Marly", "source": "WWD", "prestige": 3},
        ]
        ranked = finalize_category(items, "industryNews", 3)
        self.assertEqual(ranked[0]["headline"], "Puig Acquires Majority Stake in Parfums de Marly")
        self.assertEqual(ranked[1]["headline"], "Louis Vuitton Names Damien Bertrand CEO")
        self.assertEqual(ranked[2]["headline"], "Dior Takes Over Selfridges With Installation")

    def test_real_ceo_headline_replaces_minor_moncler_lead(self):
        from vip_newsletter.ranking import build_top_stories, editorial_score
        louis_vuitton = {"headline": "Louis Vuitton Names Damien Bertrand CEO", "source": "BoF"}
        sephora = {"headline": "Artemis Patrick Named President and Chief Executive Officer of Sephora Americas", "source": "WWD Beauty"}
        moncler = {
            "headline": "Moncler x God's True Cashmere : cet hiver, vous ne jurerez que par ces chemises",
            "summary": "La collaboration mode et bien-être star de l'hiver 2026.",
            "source": "Vogue France",
        }
        data = {
            "industryNews": [
                {"headline": "Medical Aesthetics Booms: Galderma’s ZO Skin Health Acquisition Signals Strategic Surge in Science-Backed Skin Care", "source": "WWD Beauty"},
                sephora,
                {"headline": "Guess appoints Stephan Born as new CEO for the EMEA region", "source": "FashionNetwork"},
                {"headline": "Skims names first-ever chief marketing officer", "source": "FashionNetwork"},
                louis_vuitton,
            ],
            "ambassadors": [{"headline": "Dior names Sabrina Carpenter as global ambassador", "source": "FashionNetwork", "confidence": "explicit"}],
            "partnerships": [moncler],
        }
        self.assertGreater(editorial_score(louis_vuitton, "industryNews"), editorial_score(sephora, "industryNews"))
        headlines = [item["headline"] for item in build_top_stories(data)]
        self.assertIn(louis_vuitton["headline"], headlines)
        self.assertNotIn(moncler["headline"], headlines)
        self.assertNotIn("Guess appoints Stephan Born as new CEO for the EMEA region", headlines)

    def test_major_partnership_can_still_be_a_lead(self):
        from vip_newsletter.ranking import build_top_stories
        partnership = {
            "headline": "Saint Laurent and Levi's Launch Global Collaboration",
            "summary": "A limited-edition global capsule collection.",
            "source": "WWD",
            "prestige": 3,
        }
        data = {
            "industryNews": [
                {"headline": "LVMH Names Alex Doe CEO of Fashion Group", "source": "BoF"},
                {"headline": "Kering Reports Quarterly Results", "source": "WWD"},
                {"headline": "Prada Names New Creative Director", "source": "WWD"},
            ],
            "partnerships": [partnership],
        }
        self.assertIn(partnership["headline"], [item["headline"] for item in build_top_stories(data)])

    def test_second_real_email_replays_with_material_business_leads(self):
        from vip_newsletter.ranking import build_top_stories, editorial_score
        louis_vuitton = {
            "headline": "Louis Vuitton appoints Damien Bertrand as new CEO",
            "source": "FashionNetwork", "prestige": 2,
        }
        jupiter = {"headline": "Premium Haircare Brand Jupiter Names CEO", "source": "BoF", "prestige": 2}
        guess_emea = {
            "headline": "Guess appoints Stephan Born as new CEO for the EMEA region",
            "source": "FashionNetwork", "prestige": 2,
        }
        tru = {"headline": "Tru Fragrance & Beauty names new CEO", "source": "FashionNetwork", "prestige": 2}
        skims = {"headline": "Skims names first-ever chief marketing officer", "source": "FashionNetwork", "prestige": 2}
        capsule = {
            "headline": "Guess Debuts a Holiday Capsule Collection with I.Am.Gia",
            "source": "WWD", "prestige": 2,
        }
        data = {
            "industryNews": [jupiter, guess_emea, tru, louis_vuitton, skims],
            "ambassadors": [{
                "headline": "Dior names Sabrina Carpenter as global ambassador",
                "source": "FashionNetwork", "prestige": 3, "confidence": "explicit",
            }],
            "partnerships": [capsule],
        }
        top = build_top_stories(data)
        headlines = [item["headline"] for item in top]
        self.assertEqual(headlines[0], louis_vuitton["headline"])
        self.assertEqual(len(headlines), 5)
        self.assertNotIn(guess_emea["headline"], headlines)
        self.assertNotIn(capsule["headline"], headlines)
        self.assertGreater(editorial_score(louis_vuitton, "industryNews"), editorial_score(jupiter, "industryNews"))
        self.assertGreater(editorial_score(skims, "industryNews"), editorial_score(jupiter, "industryNews"))

    def test_third_real_email_removes_skims_roundup_duplicate(self):
        from vip_newsletter.ranking import build_top_stories
        direct = self.raw("Skims names first-ever chief marketing officer", source="FashionNetwork")
        roundup = self.raw(
            "Skims CMO, McQueen creative director and more: this week’s fashion retail people moves",
            "Drapers Skims CMO, McQueen creative director and more: this week’s fashion retail people moves",
            source="Drapers",
        )
        categorized = self.categorize([direct, roundup])
        headlines = [item["headline"] for item in categorized["industryNews"]]
        self.assertIn(direct["title"], headlines)
        self.assertNotIn(roundup["title"], headlines)
        # Defense in depth: even a roundup arriving from a later selection stage cannot be a lead.
        direct_item = {"headline": direct["title"], "source": "FashionNetwork", "prestige": 2}
        roundup_item = {"headline": roundup["title"], "source": "Drapers", "prestige": 2}
        top = build_top_stories({"industryNews": [direct_item, roundup_item]})
        self.assertNotIn(roundup["title"], [item["headline"] for item in top])

    def test_fourth_real_email_excludes_soft_and_peripheral_top_stories(self):
        from vip_newsletter.ranking import build_top_stories, editorial_score
        items = [
            self.raw("Emily Dawn Long Partners With Mergers on First Los Angeles Store", source="WWD"),
            self.raw("Arkose confie son acquisition digitale à Orixa", source="Stratégies"),
            self.raw("Canada Goose to Open Snowflake Atelier, an Experiential Pop-Up at 318 Lafayette Street in New York", source="WWD"),
            self.raw("Fit Check: Zendaya Channels 'Dune: Part Three' in Two Custom Jean Paul Gaultier Looks", source="Hypebeast"),
            self.raw("Alex Eagle On The Art Of Being A Stylish Host", source="British Vogue"),
            self.raw("Tru Fragrance & Beauty names new CEO", "A routine collaboration is also mentioned in this RSS summary.", source="FashionNetwork"),
            self.raw("Caleres Q3 earnings rise as brand portfolio sales grow", source="FashionNetwork"),
            self.raw("Walmart Names Former BlackRock Director as CEO of Flipkart", source="BoF"),
            self.raw("Guess appoints Stephan Born as new CEO for the EMEA region", source="FashionNetwork"),
            self.raw("Another PB for SportsShoes.com as yearly sales, earnings race ahead", source="FashionNetwork"),
        ]
        data = self.categorize(items)
        industry_headlines = [item["headline"] for item in data["industryNews"]]
        self.assertNotIn(items[0]["title"], industry_headlines)
        self.assertNotIn(items[1]["title"], industry_headlines)
        self.assertNotIn(items[3]["title"], industry_headlines)
        self.assertNotIn(items[4]["title"], industry_headlines)
        data["ambassadors"] = [{
            "headline": "Dior names Sabrina Carpenter as global ambassador",
            "source": "FashionNetwork", "prestige": 3, "confidence": "explicit",
        }]
        top = build_top_stories(data)
        headlines = [item["headline"] for item in top]
        self.assertEqual(headlines, [
            "Tru Fragrance &amp; Beauty names new CEO",
            "Caleres Q3 earnings rise as brand portfolio sales grow",
            "Dior names Sabrina Carpenter as global ambassador",
        ])
        for weak in (items[0]["title"], items[1]["title"], items[2]["title"], items[3]["title"]):
            self.assertNotIn(weak, headlines)
        tru = next(item for item in data["industryNews"] if "Tru Fragrance" in item["headline"])
        self.assertGreater(editorial_score(tru, "industryNews"), 40)

    def test_fifth_real_email_excludes_analysis_and_repairs_routing(self):
        from vip_newsletter.ranking import build_top_stories
        items = [
            self.raw("Louis Vuitton Names Damien Bertrand CEO", source="BoF"),
            self.raw("Vinted targets €16bn valuation in new fundraising", source="Drapers"),
            self.raw("Medical Aesthetics Booms: Galderma’s ZO Skin Health Acquisition Signals Strategic Surge in Science-Backed Skin Care", source="WWD Beauty"),
            self.raw("“It Goes in Waves”: Sarah Mower and Nicole Phelps on the Recent Surge of Female Creative Director Appointments", source="Vogue"),
            self.raw("These Are Amber Valletta’s Favorite Karl Lagerfeld Designs From the ’80s and ’90s", source="WWD"),
            self.raw("GUESS Jeans and I.AM.GIA Team up for the Holidays With Barbara Palvin", "Barbara Palvin fronts the campaign for the collaboration.", source="Hypebae"),
            self.raw("Dr. Martens and LABRUM's Debut Collaboration Is All About Craftsmanship", "The campaign stars a collective of creative talents.", source="Hypebae"),
            self.raw("Matilda Goad’s Cult Matchbox Is Always The Perfect Gift", "A limited-edition collaboration for the holidays.", source="British Vogue"),
            self.raw("Shannon Thornton & Kofi Siriboe To Lead Netflix’s Tabitha Brown Biopic ‘Feeding The Soul’ From DeVon Franklin, Tyler Perry", source="Deadline Casting"),
            self.raw("Elisabeth Moss Set for Lead Role in Peacock Limited Series ‘The Break-In’", source="Variety TV"),
        ]
        data = self.categorize(items)
        top_headlines = [item["headline"] for item in build_top_stories(data)]
        self.assertNotIn(items[2]["title"], top_headlines)
        self.assertNotIn(items[3]["title"], top_headlines)
        self.assertIn(items[0]["title"], top_headlines)
        self.assertIn(items[1]["title"], top_headlines)
        ambassador_headlines = [item["headline"] for item in data["ambassadors"]]
        partnership_headlines = [item["headline"] for item in data["partnerships"]]
        self.assertNotIn(items[4]["title"], ambassador_headlines)
        self.assertIn(escape_rss(items[5]["title"]), partnership_headlines)
        self.assertIn(escape_rss(items[6]["title"]), partnership_headlines)
        self.assertNotIn(escape_rss(items[7]["title"]), partnership_headlines)
        casting_headlines = [item["headline"] for item in data["castings"]]
        self.assertIn(escape_rss(items[8]["title"]), casting_headlines)
        self.assertIn(escape_rss(items[9]["title"]), casting_headlines)
        self.assertNotIn(escape_rss(items[8]["title"]), [item["headline"] for item in data["filmProjects"]])
        self.assertNotIn(escape_rss(items[9]["title"]), [item["headline"] for item in data["tvProjects"]])

    def test_sixth_real_email_excludes_generic_non_luxury_ambassadors(self):
        items = [
            self.raw("Dior names Sabrina Carpenter as global ambassador", source="FashionNetwork"),
            self.raw("Dsquared2 Turns Family Drama Into a Fashion Affair", "The new Dsquared2 campaign stars a cast of talents.", source="Hypebae"),
            self.raw("Rashmika takes Aeroplane beyond rice, becomes brand ambassador", source="GN Ambassadors"),
            self.raw("American Tourister Appoints Ranveer Singh as Global Brand Ambassador", source="GN Ambassadors"),
        ]
        data = self.categorize(items)
        self.assertEqual([item["headline"] for item in data["ambassadors"]], [
            items[0]["title"], items[1]["title"],
        ])

    def test_google_news_ambassador_gate_keeps_recognized_brands(self):
        item = self.raw("Dior Names Sabrina Carpenter Global Ambassador", source="GN Ambassadors")
        data = self.categorize([item])
        self.assertEqual([entry["headline"] for entry in data["ambassadors"]], [item["title"]])

    def test_top_stories_are_not_repeated_in_detailed_sections(self):
        from vip_newsletter.ranking import remove_top_story_repeats
        lead = {"headline": "Louis Vuitton Names Damien Bertrand CEO", "link": "https://example.com/lv"}
        ambassador = {"headline": "Dior names Sabrina Carpenter as global ambassador", "link": "https://example.com/dior"}
        other = {"headline": "Caleres Q3 earnings rise as brand portfolio sales grow", "link": "https://example.com/caleres"}
        alternate_dior = {"headline": "Dior Partners With Sabrina Carpenter 12/03/2026", "link": "https://example.com/dior-alt"}
        data = {
            "topStories": [lead, ambassador],
            "industryNews": [lead, other],
            "ambassadors": [ambassador],
            "partnerships": [alternate_dior],
        }
        remove_top_story_repeats(data)
        self.assertEqual(data["industryNews"], [other])
        self.assertEqual(data["ambassadors"], [])
        self.assertEqual(data["partnerships"], [])
        self.assertEqual(len(data["topStories"]), 2)

    def test_music_release_outranks_tour(self):
        from vip_newsletter.ranking import editorial_score
        release = {"title": "Lana Del Rey Releases New Album", "source": "Pitchfork"}
        tour = {"title": "Artist Announces World Tour Dates", "source": "Pitchfork"}
        self.assertGreater(editorial_score(release, "newMusic"), editorial_score(tour, "newMusic"))

    def test_reality_premiere_is_demoted(self):
        from vip_newsletter.ranking import editorial_score
        reality = {"title": "Selling Sunset", "genres": ["Reality"], "rating": 8}
        drama = {"title": "The Devil's Hour", "genres": ["Drama"], "rating": 8}
        self.assertLess(editorial_score(reality, "tvPremieres"), editorial_score(drama, "tvPremieres"))

    def test_source_cap_limits_dominance(self):
        from vip_newsletter.ranking import finalize_category
        items = [{"headline": f"WWD Store Opening {i}", "source": "WWD"} for i in range(6)]
        items += [{"headline": f"BoF Acquisition {i}", "source": "BoF"} for i in range(4)]
        selected = finalize_category(items, "industryNews", 6)
        self.assertLessEqual(sum(i["source"] == "WWD" for i in selected), 4)

    def test_music_merchandise_is_not_a_new_release(self):
        with mock.patch.dict(sys.modules, {"feedparser": mock.Mock()}):
            from vip_newsletter.main import _is_music_product
        self.assertTrue(_is_music_product({"title": "Gorillaz team up with We Are Rewind for special limited edition boombox"}))
        self.assertFalse(_is_music_product({"title": "Damon Albarn Previews Soundtrack With Two New Songs"}))

    def test_manual_workflow_ignores_and_preserves_sent_history(self):
        with mock.patch.dict(sys.modules, {"feedparser": mock.Mock()}):
            from vip_newsletter.main import NewsletterScraper, _is_manual_workflow_run
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}):
            self.assertTrue(_is_manual_workflow_run())
            scraper = NewsletterScraper()
            with mock.patch("vip_newsletter.main.merge_and_persist_cache", return_value=[]), \
                    mock.patch("vip_newsletter.main.get_sent_story_keys") as sent_history:
                scraper.build_cache()
                sent_history.assert_not_called()
            self.assertEqual(scraper.sent_keys, set())
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"}):
            self.assertFalse(_is_manual_workflow_run())

    def test_sent_history_survives_candidate_pruning(self):
        from vip_newsletter.cache import mark_items_sent, get_sent_story_keys, merge_and_persist_cache
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cache.json")
            item = self.raw("Dior Names Sabrina Carpenter Global Ambassador")
            merge_and_persist_cache([item], path)
            mark_items_sent([item], path)
            self.assertTrue(get_sent_story_keys(path))
            merge_and_persist_cache([], path)
            self.assertTrue(get_sent_story_keys(path))

    def test_event_names_do_not_overwrite_across_years(self):
        from vip_newsletter.editorial_config import SEMI_STATIC_EVENTS
        self.assertIsInstance(SEMI_STATIC_EVENTS, list)
        self.assertIn("Academy Awards (Oscars)", dict(SEMI_STATIC_EVENTS))
        self.assertIn("2027-03-14", dict(SEMI_STATIC_EVENTS).values())

    def test_volume_is_58_slots(self):
        from vip_newsletter.editorial_config import MAX_ITEMS
        self.assertEqual(sum(MAX_ITEMS.values()), 58)

    def test_template_hierarchy_and_full_ambassador_headline(self):
        from jinja2 import Template
        with open("newsletter_template.html", encoding="utf-8") as f:
            html = Template(f.read()).render(
                topStories=[{"headline": "Puig Acquisition", "category_label": "Industry"}],
                industryNews=[{"headline": "Puig Acquisition"}],
                ambassadors=[{"headline": "Dior Names Sabrina Carpenter Global Ambassador", "talent": "Sabrina", "brand": "Dior"}],
                events=[{"name": "Oscars", "date": "Mar 14, 2027"}],
            )
        self.assertLess(html.index("To Note This Week"), html.index(">Industry News</h2>"))
        self.assertLess(html.index(">Industry News</h2>"), html.index(">Key Award Shows &amp; Events Ahead</h2>"))
        self.assertIn("Dior Names Sabrina Carpenter Global Ambassador", html)
        self.assertNotIn("Sabrina</strong> for Dior", html)


if __name__ == "__main__":
    unittest.main()

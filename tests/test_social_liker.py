import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock, patch

from social_liker import (
    MAX_LIKES,
    challenge_reason,
    classify_language,
    extract_like_count,
    instagram_caption_from_metadata,
    is_instagram_reel,
    like_post,
    load_seen,
    normalize_post_url,
    parse_compact_count,
    parse_instagram_post_date,
    parse_threads_post_date,
    post_is_from_today,
    save_seen,
    search_urls,
)


class UrlTests(unittest.TestCase):
    def test_threads_url_is_canonicalized(self):
        self.assertEqual(
            normalize_post_url(
                "threads", "/@some.user/post/AbC_123?igsh=secret#reply"
            ),
            "https://www.threads.com/@some.user/post/AbC_123",
        )

    def test_instagram_accepts_posts_but_rejects_reels(self):
        self.assertEqual(
            normalize_post_url("instagram", "/p/AbC_123/?img_index=2"),
            "https://www.instagram.com/p/AbC_123/",
        )
        self.assertIsNone(normalize_post_url("instagram", "/reel/XyZ-456/"))

    def test_non_post_urls_are_rejected(self):
        self.assertIsNone(normalize_post_url("threads", "/@some.user"))
        self.assertIsNone(normalize_post_url("instagram", "/explore/"))
        self.assertIsNone(normalize_post_url("instagram", "javascript:alert(1)"))

    def test_instagram_has_hashtag_fallback(self):
        urls = search_urls("instagram", "duolingo")
        self.assertIn("keyword", urls[0])
        self.assertIn("/explore/tags/duolingo/", urls[1])

    def test_multiword_keyword_has_no_invalid_hashtag_fallback(self):
        urls = search_urls("instagram", "app for vocabulary")
        self.assertEqual(len(urls), 1)
        self.assertIn("app%20for%20vocabulary", urls[0])


class FilterTests(unittest.TestCase):
    def test_compact_like_counts(self):
        cases = {
            "999": 999,
            "1,000": 1000,
            "1K": 1000,
            "1.2K": 1200,
            "2M": 2_000_000,
            "not available": None,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(parse_compact_count(raw), expected)

    def test_language_detection_requires_confident_english(self):
        self.assertEqual(
            classify_language("I use Anki every day to practice English vocabulary."),
            "english",
        )
        self.assertEqual(
            classify_language("Ich lerne jeden Tag neue Vokabeln mit dieser Anwendung."),
            "non_english",
        )
        self.assertEqual(classify_language(""), "language_unknown")
        self.assertEqual(classify_language("???"), "language_unknown")

    def test_post_dates_must_match_current_day(self):
        self.assertEqual(parse_threads_post_date("user\n12/27/26\nAnki"), date(2026, 12, 27))
        self.assertEqual(
            parse_instagram_post_date("user on December 27, 2026: \"Anki\". "),
            date(2026, 12, 27),
        )
        self.assertIsNone(parse_threads_post_date("user\nno date\nAnki"))
        page = Mock()
        page.locator.return_value.first.get_attribute.return_value = (
            "user on December 27, 2026: \"Anki\". "
        )
        self.assertEqual(
            post_is_from_today(page, "instagram", today=date(2026, 12, 27)),
            "today",
        )
        self.assertEqual(
            post_is_from_today(page, "instagram", today=date(2026, 12, 28)),
            "not_today",
        )
        page.locator.return_value.first.get_attribute.return_value = "no date"
        self.assertEqual(
            post_is_from_today(page, "instagram", today=date(2026, 12, 27)),
            "date_unknown",
        )

    def test_threads_relative_dates_handle_midnight_correctly(self):
        page = Mock()
        page.locator.return_value.first.count.return_value = 1
        page.locator.return_value.first.inner_text.return_value = "user\n30m\nAnki post"
        now = datetime(2026, 12, 27, 0, 15)
        self.assertEqual(post_is_from_today(page, "threads", now=now), "not_today")
        page.locator.return_value.first.inner_text.return_value = "user\n10m\nAnki post"
        self.assertEqual(post_is_from_today(page, "threads", now=now), "today")

    def test_instagram_alternate_visible_like_count(self):
        page = Mock()
        page.locator.return_value.first.get_attribute.return_value = ""
        page.locator.return_value.first.count.return_value = 0
        page.locator.return_value.inner_text.return_value = "5\nLiked by someone and others"
        self.assertEqual(extract_like_count(page, "instagram", Mock()), 5)

    def test_instagram_metadata_count_overrides_comment_counts(self):
        page = Mock()
        page.locator.return_value.first.count.return_value = 1
        page.locator.return_value.first.get_attribute.return_value = (
            "11K likes, 94 comments - someone on Instagram"
        )
        page.locator.return_value.inner_text.return_value = "3 likes\nReply"
        self.assertEqual(extract_like_count(page, "instagram", Mock()), 11000)

    def test_instagram_metadata_caption_and_reel_detection(self):
        page = Mock()
        page.locator.return_value.first.get_attribute.return_value = (
            'Someone on Instagram: "Practicing vocabulary every day with Anki."'
        )
        self.assertEqual(
            instagram_caption_from_metadata(page),
            "Practicing vocabulary every day with Anki.",
        )
        page.locator.return_value.first.get_attribute.return_value = (
            "Someone (@someone) • Instagram reel"
        )
        self.assertTrue(is_instagram_reel(page))
        page.locator.return_value.first.get_attribute.return_value = (
            "Someone (@someone) • Instagram photos and videos"
        )
        self.assertFalse(is_instagram_reel(page))
        page.locator.return_value.first.count.return_value = 0
        self.assertFalse(is_instagram_reel(page))
        self.assertEqual(instagram_caption_from_metadata(page), "")

    def run_filtered_post(self, caption, count):
        page = Mock()
        page.url = "https://www.instagram.com/p/example/"
        button = Mock()
        with (
            patch("social_liker.assert_usable"),
            patch("social_liker.is_instagram_reel", return_value=False),
            patch("social_liker.like_button", side_effect=[None, button]),
            patch("social_liker.post_caption", return_value=caption),
            patch("social_liker.post_is_from_today", return_value="today"),
            patch("social_liker.extract_like_count", return_value=count),
        ):
            return like_post(page, "instagram", page.url, dry_run=True)

    def test_like_limit_allows_exactly_one_thousand_only(self):
        caption = "This English post has enough words for reliable language detection."
        self.assertEqual(self.run_filtered_post(caption, MAX_LIKES), "candidate")
        self.assertEqual(self.run_filtered_post(caption, 1001), "too_popular")
        self.assertEqual(self.run_filtered_post(caption, 1100), "too_popular")
        self.assertEqual(self.run_filtered_post(caption, None), "like_count_unknown")

    def test_non_english_post_is_skipped(self):
        self.assertEqual(
            self.run_filtered_post("Dies ist ein deutscher Beitrag über Vokabeln.", 10),
            "non_english",
        )


class ChallengeTests(unittest.TestCase):
    def test_detects_challenge_url_and_text(self):
        self.assertIsNotNone(challenge_reason("https://x.test/challenge/", ""))
        self.assertIsNotNone(
            challenge_reason("https://x.test/post/1", "Please complete the CAPTCHA")
        )

    def test_ordinary_post_is_not_challenge(self):
        self.assertIsNone(
            challenge_reason("https://x.test/post/1", "I love studying with Anki")
        )


class SeenStateTests(unittest.TestCase):
    def test_corrupt_state_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "seen.json"
            path.write_text("not json")
            self.assertEqual(load_seen(path), {"threads": {}, "instagram": {}})

    def test_state_is_saved_and_trimmed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "seen.json"
            seen = {
                "threads": {f"https://x/{index}": str(index) for index in range(8)},
                "instagram": {},
            }
            save_seen(path, seen, maximum=3)
            saved = json.loads(path.read_text())
            self.assertEqual(len(saved["threads"]), 3)
            self.assertIn("https://x/7", saved["threads"])
            self.assertEqual(load_seen(path), saved)


if __name__ == "__main__":
    unittest.main()

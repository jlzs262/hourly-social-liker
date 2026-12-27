import json
import tempfile
import unittest
from pathlib import Path

from social_liker import (
    challenge_reason,
    load_seen,
    normalize_post_url,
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

    def test_instagram_post_and_reel_urls(self):
        self.assertEqual(
            normalize_post_url("instagram", "/p/AbC_123/?img_index=2"),
            "https://www.instagram.com/p/AbC_123/",
        )
        self.assertEqual(
            normalize_post_url("instagram", "/reel/XyZ-456/"),
            "https://www.instagram.com/reel/XyZ-456/",
        )

    def test_non_post_urls_are_rejected(self):
        self.assertIsNone(normalize_post_url("threads", "/@some.user"))
        self.assertIsNone(normalize_post_url("instagram", "/explore/"))
        self.assertIsNone(normalize_post_url("instagram", "javascript:alert(1)"))

    def test_instagram_has_hashtag_fallback(self):
        urls = search_urls("instagram", "duolingo")
        self.assertIn("keyword", urls[0])
        self.assertIn("/explore/tags/duolingo/", urls[1])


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

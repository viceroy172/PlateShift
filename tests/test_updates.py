from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plateshift import REPO_URL, __version__, updates  # noqa: E402


class FakeReply:
    def __init__(self, body: bytes, status: int = 200):
        self.body, self.status = body, status

    def read(self, limit: int = -1) -> bytes:
        return self.body if limit < 0 else self.body[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class UpdateTests(unittest.TestCase):
    def test_versions_compare_as_numbers(self):
        self.assertEqual(updates.parse("v0.16.2"), (0, 16, 2))
        self.assertEqual(updates.parse("0.17.0"), (0, 17, 0))
        self.assertIsNone(updates.parse("nightly"))
        self.assertTrue(updates.newer("v0.17.0", "0.16.2"))
        self.assertTrue(updates.newer("0.16.10", "0.16.9"))
        self.assertFalse(updates.newer("v0.16.2", "0.16.2"))
        self.assertFalse(updates.newer("v0.16.1", "0.16.2"))
        self.assertFalse(updates.newer("rubbish", "0.16.2"))

    def test_asks_github_for_the_latest_release_and_nothing_else(self):
        asked = []

        def fetch(request, timeout):
            asked.append((request.full_url, dict(request.header_items()), timeout))
            return FakeReply(json.dumps({"tag_name": "v9.0.0", "html_url": f"{REPO_URL}/releases/tag/v9.0.0",
                                         "body": "notes"}).encode())
        found = updates.latest(fetch)
        self.assertEqual(found, ("9.0.0", f"{REPO_URL}/releases/tag/v9.0.0"))
        url, headers, timeout = asked[0]
        self.assertEqual(url, "https://api.github.com/repos/viceroy172/PlateShift/releases/latest")
        # a plain label, nothing about the computer or its user
        self.assertEqual(headers.get("User-agent"), f"PlateShift/{__version__}")
        self.assertLessEqual(timeout, 10)

    def test_a_link_elsewhere_is_never_offered(self):
        def fetch(request, timeout):
            return FakeReply(json.dumps({"tag_name": "v9.0.0", "html_url": "https://example.com/x"}).encode())
        self.assertEqual(updates.latest(fetch), ("9.0.0", f"{REPO_URL}/releases/latest"))

    def test_no_answer_or_a_strange_one_is_just_no_news(self):
        def offline(request, timeout):
            raise OSError("no network")

        for fetch in (offline, lambda r, timeout: FakeReply(b"not json"),
                      lambda r, timeout: FakeReply(b'{"message": "rate limited"}'),
                      lambda r, timeout: FakeReply(b"{}", status=403)):
            self.assertIsNone(updates.latest(fetch))

    def test_once_a_day_and_only_when_switched_on(self):
        day = 86400
        self.assertFalse(updates.due({}, now=10 * day))                        # off unless asked
        self.assertFalse(updates.due({"check_updates": False}, now=10 * day))
        self.assertTrue(updates.due({"check_updates": True}, now=10 * day))
        on = {"check_updates": True, "update_checked": 10 * day}
        self.assertFalse(updates.due(on, now=10 * day + day - 60))
        self.assertTrue(updates.due(on, now=11 * day))
        # a clock put back doesn't stop it for good
        self.assertTrue(updates.due(on, now=5 * day))


if __name__ == "__main__":
    unittest.main()

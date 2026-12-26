import json
import unittest
from email.message import Message
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from scripts import update_hub as hub


class RecoveryTest(unittest.TestCase):
    def test_search_failure(self):
        config = json.loads((hub.ROOT / "sources.json").read_text(encoding="utf-8"))
        config.update(leagues=[], manual_mirrors=[])
        config["discovery"].update(enabled=True, queries=["test"])
        saved = {"domain": "sport.test", "url": "https://sport.test/", "title": "Sport",
                 "ok_streak": 3, "last_ok_iso": "2026-01-01T00:00:00-05:00"}
        for error, expected in [
            (HTTPError("https://html.duckduckgo.com/", 429, "Limited", {}, BytesIO()), "rate_limited"),
            (TimeoutError("timeout"), "partial"),
        ]:
            with self.subTest(expected), TemporaryDirectory() as directory:
                root = Path(directory)
                output = root / "live_status.json"
                memory = root / "mirror_memory.json"
                memory.write_text(json.dumps([saved]), encoding="utf-8")
                (root / "sources.json").write_text(json.dumps(config), encoding="utf-8")
                response = BytesIO(b"<html><title>Sport</title></html>")
                response.status = 200
                response.headers = Message()
                response.headers["Content-Type"] = "text/html"
                response.geturl = lambda: saved["url"]
                with (
                    patch.object(hub, "ROOT", root),
                    patch.object(hub, "OUTPUT", output),
                    patch.object(hub, "fetch", side_effect=error),
                    patch.object(hub.PublicRedirects, "validate"),
                    patch.object(hub, "build_opener") as opener,
                ):
                    opener.return_value.open.return_value = response
                    hub.main()
                data = json.loads(output.read_text(encoding="utf-8"))
                self.assertEqual(data["discovery_status"], expected)
                self.assertEqual(data["discovered_count"], 0)
                self.assertEqual(data["best_mirror"]["origin"], "memory")
                self.assertEqual(data["best_mirror"]["url"], saved["url"])
                self.assertEqual(json.loads(memory.read_text(encoding="utf-8"))[0]["ok_streak"], 4)
                self.assertEqual(data["fallback_search"], config["fallback_search"])
                url = urlsplit(data["fallback_search"]["url"])
                self.assertEqual(url.scheme, "https")
                self.assertIn(url.hostname, ("html.duckduckgo.com", "lite.duckduckgo.com"))
                self.assertTrue(parse_qs(url.query)["q"][0].strip())

    def test_filter_and_deduplicate(self):
        html = """
        <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fsport.test%2Fa">A</a>
        <a class="result-link" href="http://sport.test/b">B</a>
        <a class="result-link" href="https://m.youtube.com/">C</a>
        """
        settings = {"blacklist_domains": ["youtube.com"], "max_candidates_per_query": 6}
        self.assertEqual(hub.result_domains(html, settings), ["sport.test"])

    def test_offline_keeps_last_success(self):
        saved = {"domain": "sport.test", "ok_streak": 3, "last_ok_iso": "2026-01-01T00:00:00Z"}
        self.assertEqual(hub.update_memory([saved], [], "now"), [{**saved, "ok_streak": 0}])

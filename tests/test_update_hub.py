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


class MatchTest(unittest.TestCase):
    now = hub.datetime(2026, 12, 26, 15, tzinfo=hub.LIMA)
    mirror = {"domain": "sport.test", "latency_ms": 480}

    def result(self, html, status="LIVE", time="15:00"):
        parser = hub.Agenda("https://sport.test/")
        parser.feed(html)
        parser.close()
        match = dict(home="Manchester United", away="París Saint-Germain", status=status, time_lima=time)
        hub.add_options(match, [(self.mirror, parser.events)], self.now)
        return match

    def test_featured_clubs(self):
        config = json.loads((hub.ROOT / "sources.json").read_text(encoding="utf-8"))
        for home, away, tier in [
            ("FC Barcelona", "Valencia", "club"),
            ("Sevilla", "Real Madrid CF", "club"),
            ("Man City", "Everton", "club"),
            ("Universitario de Deportes", "Melgar", "club"),
            ("Peru", "España", "marquee"),
            ("Barcelona", "Real Madrid", "marquee"),
            ("Valencia", "Sevilla", None),
        ]:
            with self.subTest(home=home, away=away):
                match = dict(home=home, away=away, status="LIVE", time_lima="15:00")
                hub.prepare_matches([match], config["featured_clubs"])
                self.assertIs(match["is_featured"], tier is not None)
                self.assertEqual(match["featured_tier"], tier)

    def test_featured_order(self):
        matches = [
            dict(home="Valencia", away="Sevilla", status="UPCOMING", time_lima="15:00"),
            dict(home="Barcelona", away="Getafe", status="UPCOMING", time_lima="15:00"),
            dict(home="Betis", away="Celta", status="UPCOMING", time_lima="14:00"),
            dict(home="Oviedo", away="Elche", status="LIVE", time_lima="16:00"),
        ]
        hub.prepare_matches(matches, ["Barcelona"])
        self.assertEqual([m["home"] for m in matches], ["Oviedo", "Betis", "Barcelona", "Valencia"])

    def test_options(self):
        match = self.result("""
            <li><a href="#">15:00 FC Man Utd vs. PSG</a><ul>
            <li><a href="/canal/1"><b>ESPN 2</b></a></li>
            <li><a href="/canal/1#play">Opción 1</a></li></ul></li>
            <a href="/partido/42">Man Utd - PSG</a>""")
        self.assertEqual(match["match_availability"], "available")
        self.assertEqual([o["url"] for o in match["options"]],
                         ["https://sport.test/canal/1", "https://sport.test/partido/42"])
        self.assertEqual(match["options"][0]["channel_hint"], "ESPN 2")

    def test_fastest_six(self):
        slow = {"domain": "slow.test", "latency_ms": 800}
        events = [("Man Utd", "PSG", f"https://sport.test/{i}", "ESPN") for i in range(7)]
        match = dict(home="Man Utd", away="PSG", status="LIVE")
        hub.add_options(match, [(slow, [("Man Utd", "PSG", "https://slow.test/1", "ESPN")]),
                                (self.mirror, events)], self.now)
        self.assertEqual([o["url"] for o in match["options"]], [e[2] for e in events[:6]])

    def test_aliases(self):
        for a, b in [("Barça", "FC Barcelona"), ("U", "Universitario de Deportes"),
                     ("Alianza", "Club Alianza Lima"), ("Cristal", "Sporting Cristal"),
                     ("Nottm Forest", "Nottingham Forest"), ("Spurs", "Tottenham Hotspur"),
                     ("Man City", "Manchester City"), ("Wolves", "Wolverhampton")]:
            self.assertTrue(hub.same_team(a, b))

    def test_no_cross_match(self):
        match = self.result("""
            <div><div class="match">Man Utd vs PSG</div>
            <div class="match">Man City vs PSG<a href="/city">ESPN</a></div></div>
            <a href="/a">Man Utd vs PSG U21</a>
            <a href="/b">Man Utd vs Barcelona</a>
            <a href="/c">Manchester vs PSG</a>""")
        self.assertEqual(match["options"], [])

    def test_no_homepage_or_ads(self):
        for href in ["/", "/?id=2", "#play", "/index.html", "/app.apk", "//t.me/a",
                     "/ads/1", "/redirect?url=x", "javascript:void(0)", "/telegram"]:
            with self.subTest(href):
                self.assertEqual(self.result(f'<a href="{href}">Man Utd vs PSG</a>')["options"], [])

    def test_agenda_sources_and_inline_list(self):
        parsed = hub.parse_agenda("""
            <script src="/agenda.js"></script><a href="/eventos/42">Ver</a>
            <script>window.config={"agendaUrl":"https://feed.test/events.json"};
            const partidos = [{local:'Man Utd', visitante:'PSG',
                canales:[{canal:'DSports',url:'/tv/1'},{url:'/ads/1'}]}];</script>
        """, "https://sport.test/")
        self.assertEqual(set(parsed.sources), {"/agenda.js", "/eventos/42", "https://feed.test/events.json"})
        self.assertEqual(parsed.events, [("Man Utd", "PSG", "https://sport.test/tv/1", "DSports")])

    def test_external_feed_uses_mirror_for_relative_embeds(self):
        feed = {"data": [{"attributes": {"diary_description": "Liga: Fulham vs Brighton",
                "embeds": {"data": [{"attributes": {"embed_name": "Disney+",
                "embed_iframe": "/embed/eventos.html?r=123"}}]}}}]}
        parsed = hub.parse_agenda(json.dumps(feed), "https://sport.test/")
        self.assertEqual(parsed.events, [("Fulham", "Brighton",
                         "https://sport.test/embed/eventos.html?r=123", "Disney+")])
        match = dict(home="Fulham", away="Brighton & Hove Albion", away_short="Brighton", status="LIVE")
        hub.add_options(match, [(self.mirror, parsed.events)], self.now)
        self.assertEqual(match["options"][0]["channel_hint"], "Disney+")

    def test_missing(self):
        for status, time, expected in [("LIVE", "14:00", "not_found"),
                                       ("UPCOMING", "15:30", "not_found"),
                                       ("UPCOMING", "15:31", "pending_kickoff")]:
            match = self.result("", status, time)
            self.assertEqual(match["match_availability"], expected)
            self.assertTrue(match["match_notice"])
            self.assertEqual(match["options"], [])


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
                    patch.object(hub, "scan_agenda", return_value=[]),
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

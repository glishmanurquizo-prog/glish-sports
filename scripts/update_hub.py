import json
import re
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from ipaddress import ip_address
from pathlib import Path
from time import perf_counter, sleep
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data/live_status.json"
try:
    LIMA = ZoneInfo("America/Lima")
except ZoneInfoNotFoundError:  # Windows sin base IANA
    LIMA = timezone(timedelta(hours=-5))

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
STATES = {"in": "LIVE", "pre": "UPCOMING", "post": "FINISHED"}
ORDER = {"LIVE": 0, "UPCOMING": 1, "FINISHED": 2}


def fetch(url):
    if urlsplit(url).scheme not in ("http", "https"):
        raise ValueError("Se requiere HTTP o HTTPS")
    return urlopen(Request(url, headers={"User-Agent": UA}), timeout=6)


class Results(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            fields = dict(attrs)
            classes = (fields.get("class") or "").split()
            if "result__a" in classes or "result-link" in classes:
                self.links.append(fields.get("href") or "")


def domain_of(url, blacklist):
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").rstrip(".").encode("idna").decode().lower()
        if parsed.scheme not in ("http", "https") or parsed.username is not None:
            return None
        if parsed.port not in (None, 80, 443) or not re.fullmatch(r"[\w.-]+\.[a-z]{2,}", host):
            return None
        if any(host == d or host.endswith("." + d) for d in blacklist):
            return None
        return host
    except ValueError:
        return None


def result_domains(html, settings):
    parser = Results()
    parser.feed(html)
    domains = {}
    for link in parser.links:
        try:
            parts = urlsplit(urljoin("https://html.duckduckgo.com/", link))
            if parts.hostname in ("duckduckgo.com", "html.duckduckgo.com", "lite.duckduckgo.com"):
                link = parse_qs(parts.query).get("uddg", [""])[0]
            host = domain_of(link, settings["blacklist_domains"])
            if host:
                domains[host] = None
        except ValueError:
            continue
    return list(domains)[:settings["max_candidates_per_query"]]


def discover(settings):
    domains = {}
    status = "ok"
    if not settings["enabled"] or not settings["queries"]:
        return [], "partial"
    for index, query in enumerate(settings["queries"]):
        if index:
            sleep(1)
        try:
            with fetch("https://html.duckduckgo.com/html/?" + urlencode({"q": query})) as response:
                html = response.read(750000).decode("utf-8", "replace")
                if response.status in (202, 429) or "anomaly-modal" in html:
                    status = "rate_limited"
                    break
            found = result_domains(html, settings)
            if not found:
                status = "partial"
            domains.update(dict.fromkeys(found))
        except HTTPError as exc:
            exc.close()
            if exc.code == 429:
                status = "rate_limited"
                break
            print(f"Buscador: HTTP {exc.code}", file=sys.stderr)
            status = "partial"
        except Exception as exc:
            print(f"Buscador: {exc}", file=sys.stderr)
            status = "partial"
    return list(domains), status


def candidates(config, memory, found):
    merged = {}
    for origin, entries in (
        ("discovered", [{"url": f"https://{host}/"} for host in found]),
        ("memory", memory),
        ("manual", config["manual_mirrors"]),
    ):
        for item in entries:
            if isinstance(item, str):
                item = {"url": item}
            if not item.get("enabled", True):
                continue
            host = domain_of(item["url"], config["discovery"]["blacklist_domains"])
            if host:
                merged[host] = {
                    "id": host, "domain": host, "name": item.get("name") or host,
                    "url": f"https://{host}/", "origin": origin,
                }
    return merged.values()


class PublicRedirects(HTTPRedirectHandler):
    def __init__(self, blacklist):
        self.blacklist = blacklist

    def validate(self, url):
        host = domain_of(url, self.blacklist)
        if not host or urlsplit(url).scheme != "https":
            raise ValueError("Destino no permitido")
        for addr in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM):
            if not ip_address(addr[4][0]).is_global:
                raise ValueError("Dirección no pública")

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.validate(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_mirror(mirror, settings, previous):
    url = mirror["url"]
    result = {**mirror, "status": "offline", "status_code": None, "final_url": url,
              "title": "", "ok_streak": 0}
    start = perf_counter()
    try:
        redirects = PublicRedirects(settings["blacklist_domains"])
        redirects.validate(url)
        with build_opener(redirects).open(Request(url, headers={"User-Agent": UA}), timeout=6) as response:
            result.update(status_code=response.status, final_url=response.geturl())
            if response.status != 200 or response.headers.get_content_type() not in (
                "text/html", "application/xhtml+xml"
            ):
                raise ValueError("Respuesta no válida")
            body = response.read(65536).decode("utf-8", errors="replace")
            match = re.search(r"<title\b[^>]*>(.*?)</title\s*>", body, re.I | re.S)
            title = " ".join(unescape(match[1]).split()) if match else ""
            if title and not any(word.casefold() in title.casefold()
                                 for word in settings["reject_title_keywords"] if word.strip()):
                result.update(status="online", title=title[:250], ok_streak=previous + 1)
    except HTTPError as exc:
        result.update(status_code=exc.code, final_url=exc.geturl())
        exc.close()
    except Exception as exc:
        print(f"{mirror['domain']}: {exc}", file=sys.stderr)
    result["latency_ms"] = round((perf_counter() - start) * 1000)
    return result


def update_memory(memory, online, timestamp):
    entries = [
        {"url": m["url"], "domain": m["domain"], "title": m["title"],
         "last_ok_iso": timestamp, "ok_streak": m["ok_streak"]}
        for m in online
    ]
    current = {m["domain"] for m in online}
    # Conservar la última verificación buena tras un fallo transitorio.
    entries.extend({**m, "ok_streak": 0} for m in memory if m["domain"] not in current)
    return entries[:8]


def _team_color(team):
    raw = (team.get("color") or team.get("alternateColor") or "").strip().lstrip("#")
    return f"#{raw}" if re.fullmatch(r"[0-9a-fA-F]{6}", raw) else None


def parse_match(event, league, day):
    kickoff = datetime.fromisoformat(event["date"].replace("Z", "+00:00")).astimezone(LIMA)
    if kickoff.date() != day:
        return None
    competition = event["competitions"][0]
    teams = {team["homeAway"]: team for team in competition["competitors"]}
    state = STATES[event["status"]["type"]["state"]]
    home, away = teams["home"], teams["away"]
    ht, at = home["team"], away["team"]
    return {
        "league": league,
        "home": ht["displayName"],
        "away": at["displayName"],
        "home_short": ht.get("shortDisplayName") or ht["displayName"],
        "away_short": at.get("shortDisplayName") or at["displayName"],
        "home_logo": ht.get("logo") or None,
        "away_logo": at.get("logo") or None,
        "home_color": _team_color(ht),
        "away_color": _team_color(at),
        "venue": (competition.get("venue") or {}).get("fullName") or None,
        "home_score": None if state == "UPCOMING" else home.get("score"),
        "away_score": None if state == "UPCOMING" else away.get("score"),
        "time_lima": kickoff.strftime("%H:%M"),
        "status": state,
    }


def league_matches(league, day):
    # La noche en Lima puede corresponder al día siguiente en UTC.
    slug = league["slug"]
    url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard"
    matches = []
    seen = set()
    for date in (day, day + timedelta(days=1)):
        try:
            with fetch(f"{url}?dates={date:%Y%m%d}") as response:
                events = json.load(response)["events"]
                if not isinstance(events, list):
                    raise ValueError("events inválido")
        except Exception as exc:
            print(f"{slug} {date}: consulta fallida ({exc})", file=sys.stderr)
            continue
        for event in events:
            try:
                match = parse_match(event, league["name"], day)
                if match and event["id"] not in seen:
                    seen.add(event["id"])
                    matches.append(match)
            except (KeyError, ValueError, IndexError, TypeError, AttributeError) as exc:
                print(f"{slug}: evento omitido ({exc})", file=sys.stderr)
    print(f"{slug}: {len(matches)}")
    return matches


def main():
    config = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
    day = datetime.now(LIMA).date()
    memory_path = OUTPUT.with_name("mirror_memory.json")
    memory = json.loads(memory_path.read_text(encoding="utf-8")) if memory_path.exists() else []
    streaks = {m["domain"]: m["ok_streak"] for m in memory}
    settings = config["discovery"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        leagues = [pool.submit(league_matches, league, day) for league in config["leagues"]]
        found, status = discover(settings)
        print(f"discovery_status={status} candidatos={len(found)}")
        checks = [
            pool.submit(check_mirror, m, settings, streaks.get(m["domain"], 0))
            for m in candidates(config, memory, found)
        ]
        mirrors = [check.result() for check in checks]
        matches = [match for league in leagues for match in league.result()]

    mirrors.sort(key=lambda m: (m["status"] != "online", m["origin"] != "manual",
                                -m["ok_streak"], m["latency_ms"]))
    matches.sort(key=lambda m: (ORDER[m["status"]], m["time_lima"]))
    online = [m for m in mirrors if m["status"] == "online"]
    now = datetime.now(LIMA)
    data = {
        "generated_at_iso": now.isoformat(timespec="seconds"),
        "generated_at_lima": now.strftime("%d/%m/%Y %H:%M:%S"),
        "discovery_status": status,
        "discovered_count": len(found),
        "fallback_search": config["fallback_search"],
        "best_mirror": online[0] if online else None,
        "mirrors": mirrors,
        "matches": matches,
        "news_pe": config["news_pe"],
    }
    OUTPUT.parent.mkdir(exist_ok=True)
    updated = update_memory(memory, online, data["generated_at_iso"])
    memory_path.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    OUTPUT.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{data['generated_at_lima']} Lima | {len(matches)} partidos | {len(online)}/{len(mirrors)} online")


if __name__ == "__main__":
    main()

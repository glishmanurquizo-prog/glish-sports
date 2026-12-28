import asyncio
import ast
import json
import re
import socket
import sys
import unicodedata
from difflib import SequenceMatcher
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from html import unescape
from html.parser import HTMLParser
from ipaddress import ip_address
from itertools import zip_longest
from pathlib import Path
from time import perf_counter, sleep
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlsplit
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
    families = config.get("families", {})
    seeds = [{"url": f"https://{domain}/", "family": family}
             for family, group in families.items() for domain in group["domains"]]
    for origin, entries in (
        ("discovered", [{"url": f"https://{host}/"} for host in found]),
        ("seed", seeds),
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
                key = re.sub("[^a-z0-9]", "", host)
                family = item.get("family") or merged.get(host, {}).get("family") or next(
                    (name for name, group in families.items() if any(a in key for a in group["aliases"])), None)
                if origin == "discovered" and families and not family:
                    continue
                merged[host] = {
                    "family": family or "otros_deportes",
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
         "family": m.get("family"), "last_ok_iso": timestamp, "ok_streak": m["ok_streak"]}
        for m in online
    ]
    current = {m["domain"] for m in online}
    # Conservar la última verificación buena tras un fallo transitorio.
    entries.extend({**m, "ok_streak": 0} for m in memory if m["domain"] not in current)
    return entries[:72]


def _team_color(team):
    raw = (team.get("color") or team.get("alternateColor") or "").strip().lstrip("#")
    return f"#{raw}" if re.fullmatch(r"[0-9a-fA-F]{6}", raw) else None


def match_events(competition, teams):
    sides = {str(t["team"]["id"]): side for side, t in teams.items() if t["team"].get("id")}
    events = []
    for detail in competition.get("details") or []:
        if not isinstance(detail, dict) or detail.get("shootout"):
            continue
        kind = (detail.get("type") or {}).get("text", "").lower()
        if detail.get("redCard") or "red card" in kind:
            event_type = "red_card"
        elif detail.get("scoringPlay") or kind in ("goal", "own goal", "penalty goal"):
            event_type = "goal"
        else:
            continue
        side = sides.get(str((detail.get("team") or {}).get("id")))
        athlete = (detail.get("athletesInvolved") or [{}])[0] or {}
        player = athlete.get("displayName") or athlete.get("fullName") or athlete.get("shortName")
        minute = (detail.get("clock") or {}).get("displayValue")
        if side and player and minute:
            events.append(dict(minute=minute, player=player, team=side, type=event_type))
    return events


def parse_match(event, league, day):
    kickoff = datetime.fromisoformat(event["date"].replace("Z", "+00:00")).astimezone(LIMA)
    if kickoff.date() != day:
        return None
    competition = event["competitions"][0]
    teams = {team["homeAway"]: team for team in competition["competitors"]}
    status = event["status"]
    phase = status["type"]
    state = STATES[phase["state"]]
    clock = status.get("displayClock") if state == "LIVE" else None
    if phase.get("name") == "STATUS_HALFTIME" or phase.get("shortDetail") == "HT":
        clock = "HT"
    elif state == "FINISHED":
        clock = phase.get("shortDetail") or "FT"
    home, away = teams["home"], teams["away"]
    ht, at = home["team"], away["team"]
    return {
        "league": league,
        "clock": clock,
        "status_detail": phase.get("detail") or phase.get("description"),
        "events": match_events(competition, teams),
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
                payload = json.load(response)
                events = payload["events"]
                logos = ((payload.get("leagues") or [{}])[0].get("logos") or [{}])
                if not isinstance(events, list):
                    raise ValueError("events inválido")
        except Exception as exc:
            print(f"{slug} {date}: consulta fallida ({exc})", file=sys.stderr)
            continue
        for event in events:
            try:
                match = parse_match(event, league["name"], day)
                if match and event["id"] not in seen:
                    match.update(league_logo=logos[0].get("href"), league_slug=slug,
                                 event_id=str(event["id"]))
                    seen.add(event["id"])
                    matches.append(match)
            except (KeyError, ValueError, IndexError, TypeError, AttributeError) as exc:
                print(f"{slug}: evento omitido ({exc})", file=sys.stderr)
    print(f"{slug}: {len(matches)}")
    return matches


ALIASES = {
    "man united": "manchester united", "inter milan": "inter", "internazionale": "inter",
    "milan": "ac milan", "atletico madrid": "atletico de madrid", "atletico": "atletico de madrid",
    "bayern": "bayern munich", "bayern munchen": "bayern munich", "borussia dortmund": "dortmund",
    "boca": "boca juniors", "river": "river plate", "brazil": "brasil", "spain": "espana",
    "france": "francia", "england": "inglaterra", "germany": "alemania", "italy": "italia",
    "netherlands": "paises bajos",
    "man utd": "manchester united", "man city": "manchester city",
    "spurs": "tottenham", "tottenham hotspur": "tottenham",
    "wolves": "wolverhampton", "wolverhampton wanderers": "wolverhampton",
    "nottm forest": "nottingham forest", "psg": "paris saint germain",
    "barca": "barcelona", "u": "universitario", "universitario de deportes": "universitario",
    "alianza": "alianza lima", "cristal": "sporting cristal",
}


def normalize_team(name):
    name = unicodedata.normalize("NFKD", name.casefold())
    name = "".join(c for c in name if not unicodedata.combining(c))
    words = re.findall(r"[^\W_]+", name.replace(".", ""))
    key = " ".join(w for w in words if w not in {"fc", "cf", "cd", "club"})
    return ALIASES.get(key, key)


def prepare_matches(matches, featured_clubs):
    clubs = {normalize_team(name) for name in featured_clubs}
    for match in matches:
        count = sum(any(normalize_team(match.get(key) or "") in clubs for key in (side, side + "_short"))
                    for side in ("home", "away"))
        match["is_featured"] = count > 0
        match["featured_tier"] = (None, "club", "marquee")[count]
    matches.sort(key=lambda m: (ORDER[m["status"]], m["time_lima"], not m["is_featured"]))


def same_team(left, right):
    a, b = normalize_team(left), normalize_team(right)
    return bool(a and sorted(a.split()) == sorted(b.split()) and SequenceMatcher(None, a, b).ratio() >= .94)


DUEL = re.compile(r"\s+(?:vs?\.?|versus|[-–—])\s+", re.I)
CHANNEL = re.compile(r"\b(?:espn|star\+|disney\+|fox sports|dsports|directv sports|liga 1 max|movistar deportes|tnt sports|golperu|dazn)\s*\d*", re.I)
RESOURCE = re.compile(r"/(?:agenda|eventos?|events?|partidos?|matches)(?:[./_?-]|$)", re.I)


def direct_url(base, href):
    try:
        url = urljoin(base, href.strip()).split("#")[0]
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc.lower() != urlsplit(base).netloc.lower():
            return None
        path = unquote(parsed.path).strip("/").casefold()
        if re.fullmatch(r"(?:index|home|inicio|agenda|canales|en-vivo|portada)?(?:\.html?|\.php)?", path):
            return None
        if path in {"canal", "canal.html", "partido", "evento", "watch", "player"} and not parsed.query:
            return None
        if path == unquote(urlsplit(base).path).strip("/").casefold():
            return None
        if re.search(r"\\|\.\.|\.apk|https?:|(?:^|[/_.?&=-])(?:ads?|publi\w*|banner|go|redirect|descargar?|download|telegram|whatsapp|facebook|instagram|twitter|tiktok|apuestas?|bet\w*)\b",
                     unquote(parsed.path + "?" + parsed.query), re.I):
            return None
        return url
    except ValueError:
        return None


class Agenda(HTMLParser):
    """Keep links local to a single event row or a self-contained anchor."""
    def __init__(self, base):
        super().__init__()
        self.base = base
        self.stack = []
        self.events = []
        self.channels = []
        self.sources = []

    def handle_starttag(self, tag, attrs):
        props = dict(attrs)
        src = props.get("src") or props.get("href") or ""
        if src and RESOURCE.search(src if src.startswith("/") else "/" + src) and "/embed/" not in src:
            self.sources.append(src)
        if tag in {"article", "li", "tr", "div", "a"}:
            row = tag in {"article", "li", "tr"} or re.search(
                r"\b(?:event|evento|match|partido)(?:-row|-item)?\b(?!-)", props.get("class") or "")
            self.stack.append((tag, props.get("href") or "", [], [], row))

    def handle_data(self, data):
        if self.stack and not self.cdata_elem:
            self.stack[-1][2].append(data)

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1][0] != tag:
            return
        _, href, chunks, links, row = self.stack.pop()
        title = " ".join(" ".join(chunks).split())
        if tag == "a":
            url = direct_url(self.base, href) if href else None
            if url and not urlsplit(url).path.endswith((".js", ".json")) and (DUEL.search(title) or CHANNEL.search(title) or
                        re.search(r"\b(?:opci[oó]n|canal|ver|señal|link|stream)\b", title, re.I)):
                links.append((url, title))
                hint = CHANNEL.search(title)
                if hint and not DUEL.search(title):
                    self.channels.append((url, hint.group().strip().upper()))
        if links and len(DUEL.findall(title)) == 1:
            title = re.sub(r"^[^:]+:\s+", "", title)
            title = re.sub(r"^\d{1,2}:\d\d\s*", "", title)
            title = re.sub(r"\s+\d{1,2}:\d\d$", "", title)
            teams = DUEL.split(title)
            if len(teams) == 2:
                for url, label in links:
                    hint = CHANNEL.search(label)
                    name = hint.group().strip().upper() if hint else "Señal directa"
                    self.events.append((*teams, url, " ".join([name, *QUALITY.findall(label)])))
            return
        if row and (tag != "li" or DUEL.search(title) or not links):
            return
        if self.stack:
            if tag == "div" and not self.stack[-1][4] and (links or DUEL.search(title)):
                return
            if tag != "a" or not links or DUEL.search(title):
                self.stack[-1][2].append(title)
            self.stack[-1][3].extend(links)


def structured_events(value, base):
    if isinstance(value, list):
        for item in value:
            yield from structured_events(item, base)
    if not isinstance(value, dict):
        return
    for key in ("data", "attributes", "events", "eventos", "agenda", "matches", "partidos"):
        yield from structured_events(value.get(key), base)
    home = value.get("home") or value.get("local")
    away = value.get("away") or value.get("visitante")
    if not (home and away):
        title = value.get("diary_description") or value.get("title") or value.get("name") or ""
        teams = DUEL.split(unescape(str(title)).split(":")[-1].strip())
        if len(teams) != 2:
            return
        home, away = teams
    channels = (value.get("embeds") or value.get("channels") or value.get("canales")
                or value.get("links") or value.get("options") or [value])
    if isinstance(channels, dict):
        channels = channels.get("data") or [channels]
    if isinstance(channels, str):
        channels = [channels]
    for item in channels or []:
        if isinstance(item, str):
            item = {"url": item}
        if not isinstance(item, dict):
            continue
        item = item.get("attributes") or item
        href = item.get("embed_iframe") or item.get("iframe") or item.get("src") or item.get("url") or item.get("href") or item.get("link")
        url = direct_url(base, href) if isinstance(href, str) else None
        if url and not urlsplit(url).path.endswith((".json", ".js")):
            name = item.get("embed_name") or item.get("channel") or item.get("canal") or item.get("label")
            yield str(home), str(away), url, str(name or item.get("name") or "Señal directa")[:60]


def parse_agenda(body, base):
    parser = Agenda(base)
    body = body.replace("\\/", "/")
    if body.lstrip().startswith(("[", "{")):
        try:
            value, _ = json.JSONDecoder().raw_decode(body.lstrip())
        except ValueError:
            pass
        else:
            parser.events.extend(structured_events(value, base))
            return parser
    parser.feed(body)
    parser.close()
    for match in re.finditer(r"""["']?agendaUrl["']?\s*[:=]\s*["']([^"'<>]+)["']|["']([^"'\s<>]{1,400})["']""", body, re.I):
        source = match[1] or match[2]
        if match[1] or (RESOURCE.search("/" + source) and ("/" in source or "." in source)):
            if "/embed/" not in source:
                parser.sources.append(source)
    for block in re.findall(r"""<script\b[^>]*type=["']application/json["'][^>]*>(.*?)</script>""", body, re.I | re.S):
        try:
            parser.events.extend(structured_events(json.loads(block), base))
        except ValueError:
            continue
    for match in re.finditer(r"\b(?:agenda|events|eventos|partidos|matches)\s*[:=]\s*(?=[\[{])", body, re.I):
        raw = body[match.end():]
        try:
            value, _ = json.JSONDecoder().raw_decode(raw)
        except ValueError:
            # Aceptar literales JS sencillos, sin ejecutar código de la portada.
            literal = re.split(r";|</script>", raw, 1)[0].strip()
            try:
                value = ast.literal_eval(re.sub(r"([{,]\s*)(\w+)\s*:", r"\1'\2':", literal))
            except (ValueError, SyntaxError, RecursionError):
                continue
        parser.events.extend(structured_events(value, base))
    return parser


def scan_agenda(mirror, settings):
    base = mirror["final_url"]
    redirects = PublicRedirects(settings["blacklist_domains"])
    opener = build_opener(redirects)
    pending = [base]
    visited = {base}
    probes = ["/agenda", "/eventos", "/events.json", "/agenda.json"]
    events = []
    deadline = perf_counter() + 18
    while pending:
        url = pending.pop(0)
        remaining = deadline - perf_counter()
        if remaining <= 0:
            break
        try:
            redirects.validate(url)
            with opener.open(Request(url, headers={"User-Agent": UA}), timeout=min(6, remaining)) as response:
                body = response.read(1500000).decode("utf-8", errors="replace")
                page = response.geturl()
            parsed = parse_agenda(body, base if urlsplit(page).netloc != urlsplit(base).netloc else page)
            events.extend(parsed.events)
            if url != base and not parsed.events and parsed.channels:
                title = re.search(r"<(?:h1|h2|title)>([^<>]+)</", body, re.I)
                if title and len(DUEL.findall(title[1])) == 1 and len(DUEL.findall(body)) == 1:
                    teams = DUEL.split(title[1].split(":")[-1].strip())
                    events.extend((*teams, link, label) for link, label in parsed.channels)
            sources = parsed.sources
            if url == base:
                sources = sources[:5] + probes + sources[5:]
            for src in sources:
                if len(visited) >= 14:
                    break
                target = urljoin(page, src).split("#")[0]
                if target not in visited and domain_of(target, settings["blacklist_domains"]):
                    visited.add(target)
                    pending.append(target)
        except HTTPError as exc:
            exc.close()
            if exc.code != 404:
                print(f"Agenda {mirror['domain']}: HTTP {exc.code}", file=sys.stderr)
        except Exception as exc:
            print(f"Agenda {mirror['domain']}: {exc}", file=sys.stderr)
    return list(dict.fromkeys(events))


async def configure_page(page, settings):
    redirects = PublicRedirects(settings["blacklist_domains"])
    allowed = set()

    async def filter_request(route):
        req = route.request
        if req.resource_type not in {"document", "script", "fetch", "xhr", "stylesheet"} or re.search(
                r"doubleclick|googlesyndication|adservice|popads|/ads?[/.-]", req.url, re.I):
            return await route.abort()
        host = urlsplit(req.url).netloc
        if not req.url.startswith("https://"):
            return await route.abort()
        if host not in allowed:
            try:
                await asyncio.to_thread(redirects.validate, req.url)
            except (ValueError, OSError):
                return await route.abort()
            allowed.add(host)
        await route.fallback()

    await page.route("**/*", filter_request)
    await page.add_init_script("window.open = () => null")
    page.on("popup", lambda popup: asyncio.create_task(popup.close()))


async def rendered_events(page, mirror, settings):
    await configure_page(page, settings)
    await page.goto(mirror["final_url"], wait_until="domcontentloaded")
    await page.wait_for_function(r"""() => /\s(vs?\.?|versus|[-–—])\s/i.test(document.body.innerText)""", timeout=8000)
    await page.evaluate("""() => {
      document.querySelectorAll('details').forEach(el => el.open = true);
      for (const el of document.querySelectorAll(
        '#menu > li > a, .accordion-button, [aria-expanded=false], [data-toggle=collapse], .event-header, .match-header'
      )) {
        if (!el.closest('form') && (!el.href || el.getAttribute('href').startsWith('#'))) el.click();
      }
    }""")
    await page.wait_for_timeout(900)
    events = parse_agenda(await page.content(), page.url).events
    players = await page.evaluate("""() => Array.from(document.querySelectorAll(
      'iframe[src], video[src], video source[src]'
    ), el => [el.closest('li, tr, article, .event, .match, .partido')?.innerText, el.src])""")
    for title, url in players:
        if not title or not domain_of(url, settings["blacklist_domains"]):
            continue
        for line in title.splitlines():
            teams = DUEL.split(line.strip())
            if len(teams) == 2 and url.startswith("https://"):
                events.append((*teams, url, "Reproductor"))
                break
    return events


async def rendered_player(page, url, settings):
    await configure_page(page, settings)
    media = {}
    page.on("request", lambda req: media.setdefault(req.url, None)
            if ".m3u8" in req.url.lower() else None)
    response = await page.goto(url, wait_until="domcontentloaded")
    if not response or not response.ok:
        return []
    await page.wait_for_timeout(1800)
    if OFFLINE.search(await page.locator("body").inner_text()):
        return []
    for frame in page.frames:
        if frame != page.main_frame:
            media.setdefault(frame.url, None)
    return [link for link in media if link.startswith("https://")
            and domain_of(link, settings["blacklist_domains"])][:3]


async def render_agendas(agendas, settings, matches):
    try:
        from playwright.async_api import async_playwright
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()

            async def scan(mirror, events):
                page = None
                try:
                    page = await browser.new_page(service_workers="block")
                    events.extend(await asyncio.wait_for(rendered_events(page, mirror, settings), 10))
                except Exception as exc:
                    print(f"{mirror['domain']}: se conserva HTTP ({exc!r})", file=sys.stderr)
                finally:
                    if page:
                        await page.close()
            await asyncio.gather(*(scan(m, events) for m, events in agendas))
            slots = asyncio.Semaphore(3)

            async def expand(mirror, event):
                async with slots:
                    page = await browser.new_page(service_workers="block")
                    try:
                        links = await asyncio.wait_for(rendered_player(page, event[2], settings), 10)
                        return [(event[0], event[1], link, event[3]) for link in links]
                    except Exception as exc:
                        print(f"{mirror['domain']}: reproductor omitido ({exc!r})", file=sys.stderr)
                        return []
                    finally:
                        await page.close()

            targets = {o["url"] for match in matches if match["status"] == "LIVE"
                       for o in match_candidates(match, agendas)}
            jobs = []
            for mirror, events in agendas:
                selected = {}
                for event in events:
                    if event[2] in targets and ".m3u8" not in event[2].lower():
                        selected.setdefault(event[2], event)
                for event in list(selected.values())[:2]:
                    jobs.append((events, expand(mirror, event)))
            results = await asyncio.gather(*(job for _, job in jobs))
            for (events, _), extra in zip(jobs, results):
                events.extend(extra)
            await browser.close()
    except Exception as exc:
        print(f"Playwright no disponible, se conserva HTTP ({exc})", file=sys.stderr)


QUALITY = re.compile(r"\b(?:1080p|720p|HD|español|castellano|latino)\b", re.I)
OFFLINE = re.compile(r"\b(?:offline|sin señal|fuera de línea|stream unavailable|404 not found|no signal)\b", re.I)
PLAYER = re.compile(r"""<(?:iframe|video|source)\b[^>]*?\s(?:data-)?src\s*=\s*["']([^"'<>]+)|["']([^"'\s<>]+\.m3u8(?:\?[^"'\s<>]*)?)["']""", re.I)


def probe_signal(url, settings):
    redirects = PublicRedirects(settings["blacklist_domains"])
    opener = build_opener(redirects)
    start = perf_counter()
    pending = [(url, None)]
    seen = set()
    while pending and len(seen) < 9:
        target, playlist = pending.pop(0)
        if target in seen:
            continue
        seen.add(target)
        remaining = 10 - (perf_counter() - start)
        if remaining <= 0:
            break
        try:
            redirects.validate(target)
            with opener.open(Request(target, headers={"User-Agent": UA}), timeout=min(4, remaining)) as response:
                if response.status not in (200, 206):
                    continue
                page = response.geturl()
                raw = response.read(4096 if playlist else 350000)
            if len(raw) >= 564 and (raw[4:8] in (b"ftyp", b"moof", b"styp", b"mdat")
                                    or raw[0:377:188] == b"GGG"):
                return {"url": playlist or page, "verified": True,
                        "latency_ms": round(1000 * (perf_counter() - start))}
            if playlist:
                continue
            body = raw.decode("utf-8-sig", "replace").strip().replace("\\/", "/")
            if not body:
                continue
            if body.startswith("#EXTM3U"):
                if "#EXT-X-ENDLIST" in body:
                    continue
                links = [line.strip() for line in body.splitlines() if line.strip() and not line.startswith("#")]
                if "#EXT-X-STREAM-INF:" in body:
                    pending[:0] = [(urljoin(page, link), None) for link in links[:2]]
                elif "#EXTINF:" in body:
                    pending[:0] = [(urljoin(page, link), page) for link in links[-2:]]
                continue
            visible = re.sub(r"<(script|style)\b.*?</\1>|<[^>]*>", " ", body, flags=re.I | re.S)
            if OFFLINE.search(unescape(visible)):
                continue
            for pair in PLAYER.findall(body)[:6]:
                link = urljoin(page, unescape(pair[0] or pair[1]))
                if not re.search(r"doubleclick|googlesyndication|/ads?[/.-]", link, re.I):
                    pending.append((link, None))
        except HTTPError as exc:
            exc.close()
        except (OSError, ValueError, HTTPException):
            continue
    return None


def rank_options(options, checks):
    ranked = []
    seen = set()
    families = set()
    for option in options:
        check = checks.get(option["url"])
        if not check or check["url"] in seen:
            continue
        seen.add(check["url"])
        option = {**option, **check}
        tags = QUALITY.findall(option["channel_hint"])
        option["quality_hint"] = " ".join(tags) or None
        speed = max(0, 20 - option["latency_ms"] // 150)
        quality = max(({"1080p": 10, "720p": 5, "hd": 5}.get(t.lower(), 0) for t in tags), default=0)
        language = 5 if any(t.lower() in ("español", "castellano", "latino") for t in tags) else 0
        option["score"] = (40 * option["verified"] + speed + min(15, 3 * option.pop("streak"))
                           + quality + language)
        ranked.append(option)
    ranked.sort(key=lambda o: (-o["score"], o["latency_ms"]))
    for option in ranked:
        if option["family"] not in families:
            option["score"] += 10
            families.add(option["family"])
    ranked.sort(key=lambda o: -o["score"])
    return ranked[:6]


def match_candidates(match, agendas):
    options = []
    seen = set()
    if match["status"] == "FINISHED":
        return []
    for mirror, events in sorted(agendas, key=lambda entry: entry[0]["latency_ms"]):
        for home, away, url, hint in events:
            if url in seen:
                continue
            if not all(same_team(name, match[side]) or
                       same_team(name, match.get(side + "_short") or "")
                       for side, name in (("home", home), ("away", away))):
                continue
            seen.add(url)
            options.append({"family": mirror.get("family", "otros_deportes"),
                            "streak": mirror.get("ok_streak", 0),
                            "channel_hint": hint, "mirror_domain": mirror["domain"],
                            "url": url, "latency_ms": mirror["latency_ms"]})
    return options


def add_options(match, agendas, now):
    set_availability(match, match_candidates(match, agendas)[:6], now)


def set_availability(match, options, now):
    for number, option in enumerate(options, 1):
        option.update(id=f"option-{number}", label=f"Opción {number} · {option['channel_hint']}")
    status = "not_found"
    notice = "No encontrado en las señales activas actuales"
    if options:
        status = "available"
        notice = "1 opción directa encontrada" if len(options) == 1 else f"{len(options)} opciones directas encontradas"
    elif match["status"] == "UPCOMING":
        kickoff = datetime.combine(now.date(), datetime.strptime(match["time_lima"], "%H:%M").time(), LIMA)
        if kickoff - now > timedelta(minutes=30):
            status = "pending_kickoff"
            notice = "Aún no aparece en la agenda de las señales · suele habilitarse 15–30 min antes del inicio"
    elif match["status"] == "FINISHED":
        notice = "El partido ya finalizó"
    match.update(match_availability=status, match_notice=notice, options=options)


IPTV_FEEDS = (
    "https://iptv-org.github.io/iptv/countries/pe.m3u",
    "https://www.m3u.cl/lista/PE.m3u",
)


def fetch_iptv_index():
    by_id = {}
    for feed_url in IPTV_FEEDS:
        try:
            with urlopen(Request(feed_url, headers={"User-Agent": UA}), timeout=8) as response:
                text = response.read(600000).decode("utf-8", errors="replace")
        except Exception as exc:
            print(f"IPTV feed {feed_url}: {exc}", file=sys.stderr)
            continue
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            if not line.startswith("#EXTINF"):
                continue
            match = re.search(r'tvg-id="([^"]+)"', line)
            tvg_id = match.group(1).strip() if match else ""
            if not tvg_id:
                continue
            for nxt in lines[idx + 1: idx + 4]:
                nxt = nxt.strip()
                if nxt.startswith(("http://", "https://")):
                    by_id.setdefault(tvg_id, []).append(nxt)
                    break
    return by_id


def probe_hls_stream(url):
    start = perf_counter()
    try:
        with urlopen(Request(url, headers={"User-Agent": UA}), timeout=5) as response:
            final_url = response.geturl()
            body = response.read(65536).decode("utf-8", errors="replace")
            if response.status != 200 or "#EXTM3U" not in body:
                return None
        lines = [line.strip() for line in body.splitlines() if line.strip() and not line.startswith("#")]
        if not lines:
            return None
        if "#EXT-X-STREAM-INF" in body:
            variant_url = urljoin(final_url, lines[0])
            with urlopen(Request(variant_url, headers={"User-Agent": UA}), timeout=5) as response:
                final_url = response.geturl()
                body = response.read(65536).decode("utf-8", errors="replace")
                if response.status != 200 or "#EXTM3U" not in body:
                    return None
            lines = [line.strip() for line in body.splitlines() if line.strip() and not line.startswith("#")]
            if not lines:
                return None
        seg_url = urljoin(final_url, lines[-1])
        seg_req = Request(seg_url, headers={"User-Agent": UA, "Range": "bytes=0-4095"})
        with urlopen(seg_req, timeout=5) as seg_resp:
            chunk = seg_resp.read(4096)
            if seg_resp.status not in (200, 206) or not chunk:
                return None
        return round((perf_counter() - start) * 1000)
    except Exception:
        return None


def probe_tv_channel(channel, discovered):
    candidates = []
    for key in ("urls",):
        for u in channel.get(key) or []:
            u = (u or "").strip()
            if u and u not in candidates:
                candidates.append(u)
    custom_url = (channel.get("stream_url") or "").strip()
    if custom_url and custom_url not in candidates:
        candidates.insert(0, custom_url)
    for tvg_id in channel.get("tvg_ids") or []:
        for u in discovered.get(tvg_id, []):
            if u not in candidates:
                candidates.append(u)
    if not candidates:
        candidates.append(
            "https://redirector.rudo.video/hls-video/567ffde3fa319fadf3419efda25619456231dfea/"
            f"{channel['id']}/{channel['id']}.smil/playlist.m3u8"
        )

    working = []
    for url in candidates[:4]:
        latency = probe_hls_stream(url)
        if latency is not None:
            working.append((not url.startswith("https://"), latency, url))
    if not working:
        print(f"TV {channel['id']}: sin señales activas", file=sys.stderr)
        return None
    working.sort()
    best_url = working[0][2]
    backups = [item[2] for item in working[1:3]]
    is_rudo = "redirector.rudo.video" in best_url and f"/{channel['id']}/" in best_url
    return {
        "id": channel["id"],
        "name": channel["name"],
        "category": channel.get("category") or "NACIONAL",
        "quality": channel.get("quality") or "1080p",
        "color": channel.get("color") or "#818cf8",
        "logo": channel.get("logo") or "",
        "latency_ms": working[0][1],
        "player_url": f"tv.html?ch={channel['id']}" if is_rudo else best_url,
        "stream_url": best_url,
        "backup_urls": backups,
    }


def resolve_tv_channels(channels):
    if not channels:
        return []
    discovered = fetch_iptv_index()
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda c: probe_tv_channel(c, discovered), channels))
    online = [item for item in results if item]
    if online:
        return online
    fallback = []
    for channel in channels:
        urls = [u for u in (channel.get("urls") or []) if u]
        stream_url = (channel.get("stream_url") or (urls[0] if urls else "")).strip() or (
            "https://redirector.rudo.video/hls-video/567ffde3fa319fadf3419efda25619456231dfea/"
            f"{channel['id']}/{channel['id']}.smil/playlist.m3u8"
        )
        fallback.append({
            "id": channel["id"],
            "name": channel["name"],
            "category": channel.get("category") or "NACIONAL",
            "quality": channel.get("quality") or "1080p",
            "color": channel.get("color") or "#818cf8",
            "logo": channel.get("logo") or "",
            "player_url": f"tv.html?ch={channel['id']}",
            "stream_url": stream_url,
            "backup_urls": urls[1:3],
        })
    return fallback


def main(browser=False):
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
    prepare_matches(matches, config.get("featured_clubs", []))
    online = [m for m in mirrors if m["status"] == "online"]
    leaders = {}
    for mirror in online:
        leaders.setdefault(mirror["family"], mirror)
    top = (list(leaders.values()) + [m for m in online if m not in leaders.values()])[:12]
    with ThreadPoolExecutor(max_workers=4) as pool:
        agendas = list(zip(top, pool.map(lambda m: scan_agenda(m, settings), top)))
    if browser and top:
        asyncio.run(render_agendas(agendas[:6], settings, matches))
    groups = [match_candidates(m, agendas) for m in matches]
    urls = list(dict.fromkeys(o["url"] for batch in zip_longest(*groups) for o in batch if o))[:48]
    print(f"Agenda: {sum(len(events) for _, events in agendas)} enlaces, {len(urls)} candidatos únicos")
    with ThreadPoolExecutor(max_workers=4) as pool:
        checks = dict(zip(urls, pool.map(lambda u: probe_signal(u, settings), urls)))
    now = datetime.now(LIMA)
    for match, group in zip(matches, groups):
        set_availability(match, rank_options(group, checks), now)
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
        "tv_channels": resolve_tv_channels(config["tv_channels"]),
    }
    OUTPUT.parent.mkdir(exist_ok=True)
    updated = update_memory(memory, online, data["generated_at_iso"])
    memory_path.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    OUTPUT.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{data['generated_at_lima']} Lima | {len(matches)} partidos | {len(online)}/{len(mirrors)} online")


if __name__ == "__main__":
    main(browser="--browser" in sys.argv)

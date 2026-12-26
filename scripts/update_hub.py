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
from html import unescape
from html.parser import HTMLParser
from ipaddress import ip_address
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
                                 event_id=str(event["id"]), clock=event["status"].get("displayClock"))
                    seen.add(event["id"])
                    matches.append(match)
            except (KeyError, ValueError, IndexError, TypeError, AttributeError) as exc:
                print(f"{slug}: evento omitido ({exc})", file=sys.stderr)
    print(f"{slug}: {len(matches)}")
    return matches


ALIASES = {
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
        count = sum(normalize_team(match[side]) in clubs for side in ("home", "away"))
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
            teams = DUEL.split(title)
            if len(teams) == 2:
                for url, label in links:
                    hint = CHANNEL.search(label)
                    self.events.append((*teams, url, hint.group().strip().upper() if hint else "Señal directa"))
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
        channels = channels.get("data", [])
    for item in channels or []:
        if isinstance(item, str):
            item = {"url": item}
        if not isinstance(item, dict):
            continue
        item = item.get("attributes") or item
        href = item.get("embed_iframe") or item.get("url") or item.get("href") or item.get("link")
        url = direct_url(base, href) if isinstance(href, str) else None
        if url and not urlsplit(url).path.endswith((".json", ".js")):
            name = item.get("embed_name") or item.get("channel") or item.get("canal") or item.get("label")
            yield str(home), str(away), url, str(name or item.get("name") or "Señal directa")[:60]


def parse_agenda(body, base):
    parser = Agenda(base)
    body = body.replace("\\/", "/")
    if body.lstrip().startswith(("[", "{")):
        parser.events.extend(structured_events(json.loads(body), base))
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
    for match in re.finditer(r"\b(?:agenda|events|eventos|partidos|matches)\s*[:=]\s*(?=\[)", body, re.I):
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
            for src in parsed.sources:
                if len(visited) >= 9:
                    break
                target = urljoin(page, src).split("#")[0]
                if target not in visited and domain_of(target, settings["blacklist_domains"]):
                    visited.add(target)
                    pending.append(target)
        except Exception as exc:
            print(f"Agenda {mirror['domain']}: {exc}", file=sys.stderr)
    return list(dict.fromkeys(events))


async def rendered_events(page, mirror, settings):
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
    return parse_agenda(await page.content(), page.url).events


async def render_agendas(agendas, settings):
    try:
        from playwright.async_api import async_playwright
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            for mirror, events in agendas:
                page = None
                try:
                    page = await browser.new_page(service_workers="block")
                    events.extend(await asyncio.wait_for(rendered_events(page, mirror, settings), 12))
                except Exception as exc:
                    print(f"{mirror['domain']}: se conserva HTTP ({exc!r})", file=sys.stderr)
                finally:
                    if page:
                        await page.close()
            await browser.close()
    except Exception as exc:
        print(f"Playwright no disponible, se conserva HTTP ({exc})", file=sys.stderr)


def add_options(match, agendas, now):
    options = []
    seen = set()
    for mirror, events in sorted(agendas, key=lambda entry: entry[0]["latency_ms"]):
        for home, away, url, hint in events:
            if len(options) == 6 or url in seen:
                continue
            if not all(same_team(name, match[side]) or
                       same_team(name, match.get(side + "_short") or "")
                       for side, name in (("home", home), ("away", away))):
                continue
            seen.add(url)
            number = len(options) + 1
            options.append({"id": f"option-{number}", "label": f"Opción {number} · {hint}",
                            "channel_hint": hint, "mirror_domain": mirror["domain"],
                            "url": url, "latency_ms": mirror["latency_ms"]})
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
    top = online[:4]
    with ThreadPoolExecutor(max_workers=4) as pool:
        agendas = list(zip(top, pool.map(lambda m: scan_agenda(m, settings), top)))
    if browser and top:
        asyncio.run(render_agendas(agendas[:3], settings))
    now = datetime.now(LIMA)
    for match in matches:
        add_options(match, agendas, now)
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
        "tv_channels": [
            {**channel, "quality": "1080p", "player_url": f"tv.html?ch={channel['id']}",
             "stream_url": "https://redirector.rudo.video/hls-video/567ffde3fa319fadf3419efda25619456231dfea/"
                           f"{channel['id']}/{channel['id']}.smil/playlist.m3u8"}
            for channel in config["tv_channels"]
        ],
    }
    OUTPUT.parent.mkdir(exist_ok=True)
    updated = update_memory(memory, online, data["generated_at_iso"])
    memory_path.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    OUTPUT.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{data['generated_at_lima']} Lima | {len(matches)} partidos | {len(online)}/{len(mirrors)} online")


if __name__ == "__main__":
    main(browser="--browser" in sys.argv)

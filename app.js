/* ==========================================================================
   GLISH Sports — Broadcast TV Hub Controller (100% D-Pad, Mali-470 Safe)
   - Dual-layer club-color hero crossfade with 120ms debounce
   - 3 distinct archetypes: Match Posters, Top-6 Signals + Rescue, News Peru
   - Transform & opacity only (zero layout reflow)
   ========================================================================== */

(function () {
  "use strict";

  const STAGE_W = 1920;
  const STAGE_H = 1080;
  const SAFE_X = 72;
  const EDGE_BUMP_PX = 8;
  const HERO_DEBOUNCE_MS = 120;
  const MAX_SIGNALS = 6;

  const ORIGIN_LABELS = {
    discovered: "Auto",
    memory: "Memoria",
    manual: "Fijada"
  };

  const NEWS_THEMES = {
    "rpp noticias": {
      bg: "linear-gradient(135deg, #2B2205 0%, #594407 100%)",
      accent: "#FFCC00",
      mark: "RPP",
      channel: "rpptv",
      subtitle: "RPP TV · Señal directa"
    },
    "latina tv": {
      bg: "linear-gradient(135deg, #181438 0%, #4648A7 100%)",
      accent: "#A5B4FC",
      mark: "LAT",
      channel: "latina",
      subtitle: "Latina · Señal general"
    },
    "latina noticias": {
      bg: "linear-gradient(135deg, #1E0E30 0%, #4A1C7A 100%)",
      accent: "#C084FC",
      mark: "LAT",
      channel: "latinanoticias",
      subtitle: "Noticias · 24 horas"
    },
    "exitosa": {
      bg: "linear-gradient(135deg, #2D090C 0%, #6E1319 100%)",
      accent: "#F87171",
      mark: "EXI",
      subtitle: "YouTube Live · Perú"
    },
    "tv perú": {
      bg: "linear-gradient(135deg, #280B0C 0%, #5E1418 100%)",
      accent: "#FCA5A5",
      mark: "TVP",
      subtitle: "YouTube Live · Señal nacional"
    }
  };

  const state = {
    data: null,
    filter: "all", // 'all' | 'live' | 'signals' | 'news'
    isLoading: false,
    focusedRow: 1, // Start on Hero primary CTA
    focusedCol: 0,
    rowMemory: { 0: 0, 1: 0, 2: 0, 3: 0, 4: 0 },
    railOffsets: { matches: 0, signals: 0, news: 0 },
    activeBgLayer: "a",
    activeHeroKey: "",
    heroDebounceTimer: null,
    toastTimer: null,
    bumpTimers: {}
  };

  // DOM References
  const stageEl = document.getElementById("stage");
  const heroBgA = document.getElementById("hero-bg-a");
  const heroBgB = document.getElementById("hero-bg-b");
  const contentFlowEl = document.getElementById("content-flow");

  const freshnessDotEl = document.getElementById("freshness-dot");
  const freshnessTextEl = document.getElementById("freshness-text");
  const limaClockEl = document.getElementById("lima-clock");
  const reloadBtnEl = document.getElementById("reload-btn");
  const errorBannerEl = document.getElementById("error-banner");
  const errorTitleEl = document.getElementById("error-banner-title");
  const errorDetailEl = document.getElementById("error-banner-detail");

  const heroSectionEl = document.getElementById("hero-section");
  const heroCopyEl = document.getElementById("hero-copy");
  const heroDuelEl = document.getElementById("hero-duel");
  const heroStatusEl = document.getElementById("hero-status");
  const heroLeagueEl = document.getElementById("hero-league");
  const heroVenueSepEl = document.getElementById("hero-venue-sep");
  const heroVenueEl = document.getElementById("hero-venue");
  const heroTitleEl = document.getElementById("hero-title");
  const heroSubtitleEl = document.getElementById("hero-subtitle");
  const heroPrimaryBtn = document.getElementById("hero-cta-primary");
  const heroPrimaryLabel = document.getElementById("hero-cta-primary-label");
  const heroSecondaryBtn = document.getElementById("hero-cta-secondary");
  const heroSecondaryLabel = document.getElementById("hero-cta-secondary-label");

  const heroHomeCrestWrap = document.getElementById("hero-home-crest-wrap");
  const heroAwayCrestWrap = document.getElementById("hero-away-crest-wrap");
  const heroHomeShortEl = document.getElementById("hero-home-short");
  const heroAwayShortEl = document.getElementById("hero-away-short");
  const heroDuelCenterMain = document.getElementById("hero-duel-center-main");
  const heroDuelCenterSub = document.getElementById("hero-duel-center-sub");

  const signalsSummaryEl = document.getElementById("signals-summary");
  const railSections = {
    matches: document.getElementById("rail-matches"),
    signals: document.getElementById("rail-signals"),
    news: document.getElementById("rail-news")
  };
  const railTracks = {
    matches: document.getElementById("track-matches"),
    signals: document.getElementById("track-signals"),
    news: document.getElementById("track-news")
  };
  const statusToastEl = document.getElementById("status-toast");
  const navTabs = Array.from(document.querySelectorAll(".nav-tab"));

  /* ========================================================================
     1. 1920x1080 Responsive Stage Scaling
     ======================================================================== */
  function updateStageScale() {
    const scale = Math.min(window.innerWidth / STAGE_W, window.innerHeight / STAGE_H);
    stageEl.style.transform = `translate3d(-50%, -50%, 0) scale(${scale})`;
  }

  window.addEventListener("resize", updateStageScale);
  updateStageScale();

  /* ========================================================================
     2. Color Utilities (Safe Club Colors for Broadcast Dark Surfaces)
     ======================================================================== */
  function hexToRgb(hex) {
    if (!hex || typeof hex !== "string") return null;
    const clean = hex.trim().replace(/^#/, "");
    if (!/^[0-9a-fA-F]{6}$/.test(clean)) return null;
    return {
      r: parseInt(clean.slice(0, 2), 16),
      g: parseInt(clean.slice(2, 4), 16),
      b: parseInt(clean.slice(4, 6), 16)
    };
  }

  function safeClubRgba(hex, alpha, fallbackHex) {
    const rgb = hexToRgb(hex) || hexToRgb(fallbackHex) || { r: 34, g: 197, b: 94 };
    const lum = (0.299 * rgb.r + 0.587 * rgb.g + 0.114 * rgb.b) / 255;

    // Pure white clubs (Leeds, Fulham, Spurs) -> luminous stadium floodlight silver
    if (lum > 0.86) {
      return `rgba(186, 198, 216, ${(alpha * 0.62).toFixed(2)})`;
    }
    // Pure black clubs (Newcastle) -> broadcast steel slate
    if (lum < 0.08) {
      return `rgba(82, 98, 120, ${(alpha * 0.95).toFixed(2)})`;
    }
    // Deep dark club colors (e.g., Aston Villa claret #660e36) -> lift gently for broadcast vibrancy
    if (lum < 0.22) {
      const r = Math.min(255, Math.round(rgb.r * 1.45 + 18));
      const g = Math.min(255, Math.round(rgb.g * 1.45 + 12));
      const b = Math.min(255, Math.round(rgb.b * 1.45 + 18));
      return `rgba(${r}, ${g}, ${b}, ${alpha})`;
    }
    return `rgba(${rgb.r}, ${rgb.g}, ${rgb.b}, ${alpha})`;
  }

  function teamInitials(name) {
    if (!name) return "FC";
    const words = name.trim().split(/\s+/).filter(Boolean);
    if (words.length === 1) return words[0].slice(0, 3).toUpperCase();
    return (words[0][0] + words[1][0]).toUpperCase();
  }

  function createCrestElement(logoUrl, teamName, colorHex, isHero) {
    const fallbackBg = safeClubRgba(colorHex, 0.52, "#334155");
    if (!logoUrl) {
      const fb = document.createElement("div");
      fb.className = isHero ? "duel-crest-fallback" : "poster-crest-fallback";
      fb.style.backgroundColor = fallbackBg;
      fb.textContent = teamInitials(teamName);
      return fb;
    }

    const img = document.createElement("img");
    img.className = isHero ? "duel-crest-img" : "poster-crest-img";
    img.src = logoUrl;
    img.alt = teamName || "";
    img.decoding = "async";
    img.loading = isHero ? "eager" : "lazy";
    img.onerror = () => {
      const fb = document.createElement("div");
      fb.className = isHero ? "duel-crest-fallback" : "poster-crest-fallback";
      fb.style.backgroundColor = fallbackBg;
      fb.textContent = teamInitials(teamName);
      img.replaceWith(fb);
    };
    return img;
  }

  /* ========================================================================
     3. Clock, Freshness & Helpers
     ======================================================================== */
  function updateLimaClock() {
    try {
      const formatted = new Intl.DateTimeFormat("es-PE", {
        timeZone: "America/Lima",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false
      }).format(new Date());
      limaClockEl.textContent = `${formatted} LIMA`;
    } catch (_) {
      const now = new Date();
      limaClockEl.textContent =
        `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")} LIMA`;
    }
  }

  function updateFreshness() {
    if (!state.data || !state.data.generated_at_iso) {
      freshnessDotEl.className = "status-dot is-warn";
      freshnessTextEl.textContent = "Sin sincronizar";
      return;
    }

    const genMs = Date.parse(state.data.generated_at_iso);
    if (Number.isNaN(genMs)) {
      freshnessDotEl.className = "status-dot is-online";
      freshnessTextEl.textContent = "Actualizado";
      return;
    }

    const diffMin = Math.max(0, Math.floor((Date.now() - genMs) / 60000));
    if (diffMin < 1) {
      freshnessTextEl.textContent = "Actualizado ahora";
      freshnessDotEl.className = "status-dot is-online";
    } else if (diffMin < 60) {
      freshnessTextEl.textContent = `Actualizado hace ${diffMin} min`;
      freshnessDotEl.className = diffMin <= 30 ? "status-dot is-online" : "status-dot is-warn";
    } else {
      freshnessTextEl.textContent = `Actualizado hace ${Math.floor(diffMin / 60)} h`;
      freshnessDotEl.className = "status-dot is-warn";
    }
  }

  function showToast(msg) {
    if (!msg) return;
    statusToastEl.textContent = msg;
    statusToastEl.classList.add("is-visible");
    if (state.toastTimer) clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => statusToastEl.classList.remove("is-visible"), 2200);
  }

  function getBestMirror() {
    if (!state.data) return null;
    if (state.data.best_mirror && state.data.best_mirror.status === "online") {
      return state.data.best_mirror;
    }
    const list = Array.isArray(state.data.mirrors) ? state.data.mirrors : [];
    return list.find((m) => m && m.status === "online") || null;
  }

  function getFallbackSearch() {
    if (state.data && state.data.fallback_search && state.data.fallback_search.url) {
      return state.data.fallback_search;
    }
    return {
      label: "Búsqueda rápida",
      url: "https://html.duckduckgo.com/html/?q=futbol+libre+en+vivo"
    };
  }

  function isMatchLive(match) {
    if (!match || !match.status) return false;
    const s = String(match.status).toUpperCase();
    return s === "LIVE" || s === "IN_PLAY" || s === "HALFTIME" || s === "HT";
  }

  function hasScore(match) {
    return match &&
      match.home_score !== null && match.home_score !== undefined &&
      match.away_score !== null && match.away_score !== undefined;
  }

  function getDefaultFeaturedMatch() {
    const matches = (state.data && Array.isArray(state.data.matches)) ? state.data.matches : [];
    return matches.find(isMatchLive) ||
           matches.find((m) => String(m.status || "").toUpperCase() === "UPCOMING") ||
           matches[0] ||
           null;
  }

  function openSignal(url, title, options, label) {
    const native = window.GlishNative;
    if (native && typeof native.sniffAndPlay === "function") {
      native.sniffAndPlay(url, title, JSON.stringify(options));
      return;
    }
    openExternalUrl(url, label || title);
  }

  function openExternalUrl(url, label) {
    if (!url) {
      showToast("Enlace no disponible");
      return;
    }
    showToast(`Abriendo ${label || "señal"}…`);
    setTimeout(() => {
      window.location.assign(url);
    }, 90);
  }

  /* ========================================================================
     4. Data Fetch (No-Cache + file:// Fallback)
     ======================================================================== */
  function demoMatches() {
    function options(count) {
      return Array.from({ length: count }, (_, i) => ({
        id: `option-${i + 1}`, label: `Opción ${i + 1} · Demo`,
        url: `https://example.com/demo/${i + 1}`, mirror_domain: "example.com", latency_ms: 80 + i * 30
      }));
    }
    return [
      { home: "Real Madrid", away: "Barcelona", league: "LaLiga", status: "LIVE", venue: "Santiago Bernabéu",
        home_score: 2, away_score: 1, home_color: "#4664AB", away_color: "#A50044",
        is_featured: true, featured_tier: "marquee", options: options(3) },
      { home: "Manchester City", away: "Arsenal", league: "Premier League", status: "UPCOMING",
        time_lima: "15:00", home_color: "#6CABDD", away_color: "#EF0107",
        is_featured: true, featured_tier: "marquee", options: options(2) }
    ];
  }

  async function loadLiveStatus(isManualReload) {
    if (state.isLoading) return;
    state.isLoading = true;
    reloadBtnEl.classList.add("is-loading");

    try {
      const res = await fetch(`data/live_status.json?t=${Date.now()}`, { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      state.data = await res.json();
      if (new URLSearchParams(window.location.search).get("demo") === "1") {
        state.data.matches = demoMatches().concat(state.data.matches || []);
      }
      errorBannerEl.classList.add("is-hidden");
      state.activeHeroKey = "";
      renderAll();
      updateFreshness();
      if (isManualReload) showToast("Señales y agenda actualizadas");
    } catch (err) {
      errorBannerEl.classList.remove("is-hidden");
      if (window.location.protocol === "file:") {
        errorTitleEl.textContent = "Modo archivo local (file://) bloqueado por CORS";
        errorDetailEl.textContent = "Abre la app en http://localhost:8080 para cargar data/live_status.json.";
      } else {
        errorTitleEl.textContent = "Error al cargar data/live_status.json";
        errorDetailEl.textContent = `Detalle: ${err.message}. Pulsa R o Recargar para reintentar.`;
      }
      if (!state.data) {
        state.data = {
          generated_at_iso: null,
          best_mirror: null,
          mirrors: [],
          matches: [],
          news_pe: ["RPP Noticias", "Latina TV", "Latina Noticias"].map(label => ({ label })),
          fallback_search: getFallbackSearch()
        };
        renderAll();
      }
      updateFreshness();
    } finally {
      state.isLoading = false;
      reloadBtnEl.classList.remove("is-loading");
    }
  }

  /* ========================================================================
     5. Hero Dual-Layer Backdrop + Editorial Duel Renderer (120ms Debounce)
     ======================================================================== */
  function crossfadeHeroBackground(homeColor, awayColor) {
    const leftGlow = safeClubRgba(homeColor, 0.56, "#1D4ED8");
    const rightGlow = safeClubRgba(awayColor, 0.58, "#22C55E");
    const gradient =
      `radial-gradient(920px 600px at 54% 12%, ${leftGlow} 0%, rgba(11, 13, 18, 0) 68%), ` +
      `radial-gradient(880px 600px at 90% 18%, ${rightGlow} 0%, rgba(11, 13, 18, 0) 68%)`;

    const nextLayer = state.activeBgLayer === "a" ? heroBgB : heroBgA;
    const prevLayer = state.activeBgLayer === "a" ? heroBgA : heroBgB;
    nextLayer.style.background = gradient;
    nextLayer.classList.add("is-visible");
    prevLayer.classList.remove("is-visible");
    state.activeBgLayer = state.activeBgLayer === "a" ? "b" : "a";
  }

  function renderHeroContent(match, animateSwap) {
    const bestMirror = getBestMirror();
    const fallback = getFallbackSearch();
    const key = match
      ? `m:${match.home}:${match.away}:${match.status}:${bestMirror ? bestMirror.id : "none"}`
      : `nomatch:${bestMirror ? bestMirror.id : "none"}`;

    if (key === state.activeHeroKey) return;
    state.activeHeroKey = key;

    const applyUpdate = () => {
      if (match) {
        const live = isMatchLive(match);
        const scored = hasScore(match);

        heroStatusEl.className = `hero-status-chip ${live ? "is-live" : "is-upcoming"}`;
        heroStatusEl.textContent = live ? "● EN VIVO" : `${match.time_lima || "--:--"} LIMA`;
        heroLeagueEl.textContent = match.league || "Fútbol en Vivo";

        if (match.venue) {
          heroVenueSepEl.classList.remove("is-hidden");
          heroVenueEl.classList.remove("is-hidden");
          heroVenueEl.textContent = match.venue;
        } else {
          heroVenueSepEl.classList.add("is-hidden");
          heroVenueEl.classList.add("is-hidden");
        }

        heroTitleEl.textContent = scored
          ? `${match.home_short || match.home} ${match.home_score} – ${match.away_score} ${match.away_short || match.away}`
          : `${match.home} vs ${match.away}`;

        heroSubtitleEl.textContent = availability(match);

        // Editorial large-format crest duel
        heroDuelEl.classList.remove("is-hidden");
        heroHomeCrestWrap.innerHTML = "";
        heroAwayCrestWrap.innerHTML = "";
        heroHomeCrestWrap.appendChild(
          createCrestElement(match.home_logo, match.home, match.home_color, true)
        );
        heroAwayCrestWrap.appendChild(
          createCrestElement(match.away_logo, match.away, match.away_color, true)
        );
        heroHomeShortEl.textContent = match.home_short || match.home;
        heroAwayShortEl.textContent = match.away_short || match.away;

        if (scored) {
          heroDuelCenterMain.className = "duel-score";
          heroDuelCenterMain.textContent = `${match.home_score} – ${match.away_score}`;
          heroDuelCenterSub.textContent = live ? "EN VIVO" : "FINAL";
        } else {
          heroDuelCenterMain.className = "duel-vs";
          heroDuelCenterMain.textContent = "VS";
          heroDuelCenterSub.textContent = `${match.time_lima || "--:--"} LIMA`;
        }

        crossfadeHeroBackground(match.home_color, match.away_color);
      } else {
        heroDuelEl.classList.add("is-hidden");
        heroVenueSepEl.classList.add("is-hidden");
        heroVenueEl.classList.add("is-hidden");

        if (bestMirror) {
          heroStatusEl.className = "hero-status-chip is-upcoming";
          heroStatusEl.textContent = "SEÑAL VERIFICADA";
          heroLeagueEl.textContent = `${bestMirror.latency_ms} ms · ${bestMirror.domain || bestMirror.name}`;
          heroTitleEl.textContent = "Señal #1 lista para ver";
          heroSubtitleEl.textContent = "Sin partidos destacados en agenda · Acceso directo al mejor espejo";
          crossfadeHeroBackground("#16A34A", "#0EA5E9");
        } else {
          heroStatusEl.className = "hero-status-chip is-rescue";
          heroStatusEl.textContent = "MODO RESCATE";
          heroLeagueEl.textContent = "0 señales activas";
          heroTitleEl.textContent = "Buscar señal en 1 clic";
          heroSubtitleEl.textContent = "Ningún espejo respondió ahora · Abre búsqueda directa o recarga con R";
          crossfadeHeroBackground("#D97706", "#B45309");
        }
      }

      // Primary & Secondary Hero Buttons
      matchTriggers.delete(heroPrimaryBtn);
      if (match) {
        heroPrimaryBtn.classList.remove("is-rescue");
        heroPrimaryLabel.textContent = "Ver opciones";
        heroPrimaryBtn.dataset.action = "match";
        delete heroPrimaryBtn.dataset.url;
        matchTriggers.set(heroPrimaryBtn, match);
      } else if (bestMirror) {
        heroPrimaryBtn.classList.remove("is-rescue");
        heroPrimaryLabel.textContent = "Ver en Señal #1";
        heroPrimaryBtn.dataset.action = "mirror";
        heroPrimaryBtn.dataset.url = bestMirror.final_url || bestMirror.url || "";
        heroPrimaryBtn.dataset.label = bestMirror.domain || bestMirror.name || "Señal #1";
      } else {
        heroPrimaryBtn.classList.add("is-rescue");
        heroPrimaryLabel.textContent = "Buscar señal en 1 clic";
        heroPrimaryBtn.dataset.action = "open-url";
        heroPrimaryBtn.dataset.url = fallback.url;
        heroPrimaryBtn.dataset.label = fallback.label || "Búsqueda rápida";
      }

      heroSecondaryLabel.textContent = "Búsqueda rápida";
      heroSecondaryBtn.dataset.action = "open-url";
      heroSecondaryBtn.dataset.url = fallback.url;
      heroSecondaryBtn.dataset.label = fallback.label || "Búsqueda rápida";
    };

    if (!animateSwap) {
      applyUpdate();
      return;
    }

    heroCopyEl.classList.add("is-swapping");
    heroDuelEl.classList.add("is-swapping");
    setTimeout(() => {
      applyUpdate();
      heroCopyEl.classList.remove("is-swapping");
      heroDuelEl.classList.remove("is-swapping");
    }, 95);
  }

  function scheduleHeroMatchUpdate(match) {
    if (state.heroDebounceTimer) clearTimeout(state.heroDebounceTimer);
    state.heroDebounceTimer = setTimeout(() => {
      renderHeroContent(match, true);
    }, HERO_DEBOUNCE_MS);
  }

  /* ========================================================================
     6. Render 3 Distinct Broadcast Archetypes
     ======================================================================== */
  function renderMatchesRail() {
    const track = railTracks.matches;
    track.innerHTML = "";
    const allMatches = (state.data && Array.isArray(state.data.matches)) ? state.data.matches : [];
    const list = state.filter === "live" ? allMatches.filter(isMatchLive) : allMatches;
    const bestMirror = getBestMirror();
    const fallback = getFallbackSearch();

    if (list.length === 0) {
      const card = document.createElement("button");
      card.type = "button";
      card.className = "tv-card empty-poster";
      card.dataset.row = "2";
      card.dataset.action = bestMirror ? "mirror" : "open-url";
      card.dataset.url = bestMirror ? (bestMirror.final_url || bestMirror.url) : fallback.url;
      card.dataset.label = bestMirror ? bestMirror.domain : "Búsqueda rápida";

      const title = document.createElement("div");
      title.className = "empty-poster-title";
      title.textContent = state.filter === "live"
        ? "Sin partidos en vivo en este instante"
        : "No hay partidos programados hoy";

      const sub = document.createElement("div");
      sub.className = "empty-poster-sub";
      sub.textContent = bestMirror
        ? `Pulsa Enter para ir directo a Señal #1 (${bestMirror.domain}) o pulsa Escape para ver todo.`
        : "Pulsa Enter para abrir Búsqueda rápida en 1 clic.";

      card.appendChild(title);
      card.appendChild(sub);
      track.appendChild(card);
      return;
    }

    list.forEach((match, idx) => {
      const live = isMatchLive(match);
      const finished = String(match.status || "").toUpperCase() === "FINISHED";
      const scored = hasScore(match);

      const card = document.createElement("button");
      card.type = "button";
      card.className = "tv-card match-poster";
      card.dataset.row = "2";
      card.dataset.matchIndex = String(idx);
      card.dataset.action = "match";
      matchTriggers.set(card, match);
      card.dataset.label = `${match.home_short || match.home} vs ${match.away_short || match.away}`;

      // Split club-color background (left home_color / right away_color)
      const bg = document.createElement("div");
      bg.className = "match-poster-bg";
      const cHome = safeClubRgba(match.home_color, 0.42, "#1E3A8A");
      const cAway = safeClubRgba(match.away_color, 0.42, "#065F46");
      bg.style.background = `linear-gradient(112deg, ${cHome} 0%, ${cHome} 44%, ${cAway} 56%, ${cAway} 100%)`;

      const veil = document.createElement("div");
      veil.className = "match-poster-veil";

      const top = document.createElement("div");
      top.className = "poster-top";
      const league = document.createElement("span");
      league.className = "poster-league";
      league.textContent = match.league || "Fútbol";

      const badge = document.createElement("span");
      badge.className = `poster-badge ${live ? "is-live" : finished ? "is-finished" : "is-upcoming"}`;
      badge.textContent = live ? "● EN VIVO" : finished ? "FINAL" : (match.time_lima || "--:--");
      top.appendChild(league);
      if (match.is_featured === true) {
        top.appendChild(document.getElementById("featured-star").content.cloneNode(true));
      }
      top.appendChild(badge);

      const crests = document.createElement("div");
      crests.className = "poster-crests";
      const homePlate = document.createElement("div");
      homePlate.className = "poster-crest-plate";
      homePlate.appendChild(createCrestElement(match.home_logo, match.home, match.home_color, false));
      crests.appendChild(homePlate);

      const mid = document.createElement("span");
      mid.className = scored ? "poster-score" : "poster-vs";
      mid.textContent = scored ? `${match.home_score}–${match.away_score}` : "VS";
      crests.appendChild(mid);

      const awayPlate = document.createElement("div");
      awayPlate.className = "poster-crest-plate";
      awayPlate.appendChild(createCrestElement(match.away_logo, match.away, match.away_color, false));
      crests.appendChild(awayPlate);

      const bottom = document.createElement("div");
      bottom.className = "poster-bottom";
      const matchup = document.createElement("div");
      matchup.className = "poster-matchup";
      matchup.textContent = `${match.home_short || match.home} vs ${match.away_short || match.away}`;
      const venue = document.createElement("div");
      venue.className = "poster-venue";
      const indicator = document.createElement("strong");
      indicator.textContent = availability(match);
      venue.append(indicator, " · " + (match.venue || `${match.time_lima || "--:--"} Hora Lima`));
      bottom.appendChild(matchup);
      bottom.appendChild(venue);

      card.appendChild(bg);
      card.appendChild(veil);
      card.appendChild(top);
      card.appendChild(crests);
      card.appendChild(bottom);
      track.appendChild(card);
    });
  }

  function renderSignalsRail() {
    const track = railTracks.signals;
    track.innerHTML = "";
    const allMirrors = (state.data && Array.isArray(state.data.mirrors)) ? state.data.mirrors : [];
    const onlineCount = allMirrors.filter((m) => m && m.status === "online").length;
    const topSignals = allMirrors.slice(0, MAX_SIGNALS);
    const fallback = getFallbackSearch();

    signalsSummaryEl.textContent = `${onlineCount} activas · Top ${topSignals.length} + Rescate`;

    topSignals.forEach((mirror, idx) => {
      const isOnline = mirror.status === "online";
      const card = document.createElement("button");
      card.type = "button";
      card.className = `tv-card signal-tile${isOnline ? "" : " is-offline"}`;
      card.dataset.row = "3";
      card.dataset.action = "mirror";
      card.dataset.url = mirror.final_url || mirror.url || "";
      card.dataset.label = mirror.domain || mirror.name || `Señal #${idx + 1}`;

      const top = document.createElement("div");
      top.className = "signal-top";

      const latency = document.createElement("span");
      latency.className = "signal-latency";
      const dot = document.createElement("span");
      dot.className = `status-dot ${isOnline ? "is-online" : ""}`;
      latency.appendChild(dot);
      latency.appendChild(
        document.createTextNode(isOnline ? `${mirror.latency_ms} ms` : "CAÍDA")
      );

      const origin = document.createElement("span");
      origin.className = "signal-origin";
      origin.textContent = ORIGIN_LABELS[mirror.origin] || "Auto";

      top.appendChild(latency);
      top.appendChild(origin);

      const domain = document.createElement("div");
      domain.className = "signal-domain";
      domain.textContent = mirror.domain || mirror.name || "Señal";

      const footer = document.createElement("div");
      footer.className = "signal-footer";
      const rank = document.createElement("span");
      rank.className = "signal-rank";
      rank.textContent = idx === 0 && isOnline ? "Señal #1 · Principal" : `Señal #${idx + 1}`;
      const streak = document.createElement("span");
      const okStreak = Number(mirror.ok_streak) || 0;
      streak.textContent = okStreak > 0 ? `Racha ×${okStreak}` : "Sin racha";

      footer.appendChild(rank);
      footer.appendChild(streak);

      card.appendChild(top);
      card.appendChild(domain);
      card.appendChild(footer);
      track.appendChild(card);
    });

    // Fixed 1-Click Rescue Card at the end of Signals Rail
    const rescueCard = document.createElement("button");
    rescueCard.type = "button";
    rescueCard.className = "tv-card signal-tile is-rescue-tile";
    rescueCard.dataset.row = "3";
    rescueCard.dataset.action = "open-url";
    rescueCard.dataset.url = fallback.url;
    rescueCard.dataset.label = fallback.label || "Búsqueda rápida";

    rescueCard.innerHTML =
      '<div class="rescue-label-top">' +
        '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
          '<circle cx="11" cy="11" r="7"></circle><line x1="20" y1="20" x2="16.65" y2="16.65"></line>' +
        '</svg>' +
        '<span>RESCATE 1 CLIC</span>' +
      '</div>' +
      '<div class="signal-domain">Búsqueda rápida</div>' +
      '<div class="signal-footer"><span>Abrir alternativas en vivo</span></div>';

    track.appendChild(rescueCard);
  }

  function renderNewsRail() {
    const track = railTracks.news;
    track.innerHTML = "";
    const newsList = (state.data && Array.isArray(state.data.news_pe)) ? state.data.news_pe : [];

    newsList.forEach((item) => {
      const key = (item.label || "").toLowerCase();
      const theme = NEWS_THEMES[key] || {
        bg: `linear-gradient(135deg, #161A24 0%, ${safeClubRgba(item.seed_color, 0.55, "#1E293B")} 100%)`,
        accent: item.seed_color || "#38BDF8",
        mark: teamInitials(item.label),
        subtitle: "Señal en vivo · Perú"
      };

      const card = document.createElement("button");
      card.type = "button";
      card.className = "tv-card news-tile";
      card.style.background = theme.bg;
      card.dataset.row = "4";
      if (theme.channel) card.dataset.channel = theme.channel;
      card.dataset.action = "open-url";
      card.dataset.url = theme.channel ? `tv.html#${theme.channel}` : item.url || "";
      card.dataset.label = item.label || "Noticias Perú";

      const mark = document.createElement("div");
      mark.className = "news-watermark";
      mark.setAttribute("aria-hidden", "true");
      mark.textContent = theme.mark;

      const top = document.createElement("div");
      top.className = "news-top";

      const bug = document.createElement("span");
      bug.className = "news-live-bug";
      const dot = document.createElement("span");
      dot.className = "status-dot is-live";
      bug.appendChild(dot);
      bug.appendChild(document.createTextNode("EN VIVO"));

      const quality = document.createElement("span");
      quality.className = "news-quality";
      quality.textContent = "1080p HD";

      top.appendChild(bug);
      top.appendChild(quality);

      const title = document.createElement("div");
      title.className = "news-brand-title";
      title.textContent = item.label || "Noticias";

      const source = document.createElement("div");
      source.className = "news-source";
      source.textContent = theme.subtitle;

      card.appendChild(mark);
      card.appendChild(top);
      card.appendChild(title);
      card.appendChild(source);
      track.appendChild(card);
    });
  }

  function applyFilterVisibility() {
    navTabs.forEach((tab) => {
      tab.classList.toggle("is-active", tab.dataset.filter === state.filter);
    });

    const showMatches = state.filter === "all" || state.filter === "live";
    const showSignals = state.filter === "all" || state.filter === "signals";
    const showNews = state.filter === "all" || state.filter === "news";

    railSections.matches.classList.toggle("is-hidden", !showMatches);
    railSections.signals.classList.toggle("is-hidden", !showSignals);
    railSections.news.classList.toggle("is-hidden", !showNews);
  }

  function renderAll() {
    applyFilterVisibility();
    renderHeroContent(getDefaultFeaturedMatch(), false);
    renderMatchesRail();
    renderSignalsRail();
    renderNewsRail();
    resetRailScrolls();
    bindPointerEvents();
    ensureValidFocus();
    applyFocus(false);
  }

  /* ========================================================================
     7. 100% D-Pad Focus Engine + Pivot Focus + Edge Bump + Vertical Flow
     ======================================================================== */
  function getRowElements(rowIndex) {
    if (rowIndex === 0) return [...navTabs, reloadBtnEl];
    if (rowIndex === 1) return [heroPrimaryBtn, heroSecondaryBtn];
    if (rowIndex === 2 && !railSections.matches.classList.contains("is-hidden")) {
      return Array.from(railTracks.matches.querySelectorAll(".tv-card"));
    }
    if (rowIndex === 3 && !railSections.signals.classList.contains("is-hidden")) {
      return Array.from(railTracks.signals.querySelectorAll(".tv-card"));
    }
    if (rowIndex === 4 && !railSections.news.classList.contains("is-hidden")) {
      return Array.from(railTracks.news.querySelectorAll(".tv-card"));
    }
    return [];
  }

  function getVisibleRows() {
    const rows = [];
    for (let r = 0; r <= 4; r++) {
      if (getRowElements(r).length > 0) rows.push(r);
    }
    return rows;
  }

  function getRailKeyForRow(rowIndex) {
    if (rowIndex === 2) return "matches";
    if (rowIndex === 3) return "signals";
    if (rowIndex === 4) return "news";
    return null;
  }

  function resetRailScrolls() {
    ["matches", "signals", "news"].forEach((key) => {
      state.railOffsets[key] = 0;
      railTracks[key].style.transform = "translate3d(0, 0, 0)";
    });
  }

  function ensureValidFocus() {
    const visibleRows = getVisibleRows();
    if (!visibleRows.includes(state.focusedRow)) {
      state.focusedRow = visibleRows.includes(1) ? 1 : visibleRows[0];
    }
    const items = getRowElements(state.focusedRow);
    if (state.focusedCol >= items.length) {
      state.focusedCol = Math.max(0, items.length - 1);
    }
  }

  function updatePivotScroll(rowIndex, colIndex) {
    const railKey = getRailKeyForRow(rowIndex);
    if (!railKey) return;

    const track = railTracks[railKey];
    const items = getRowElements(rowIndex);
    const el = items[colIndex];
    if (!el) return;

    const maxOffset = Math.max(0, track.scrollWidth - STAGE_W);
    const desired = Math.max(0, el.offsetLeft - SAFE_X);
    const clamped = Math.min(maxOffset, desired);

    state.railOffsets[railKey] = clamped;
    track.style.transform = `translate3d(${-clamped}px, 0, 0)`;
  }

  function updateVerticalFlow() {
    // When focusing Row 3 or Row 4 in 'all' mode, recede Hero cleanly and bring all 3 rails into full view
    if (state.filter === "all" && state.focusedRow >= 3) {
      heroSectionEl.classList.add("is-receded");
      contentFlowEl.style.transform = "translate3d(0, -424px, 0)";
    } else {
      heroSectionEl.classList.remove("is-receded");
      contentFlowEl.style.transform = "translate3d(0, 0, 0)";
    }
  }

  function triggerEdgeBump(rowIndex, direction) {
    const railKey = getRailKeyForRow(rowIndex);
    if (!railKey) return;

    const track = railTracks[railKey];
    const base = -state.railOffsets[railKey];
    const dx = direction < 0 ? EDGE_BUMP_PX : -EDGE_BUMP_PX;

    track.style.transform = `translate3d(${base + dx}px, 0, 0)`;
    if (state.bumpTimers[railKey]) clearTimeout(state.bumpTimers[railKey]);
    state.bumpTimers[railKey] = setTimeout(() => {
      track.style.transform = `translate3d(${base}px, 0, 0)`;
    }, 110);
  }

  function syncHeroWithFocus(target) {
    if (state.focusedRow === 2 && target && target.dataset.matchIndex !== undefined) {
      const allMatches = (state.data && Array.isArray(state.data.matches)) ? state.data.matches : [];
      const list = state.filter === "live" ? allMatches.filter(isMatchLive) : allMatches;
      const match = list[Number(target.dataset.matchIndex)];
      if (match) {
        scheduleHeroMatchUpdate(match);
      }
    }
  }

  function applyFocus(shouldScrollPivot) {
    document.querySelectorAll(".is-focused").forEach((el) => el.classList.remove("is-focused"));

    const items = getRowElements(state.focusedRow);
    const target = items[state.focusedCol];
    if (!target) return;

    target.classList.add("is-focused");
    state.rowMemory[state.focusedRow] = state.focusedCol;

    if (shouldScrollPivot !== false) {
      updatePivotScroll(state.focusedRow, state.focusedCol);
    }
    updateVerticalFlow();
    syncHeroWithFocus(target);
  }

  function moveFocus(direction) {
    const visibleRows = getVisibleRows();
    const currentItems = getRowElements(state.focusedRow);

    if (direction === "left") {
      if (state.focusedCol > 0) {
        state.focusedCol -= 1;
        applyFocus(true);
      } else {
        triggerEdgeBump(state.focusedRow, -1);
      }
      return;
    }

    if (direction === "right") {
      if (state.focusedCol < currentItems.length - 1) {
        state.focusedCol += 1;
        applyFocus(true);
      } else {
        triggerEdgeBump(state.focusedRow, 1);
      }
      return;
    }

    const pos = visibleRows.indexOf(state.focusedRow);
    if (direction === "up" && pos > 0) {
      state.focusedRow = visibleRows[pos - 1];
      const nextItems = getRowElements(state.focusedRow);
      state.focusedCol = Math.min(state.rowMemory[state.focusedRow] || 0, Math.max(0, nextItems.length - 1));
      applyFocus(true);
      return;
    }

    if (direction === "down" && pos < visibleRows.length - 1) {
      state.focusedRow = visibleRows[pos + 1];
      const nextItems = getRowElements(state.focusedRow);
      state.focusedCol = Math.min(state.rowMemory[state.focusedRow] || 0, Math.max(0, nextItems.length - 1));
      applyFocus(true);
    }
  }

  const matchTriggers = new WeakMap();
  const modal = document.getElementById("match-modal");
  const actions = document.getElementById("match-actions");
  let opener = null;

  function availability(match) {
    const count = (match.options || []).length;
    if (count) return count === 1 ? "1 OPCIÓN" : count + " OPCIONES";
    return match.match_availability === "pending_kickoff" ? "PENDIENTE" : "SIN SEÑAL";
  }

  function closeMatch() {
    modal.classList.add("is-hidden");
    const target = opener;
    opener = null;
    target.classList.add("is-focused");
    target.focus({ preventScroll: true });
  }

  function openMatch(target, match) {
    opener = target;
    target.classList.remove("is-focused");
    const title = document.getElementById("match-title");
    title.textContent = match.home + " vs " + match.away;
    for (const side of ["home", "away"]) {
      const plate = document.getElementById("match-" + side);
      plate.textContent = "";
      plate.appendChild(createCrestElement(match[side + "_logo"], match[side], match[side + "_color"], false));
    }
    const options = match.options || [];
    const status = isMatchLive(match) ? "EN VIVO" : match.status === "FINISHED" ? "FINAL" : match.time_lima + " LIMA";
    document.getElementById("match-status").textContent = status + " · " + availability(match);
    document.getElementById("match-notice").textContent = options.length ? "" :
      "ⓘ  " + (match.match_notice || "No hay opciones directas confirmadas para este partido.");
    actions.textContent = "";
    function addButton(label, url, detail, signals) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = label;
      if (detail) {
        const meta = document.createElement("span");
        meta.textContent = detail;
        button.appendChild(meta);
      }
      if (signals === options && !actions.childElementCount) button.classList.add("has-sheen");
      if (signals && url) {
        button.onclick = () => openSignal(url, title.textContent, signals, label);
      } else {
        button.onclick = url ? () => openExternalUrl(url, label) : closeMatch;
      }
      actions.appendChild(button);
    }
    options.forEach(option => addButton(option.label, option.url,
      option.mirror_domain + " · " + option.latency_ms + " ms", options));
    addButton("Volver");
    if (!options.length) {
      const best = state.data.best_mirror;
      if (best) addButton("Abrir portada de Señal #1", best.final_url || best.url, null, state.data.mirrors || [best]);
      addButton("Búsqueda rápida en 1 clic", getFallbackSearch().url);
    }
    modal.classList.remove("is-hidden");
    actions.firstElementChild.focus({ preventScroll: true });
  }

  function modalKey(e) {
    const buttons = Array.from(actions.children);
    const index = buttons.indexOf(document.activeElement);
    e.preventDefault();
    if (e.key === "Escape" || e.key === "Backspace") {
      closeMatch();
    } else if (e.key === "Enter" || e.key === " ") {
      if (!e.repeat && index >= 0) buttons[index].click();
    } else if (["ArrowUp", "ArrowDown", "Tab"].includes(e.key)) {
      const step = e.key === "ArrowUp" || e.shiftKey ? -1 : 1;
      buttons[(index + step + buttons.length) % buttons.length].focus({ preventScroll: true });
    }
  }

  function activateFocusedElement() {
    if (opener) return;
    const items = getRowElements(state.focusedRow);
    const el = items[state.focusedCol];
    if (!el) return;

    el.classList.add("is-pressed");
    setTimeout(() => el.classList.remove("is-pressed"), 80);

    if (matchTriggers.has(el)) {
      openMatch(el, matchTriggers.get(el));
      return;
    }

    if (el.dataset.filter) {
      if (state.filter !== el.dataset.filter) {
        state.filter = el.dataset.filter;
        renderAll();
        state.focusedRow = 0;
        state.focusedCol = navTabs.indexOf(el);
        applyFocus(false);
      }
      return;
    }

    if (el.dataset.action === "reload") {
      loadLiveStatus(true);
      return;
    }

    const native = window.GlishNative;
    if (el.dataset.channel && native && typeof native.playDirect === "function") {
      const channels = state.data.tv_channels || [];
      const channel = channels.find(item => item.id === el.dataset.channel);
      if (channel && channel.stream_url) {
        native.playDirect(channel.stream_url, channel.name, JSON.stringify(channels));
        return;
      }
    }
    if (el.dataset.action === "mirror" && el.dataset.url) {
      openSignal(el.dataset.url, el.dataset.label, state.data.mirrors || []);
    } else if (el.dataset.action === "open-url" && el.dataset.url) {
      openExternalUrl(el.dataset.url, el.dataset.label);
    }
  }

  function handleBackKey() {
    if (state.filter !== "all") {
      state.filter = "all";
      state.focusedRow = 1;
      state.focusedCol = 0;
      renderAll();
      showToast("Vista completa");
      return;
    }

    if (state.focusedRow !== 1 || state.focusedCol !== 0) {
      state.focusedRow = 1;
      state.focusedCol = 0;
      applyFocus(true);
    }
  }

  /* ========================================================================
     8. Keyboard & Pointer Events (D-Pad + R to Reload)
     ======================================================================== */
  window.addEventListener("keydown", (e) => {
    if (opener) return modalKey(e);
    switch (e.key) {
      case "ArrowLeft":
        e.preventDefault();
        moveFocus("left");
        break;
      case "ArrowRight":
        e.preventDefault();
        moveFocus("right");
        break;
      case "ArrowUp":
        e.preventDefault();
        moveFocus("up");
        break;
      case "ArrowDown":
        e.preventDefault();
        moveFocus("down");
        break;
      case "Enter":
      case " ":
        e.preventDefault();
        activateFocusedElement();
        break;
      case "Escape":
      case "Backspace":
        e.preventDefault();
        handleBackKey();
        break;
      case "r":
      case "R":
        e.preventDefault();
        loadLiveStatus(true);
        break;
      default:
        break;
    }
  });

  function bindPointerEvents() {
    const finePointer = window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches;
    for (let r = 0; r <= 4; r++) {
      const items = getRowElements(r);
      items.forEach((el, idx) => {
        if (finePointer) {
          el.onmouseenter = () => {
            if (opener) return;
            state.focusedRow = r;
            state.focusedCol = idx;
            applyFocus(true);
          };
        }
        el.onclick = (ev) => {
          ev.preventDefault();
          state.focusedRow = r;
          state.focusedCol = idx;
          applyFocus(false);
          activateFocusedElement();
        };
      });
    }
  }

  /* ========================================================================
     9. Bootstrap
     ======================================================================== */
  updateLimaClock();
  setInterval(updateLimaClock, 15000);
  setInterval(updateFreshness, 30000);
  loadLiveStatus(false);
})();

(() => {
  try {
    if (window.top !== window.self) {
      document.documentElement.innerHTML = '<body><main><section class="panel"><h1>Otwórz Flight Radar w osobnej karcie</h1><p>Ta aplikacja nie działa wewnątrz osadzonego okna.</p></section></main></body>';
      return;
    }
  } catch (_error) {
    return;
  }
  const cfg = window.ASIA_RADAR_CONFIG || {};
  let radarSection = "alerts", queuedOfferReset = false;
  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? "").replace(/[&<>'"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;","\"":"&quot;"}[c]));
  const safeHref = value => /^https?:\/\//i.test(String(value || "")) ? esc(value) : "#";
  const configReady = cfg.supabaseUrl && cfg.supabaseAnonKey && !String(cfg.supabaseUrl).includes("YOUR_") && !String(cfg.supabaseAnonKey).includes("YOUR_");
  let client = null, user = null, profile = null, monitors = [], offers = [], priceHistory = {}, monitorProgress = {};
  let telegramConnectionReady = false;
  let editingMonitorId = null, airportDataReady = false, offerOffset = 0, offersHaveMore = false, offersLoading = false, offerReloadTimer = null;
  const airportSelections = { origins: [], destinations: [] };
  const OFFER_PAGE_SIZE = 40;
  const MAX_MONITOR_COMBINATIONS = 200;
  const MAX_MONITOR_DATE_WINDOW_DAYS = 14;

  const AIRPORT_OVERRIDES = { GDN: "Gdańsk", WAW: "Warszawa", POZ: "Poznań", OSL: "Oslo", ARN: "Sztokholm", CPH: "Kopenhaga", VIE: "Wiedeń", BUD: "Budapeszt", MXP: "Mediolan", IST: "Stambuł", BKK: "Bangkok", SIN: "Singapur", KUL: "Kuala Lumpur", HKG: "Hongkong", HAN: "Hanoi", SGN: "Ho Chi Minh", HND: "Tokio", NRT: "Tokio", ICN: "Seul", MNL: "Manila", MXA: "Manila, Arkansas" };
  const AIRPORTS = { ...AIRPORT_OVERRIDES };
  const CABINS = { BUSINESS: "Business", FIRST: "First", PREMIUM_ECONOMY: "Premium Economy", "PREMIUM-ECONOMY": "Premium Economy", ECONOMY: "Economy" };

  function show(id, on = true) { $(id).classList.toggle("hidden", !on); }
  function message(text, good = false) { const el = $("authMessage"); el.textContent = text; el.className = "message" + (good ? " good" : ""); }
  function hashToken(value) {
    return crypto.subtle.digest("SHA-256", new TextEncoder().encode(value)).then(buf => [...new Uint8Array(buf)].map(x => x.toString(16).padStart(2, "0")).join(""));
  }
  let overview = {}, activeDay = "", favoritesOnly = false, monitorSerial = 0, signals = [];
  const fold = value => String(value || "").toLocaleLowerCase("pl-PL").normalize("NFD").replace(/[\u0300-\u036f]/g,"").replaceAll("ł","l");
  const occupied = () => monitors.filter(m=>m.status!=="expired").length;
  const money = n => Number(n).toLocaleString("pl-PL")+" zł";
  const csv = value => value.split(",").map(x => x.trim().toUpperCase()).filter(Boolean);
  const dateFmt = value => value ? new Date(value + "T12:00:00").toLocaleDateString("pl-PL") : "—";
  const dateTimeFmt = value => value ? new Date(value).toLocaleString("pl-PL", { dateStyle: "short", timeStyle: "short" }) : "jeszcze nie sprawdzono";
  const isoDate = (date = new Date()) => {
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
  };
  const addDays = (value, days) => {
    const date = new Date(`${value}T12:00:00`);
    date.setDate(date.getDate() + days);
    return isoDate(date);
  };
  const todayIso = () => isoDate();
  function validRoundTripPairCount(from, to, returnFrom, returnTo) {
    if (!from || !to || !returnFrom || !returnTo || from > to || returnFrom > returnTo) return 0;
    let total = 0;
    for (let departure = new Date(`${from}T12:00:00`); departure <= new Date(`${to}T12:00:00`); departure.setDate(departure.getDate() + 1)) {
      const departureIso = isoDate(departure);
      const firstValidReturn = returnFrom > departureIso ? returnFrom : addDays(departureIso, 1);
      if (firstValidReturn <= returnTo) {
        total += Math.round((new Date(`${returnTo}T12:00:00`) - new Date(`${firstValidReturn}T12:00:00`)) / 86400000) + 1;
      }
    }
    return total;
  }
  const airportName = value => AIRPORTS[String(value || "").toUpperCase()] || String(value || "");
  const airportLabel = value => { const code = String(value || "").trim().toUpperCase(); const city = airportName(code); return city && city.toUpperCase() !== code ? `${city} (${code})` : code; };
  const routeName = value => String(value || "").split(/\s*→\s*/).map(airportLabel).join(" → ");
  const monitorCabins = filters => Array.isArray(filters?.cabins) && filters.cabins.length ? filters.cabins : (filters?.cabin ? [filters.cabin] : []);
  const offerData = match => { const relation = match?.flight_offers; return Array.isArray(relation) ? (relation[0] || {}) : (relation || {}); };

  async function loadAirportData() {
    try {
      const response = await fetch("airports.json", { cache: "force-cache" });
      if (!response.ok) return;
      const data = await response.json();
      if (data && typeof data === "object" && Object.keys(data).length > 5000) {
        Object.assign(AIRPORTS, data, AIRPORT_OVERRIDES);
        airportDataReady = true;
      }
    } catch (_error) {
      // Wbudowana lista najczęstszych lotnisk pozostaje bezpiecznym fallbackiem.
    }
  }

  function airportSearchResults(query, selected) {
    const needle = fold(query).trim();
    if (!needle) return [];
    const selectedCodes = new Set(selected);
    return Object.entries(AIRPORTS).filter(([code, city]) => {
      if (selectedCodes.has(code)) return false;
      return fold(`${code} ${city}`).includes(needle);
    }).sort(([codeA, cityA], [codeB, cityB]) => {
      const rank = ([code, city]) => {
        const codeValue = code.toLocaleLowerCase("pl-PL"), cityValue = fold(city);
        return codeValue === needle ? 0 : cityValue.startsWith(needle) ? 1 : codeValue.startsWith(needle) ? 2 : 3;
      };
      return rank([codeA, cityA]) - rank([codeB, cityB]) || cityA.localeCompare(cityB, "pl");
    }).slice(0, 8);
  }

  function airportCodesForQuery(query) {
    const needle = fold(query).trim();
    if (!needle) return [];
    return Object.entries(AIRPORTS)
      .filter(([code, city]) => fold(`${code} ${city}`).includes(needle))
      .map(([code]) => code)
      .slice(0, 100);
  }

  function renderAirportPicker(kind, query = "") {
    const input = $(`monitor${kind === "origins" ? "Origins" : "Destinations"}`);
    const suggestions = $(`monitor${kind === "origins" ? "Origins" : "Destinations"}Suggestions`);
    const selected = airportSelections[kind];
    $(`monitor${kind === "origins" ? "Origins" : "Destinations"}Selected`).innerHTML = selected.map(code => `<span class="airport-chip">${esc(airportLabel(code))}<button type="button" data-remove-airport="${esc(code)}" aria-label="Usuń ${esc(airportLabel(code))}">×</button></span>`).join("");
    const results = airportSearchResults(query, selected);
    suggestions.innerHTML = results.map(([code, city]) => `<button type="button" role="option" data-airport-code="${esc(code)}"><strong>${esc(city)}</strong><span>${esc(code)}</span></button>`).join("");
    suggestions.classList.toggle("hidden", !results.length);
    input.setAttribute("aria-expanded", results.length ? "true" : "false");
  }

  function selectAirport(kind, code) {
    if (!airportSelections[kind].includes(code) && airportSelections[kind].length < 5) airportSelections[kind].push(code);
    const input = $(`monitor${kind === "origins" ? "Origins" : "Destinations"}`);
    input.value = "";
    renderAirportPicker(kind);
    updateMonitorEstimate();
  }

  function setupAirportPicker(kind) {
    const suffix = kind === "origins" ? "Origins" : "Destinations";
    const input = $(`monitor${suffix}`), suggestions = $(`monitor${suffix}Suggestions`), selected = $(`monitor${suffix}Selected`);
    const chooseSuggestion = event => {
      const option = event.target.closest("[data-airport-code]");
      if (!option || !suggestions.contains(option)) return;
      // Select before the input loses focus.  This is important in Brave and
      // on touch screens, where blur can hide the list before click fires.
      event.preventDefault();
      selectAirport(kind, option.dataset.airportCode);
    };
    input.oninput = () => renderAirportPicker(kind, input.value);
    input.onfocus = () => renderAirportPicker(kind, input.value);
    input.onkeydown = event => {
      if (event.key === "Enter") {
        const first = suggestions.querySelector("[data-airport-code]");
        if (first) { event.preventDefault(); selectAirport(kind, first.dataset.airportCode); }
      }
    };
    input.onblur = () => window.setTimeout(() => suggestions.classList.add("hidden"), 120);
    // pointerdown covers mouse, touch and pen and runs before blur/click.
    // Keep click as a compatibility fallback for browsers without Pointer Events.
    suggestions.onpointerdown = chooseSuggestion;
    suggestions.onclick = chooseSuggestion;
    selected.onclick = event => {
      const button = event.target.closest("[data-remove-airport]");
      if (!button) return;
      airportSelections[kind] = airportSelections[kind].filter(code => code !== button.dataset.removeAirport);
      renderAirportPicker(kind);
      updateMonitorEstimate();
    };
  }

  function setAirportSelections(kind, values) {
    airportSelections[kind] = [...new Set((values || []).map(value => String(value).trim().toUpperCase()).filter(value => /^[A-Z]{3}$/.test(value) && (!airportDataReady || AIRPORTS[value])))].slice(0, 5);
    renderAirportPicker(kind);
  }

  function setupDatePickers() {
    document.querySelectorAll('#monitorDialog input[type="date"]').forEach(input => {
      input.addEventListener("pointerdown", event => {
        if (input.disabled || input.readOnly || typeof input.showPicker !== "function") return;
        try {
          // Open from the whole field, including the custom dark-theme icon.
          // Prevent the native action only after showPicker succeeds, so
          // Safari and older browsers keep their built-in fallback.
          input.showPicker();
          event.preventDefault();
        } catch (_error) {
          // The native date input handles the click when showPicker is absent
          // or the browser refuses the programmatic picker.
        }
      });
    });
  }

  async function init() {
    if ("serviceWorker" in navigator && location.protocol==="https:")
      navigator.serviceWorker.register("./sw.js").catch(()=>{});
    $("themeButton").onclick = () => { document.body.classList.toggle("dark"); localStorage.setItem("afr-theme", document.body.classList.contains("dark") ? "dark" : "light"); };
    if (localStorage.getItem("afr-theme") === "dark") document.body.classList.add("dark");
    $("signOutButton").onclick = () => client?.auth.signOut();
    $("telegramLoginButton").onclick = signInWithTelegram;
    await loadAirportData();
    setupAirportPicker("origins"); setupAirportPicker("destinations");
    setupDatePickers();
    setupEstimateHelp();
    const adminNav = document.querySelectorAll(".admin-nav button");
    adminNav.forEach(button => button.onclick = () => {
      adminNav.forEach(item => {
        item.setAttribute("aria-pressed", String(item === button));
        show(item.getAttribute("aria-controls"), item === button);
      });
    });
    $("refreshAdmin").onclick = async () => {
      $("refreshAdmin").disabled = true;
      $("refreshAdmin").textContent = "Odświeżanie…";
      try { await loadAdmin(); }
      catch { alert("Nie udało się odświeżyć panelu. Spróbuj ponownie."); }
      finally { $("refreshAdmin").disabled = false; $("refreshAdmin").textContent = "Odśwież"; }
    };
    if (!configReady || !window.supabase) { show("setupView"); return; }
    client = window.supabase.createClient(cfg.supabaseUrl, cfg.supabaseAnonKey);
    const { data, error } = await client.auth.getSession();
    if (error) throw error;
    user = data.session?.user || null;
    await loadApp();
    client.auth.onAuthStateChange((event, session) => {
      // getSession() above already rendered the initial state. Ignoring the
      // subscription's duplicate initial event prevents two overlapping loads.
      if (event === "INITIAL_SESSION") return;
      if (user?.id !== session?.user?.id) {
        window.FlightCharters.clear(); radarSection = "alerts";
        offers = []; monitors = []; priceHistory = {}; profile = null;
        overview = {}; monitorSerial++; activeDay = ""; favoritesOnly = false;
        signals=[]; $("signalList").replaceChildren(); show("signalBox",false);
        $("pilotReport").replaceChildren(); $("pairState").textContent="";
        healthUsers = []; scanHistoryRows = [];
        $("monitorDialog").close();
        ["offerList","monitorList","userList","scanStatus","scanHistory","statusStrip","fareCalendar","liveQueue","monitorHealth","scannerDetails","seatCount","inviteOutput","scanNowMessage","offerMonitor","offerCount","deliverySummary"].forEach(id => $(id).replaceChildren());
      }
      user = session?.user || null;
      loadApp().catch(err => message(err.message));
    });
  }

  async function refreshRadar(){
    if(!user || profile?.status!=="active" || $("monitorDialog").open) return;
    try {
      await loadMonitors();
      await loadOffers(true);
      if(radarSection==="charters") await window.FlightCharters.open(client,monitors,airportLabel);
      if(profile?.role==="admin") await loadAdmin();
    } catch { $("statusStrip").textContent="Odświeżanie nie powiodło się. Spróbuj ponownie."; }
  }
  document.addEventListener("visibilitychange",()=>{ if(!document.hidden) refreshRadar(); });
  window.addEventListener("pageshow",e=>{ if(e.persisted) refreshRadar(); });
  async function loadApp() {
    if (!user) { show("authView"); show("appView", false); show("appTabs", false); show("signOutButton", false); return; }
    show("authView", false); show("appView"); show("signOutButton"); $("userBadge").textContent = user.user_metadata?.preferred_username ? `@${user.user_metadata.preferred_username}` : "Telegram";
    const { data, error } = await client.from("profiles").select("*").eq("id", user.id).single();
    if (error) throw error; profile = data;
    if (new URLSearchParams(location.search).get("invite")) {
      const token = new URLSearchParams(location.search).get("invite");
      const claimed = await client.rpc("claim_invite", { invite_token: token });
      history.replaceState({}, "", location.pathname);
      if (claimed.error || claimed.data !== true) profile.invite_error = "Link zaproszenia jest nieprawidłowy, wygasł albo został już wykorzystany.";
      else { profile.status = "active"; delete profile.invite_error; }
    }
    if (profile.status !== "active") { show("appTabs", false); show("adminTab", false); show("adminView", false); showAppTab("radar"); renderBlocked(); return; }
    show("appTabs",profile.role==="admin");
    show("adminTab", profile.role === "admin");
    $("radarTab").onclick = () => showAppTab("radar");
    $("adminTab").onclick = () => {showAppTab("admin"); refreshAdminHealth();};
    $("alertsSectionTab").onclick = () => focusRadarSection("alerts");
    $("monitorsSectionTab").onclick = () => focusRadarSection("monitors");
    $("chartersSectionTab").onclick = () => focusRadarSection("charters");
    focusRadarSection(radarSection, false);
    showAppTab("radar");
    await syncTelegramConnection();
    await loadMonitors();
    await loadOffers(true);
    if (profile.role === "admin") await loadAdmin();
    $("newMonitorButton").onclick = () => openMonitorDialog();
    $("closeDialog").onclick = $("cancelDialog").onclick = () => $("monitorDialog").close();
    $("monitorForm").onsubmit = saveMonitor;
    $("monitorTripType").onchange = updateRoundTripFields;
    document.querySelectorAll("input[name=monitorCabin]").forEach(box=>box.onchange=updateMonitorEstimate);
    $("offerMonitor").onchange = () => {activeDay=""; loadOffers(true);};
    $("favoritesOnly").onclick = () => {favoritesOnly=!favoritesOnly; activeDay=""; loadOffers(true);};
    ["monitorFrom", "monitorTo", "monitorReturnFrom", "monitorReturnTo"].forEach(id => $(id).oninput = () => { updateDateConstraints(); updateMonitorEstimate(); });
    $("refreshButton").onclick = refreshRadar;
    $("pairMail").onclick=()=>pairMail(true);
    $("stopMail").onclick=()=>pairMail(false);
    $("loadMoreOffersButton").onclick = () => loadOffers(false);
    ["offerSearch", "offerCabinFilter", "offerStarsFilter", "offerFreshnessFilter", "offerSort"].forEach(id => $(id).oninput = scheduleOffersReload);
  }

  function renderBlocked() {
    signals=[]; $("signalList").replaceChildren(); show("signalBox",false);
    $("pilotReport").replaceChildren();
    window.FlightCharters.clear(); focusRadarSection("alerts", false);
    const suspended = profile?.status === "suspended";
    const inviteError = profile?.invite_error ? `<span class="status-suspended">${esc(profile.invite_error)}</span>` : "";
    $("statusStrip").innerHTML = `<strong>${suspended ? "⛔ Konto zawieszone" : "⏳ Konto oczekuje na aktywację"}</strong><span>${suspended ? "Skontaktuj się z administratorem." : "Poproś administratora o zaproszenie lub sprawdź, czy użyłeś właściwego linku."}</span>${inviteError}`;
    $("monitorList").innerHTML = `<div class="empty">${suspended ? "Dostęp do aplikacji jest obecnie wyłączony." : "Konto nie jest jeszcze aktywne."}</div>`; $("offerList").innerHTML = "";
  }

  function showAppTab(tab) {
    const adminVisible = tab === "admin" && profile?.role === "admin";
    show("radarView", !adminVisible);
    show("adminView", adminVisible);
    $("radarTab").classList.toggle("active", !adminVisible);
    $("adminTab").classList.toggle("active", adminVisible);
  }

  function focusRadarSection(section, load = true) {
    radarSection = section;
    for (const id of ["alerts", "monitors", "charters"]) {
      const tab = $(id + "SectionTab");
      tab.classList.toggle("active", id === section);
      if (id === section) tab.setAttribute("aria-current", "page"); else tab.removeAttribute("aria-current");
      show(id + "Section", id === section);
    }
    show("statusStrip", section === "alerts");
    if (load && section === "charters") window.FlightCharters.open(client, monitors, airportLabel);
  }

  async function loadMonitors() {
    const serial = ++monitorSerial;
    const owner = user.id;
    const { data, error } = await client.from("monitors").select("*").eq("user_id", user.id).order("created_at", { ascending: false });
    if (error) throw error;
    if (serial!==monitorSerial || owner!==user?.id) return;
    monitors = data || [];
    signals=[];
    renderSignals();
    loadSignals(serial,owner);
    monitorProgress = {};
    const stats = client.rpc("radar_overview");
    await Promise.all(monitors.filter(m=>m.status==="active").map(async monitor => {
      const result = await client.rpc("get_monitor_scan_progress", { p_monitor_id: monitor.id });
      if (serial===monitorSerial && !result.error && result.data) monitorProgress[monitor.id] = result.data;
    }));
    const details = await stats;
    if (serial!==monitorSerial || owner!==user?.id) return;
    overview = Object.fromEntries((details.data || []).map(x=>[x.monitor_id,x]));
    const picker = $("offerMonitor"), chosen = picker.value;
    picker.replaceChildren(new Option("Wszystkie monitory",""),...monitors.filter(m=>m.status==="active").map(m=>new Option(m.name,m.id)));
    picker.value = [...picker.options].some(o=>o.value===chosen) ? chosen : "";
    if (!picker.value) activeDay="";
    $("monitorCount").textContent = `${occupied()}/2 wykorzystane`;
    $("newMonitorButton").disabled = occupied()>=2;
    show("limitInfo",occupied()>=2);
    const archived = monitors.filter(m=>m.status==="expired");
    const archive = archived.length ? `<details class="archive"><summary>Wygasłe monitory (${archived.length})</summary>${archived.map(renderMonitor).join("")}</details>` : "";
    $("monitorList").innerHTML = monitors.length ? monitors.filter(m=>m.status!=="expired").map(renderMonitor).join("")+archive : `<div class="empty">Czysta karta. Ustaw własne kryteria, aby uruchomić pierwszy monitoring.</div>`;
    $("monitorList").querySelectorAll("[data-diagnose]").forEach(b=>b.onclick=()=>inspectRoute(b));
    document.querySelectorAll("[data-open-monitor]").forEach(b=>b.onclick=()=>{
      $("offerMonitor").value=b.dataset.openMonitor; favoritesOnly=false; activeDay="";
      $("offerSearch").value=""; ["offerStarsFilter","offerCabinFilter","offerSort","offerFreshnessFilter"].forEach(id=>$(id).selectedIndex=0);
      focusRadarSection("alerts"); loadOffers(true);
    });
    document.querySelectorAll("[data-duplicate]").forEach(b=>b.onclick=()=>{
      const item=monitors.find(m=>m.id===b.dataset.duplicate);
      openMonitorDialog({...item,id:null,name:item.name+" (kopia)"});
    });
    document.querySelectorAll("[data-action='edit']").forEach(btn => btn.onclick = () => openMonitorDialog(monitors.find(m => m.id === btn.dataset.id)));
    document.querySelectorAll("[data-action='pause']").forEach(btn => btn.onclick = () => updateMonitor(btn.dataset.id, { status: btn.dataset.status === "active" ? "paused" : "active" }));
    document.querySelectorAll("[data-action='delete']").forEach(btn => btn.onclick = () => deleteMonitor(btn.dataset.id));
  }

  function nearMiss(info) {
    if (!info || info.offers || !info.near_misses?.length) return "";
    const labels = {budget:"Powyżej budżetu",duration:"Dłuższa podróż",stops:"Więcej przesiadek"};
    return info.near_misses.map(x=>`<p class="field-help">${labels[x.reason]||"Poza filtrem"}: ${esc(x.origin)} → ${esc(x.destination)} · ${dateFmt(x.travel_date)}${x.return_date?" – "+dateFmt(x.return_date):""} · ${money(x.price)}</p>`).join("");
  }

  function observationSummary(progress) {
    if (!progress?.total_count) return '<p class="field-help">Trwa przygotowanie kolejki.</p>';
    const never = Math.max(0,Number(progress.total_count)-Number(progress.scanned_count||0));
    const lowest = Number(progress.lowest);
    return `<dl class="observations">
      <dt>Sprawdzono w 24 h</dt><dd>${Number(progress.recent_count||0)} / ${Number(progress.total_count)}</dd>
      <dt>Czeka na pierwszy odczyt</dt><dd>${never}</dd>
      <dt>W kolejce teraz, z powtórkami</dt><dd>${Number(progress.due_count||0)}</dd>
      ${lowest>0?`<dt>Najniższa cena przed filtrami · 24 h</dt><dd>${money(lowest)}</dd>`:""}
    </dl>`;
  }

  function scanBreakdown(progress) {
    if (!progress?.total_count || progress.recent_count == null) return "";
    const reasons = [["budget","cena"],["duration","czas lotu"],["stops","przesiadki"],["airline","linie"],
      ["unconfirmed","niepotwierdzony powrót"]].filter(([key])=>progress[key]>0)
      .sort(([a],[b])=>progress[b]-progress[a])
      .map(([key,title])=>`<li>${title}: <b>${Number(progress[key])}</b></li>`);
    const summary = ["Sprawdzone w 24 h: "+Number(progress.recent_count)+" z "+Number(progress.total_count),
      "Nigdy niesprawdzone: "+Math.max(0,Number(progress.total_count)-Number(progress.scanned_count)),
      "Błędy odczytu lub zapisu: "+Number(progress.failed||0), "Bez lotów: "+Number(progress.no_flights||0)];
    return `<details class="scan-error-details scan-reasons"><summary>Pokrycie i powody odrzucenia${progress.hours===24?" · 24 h":""}</summary>
      <ul>${summary.map(x=>"<li>"+x+"</li>").join("")}</ul>
      <strong>Pasujące wyniki: ${Number(progress.matched||0)}</strong>
      ${reasons.length?"<p>Odrzucone oferty:</p><ul>"+reasons.join("")+"</ul>":"<p>Brak zarejestrowanych odrzuceń.</p>"}
      Liczymy pierwszy powód odrzucenia każdej oferty z ostatniego raportu dla danej kombinacji.
      </details>`;
  }

  async function loadSignals(serial,owner) {
    try {
      const {data,error}=await client.from("radar_signals").select("monitor_id,generation,checked_at,provider,items");
      if(error || serial!==monitorSerial || owner!==user?.id || profile?.status!=="active") return;
      signals=data||[];
      renderSignals();
    } catch { /* Optional data must not prevent opening the main alert list. */ }
  }

  function renderSignals() {
    const target=$("offerMonitor").value, entries=[];
    if(!favoritesOnly && !$("offerSearch").value.trim() && !Number($("offerStarsFilter").value) && !activeDay
      && $("offerFreshnessFilter").value!=="stale") {
      for(const row of signals) {
        const monitor=monitors.find(m=>m.id===row.monitor_id && m.status==="active" && m.queue_generation===row.generation);
        if(!monitor || target && target!==monitor.id || !(Date.parse(row.checked_at)>Date.now()-43200000)) continue;
        for(const item of row.items||[]) {
          const cabin=item.cabin.toUpperCase().replace("-","_");
          if($("offerCabinFilter").value && $("offerCabinFilter").value!==cabin) continue;
          const article=row.provider==="rss";
          const source=article?item.source:row.provider==="calendar"?"Kalendarz Google · SerpApi":"Aviasales · cena z pamięci wyszukiwarki";
          if(!article && (!item.day || item.day<isoDate() || !(item.price>0 && item.price<=monitor.filters.budget_pln))) continue;
          const link=article?item.url:flightSearchUrl(item.origin,item.destination,item.day,item.cabin,item.back);
          if(!/^https:\/\//.test(link)) continue;
          const detail=article?esc(item.title):dateFmt(item.day)+(item.back?" → "+dateFmt(item.back):"")+" · "+money(item.price);
          entries.push(`<article class="health-row">
            <strong>${esc(monitor.name)} · ${esc(airportLabel(item.origin))} → ${esc(airportLabel(item.destination))}</strong>
            <span>${detail}</span><small>${esc(source)} · pobrano ${dateTimeFmt(row.checked_at)}</small>
            <a href="${esc(link)}" target="_blank" rel="noopener noreferrer">${article?"Czytaj artykuł":("Sprawdź w Google · "+esc(CABINS[cabin]))} ↗</a></article>`);
        }
      }
    }
    $("signalTitle").textContent="Potencjalne okazje ("+entries.length+") · do sprawdzenia";
    $("signalList").innerHTML=entries.join("");
    show("signalBox",entries.length>0);
  }

  function sourceMetrics(metrics) {
    if (!metrics?.totals) return '<p class="muted">Statystyki źródeł są chwilowo niedostępne.</p>';
    const t=metrics.totals, g=metrics.google||{}, a=metrics.account, current=metrics.latest||{};
    const num=value=>Number.isFinite(+value) && value!=null ? Number(value).toLocaleString("pl-PL") : "—";
    const strategy={rotation:"nowe terminy",recovery:"trasa z błędami",waiting:"monitor bez ofert",
      direct:"weryfikacja wskazówki",signal:"kalendarz dla wskazówki"};
    const confirmed=a && !["not_free","missing"].includes(current.serpapi) &&
      Number.isInteger(a.limit) && a.limit>0 && Number.isInteger(a.remaining) &&
      a.remaining>=0 && a.remaining<=a.limit && Date.parse(a.at)>Date.now()-86400000;
    const quota=confirmed
      ? `<span>Konto: wykorzystano ${num(a.limit-a.remaining)} z ${num(a.limit)} · pozostało ${num(a.remaining)}</span>
        <small>Stan u dostawcy: ${dateTimeFmt(a.at)}</small>`
      : "<small>Brak potwierdzonego odczytu konta.</small>";
    return `<h3>Źródła · ostatnie 7 dni</h3>
      <div class="source-metrics">
        <section><b>Google Flights</b>
          <span>Skany z odczytem: ${num(g.read)} / ${num(g.scans)}</span>
          <span>Sprawdzenia: ${num(g.checked)} · dopasowania: ${num(g.matches)}</span>
          <small>Wspólne zapytania oszczędziły ${num(g.saved)} dodatkowych sprawdzeń.</small></section>
        <section><b>SerpApi · tylko plan darmowy</b>${quota}
          <span>Próby radaru: ${num(metrics.reserved_day)}/8 w 24 h · ${num(metrics.reserved_month)}/240 w 31 dni</span>
          <span>Wskazówki: ${num(t.calendar_signals)} · potwierdzenia: ${num(t.verified)}</span>
          ${strategy[current.strategy]?"<small>Ostatni wybór: "+esc(strategy[current.strategy])+"</small>":""}
          <small>Radar rezerwuje też próby, których dostawca może nie naliczyć.</small></section>
        <section><b>Travelpayouts · Aviasales</b><span>Udane odczyty: ${num(t.avia_calls)} · ceny dla tras i dat: ${num(t.avia_prices)}</span>
          <span>Wskazówki po filtrach: ${num(t.avia_signals)}</span><small>Ceny orientacyjne, bez potwierdzenia.</small></section>
        <section><b>RSS i czartery</b><span>Artykuły: ${num(t.rss_articles)} · wskazówki: ${num(t.rss_signals)}</span>
          <span>Wysłane alerty czarterowe: ${num(metrics.charters)}</span></section>
      </div>
      <span>Kontrola brakujących alertów: ${num(t.reconciled)} dodano do wysyłki · błędy: ${num(t.errors)}</span>
      <small>Wyniki zawierają powtórki i dopasowania do wielu monitorów. Nowe liczniki działają od wdrożenia.</small>`;
  }

  async function loadPilot(owner) {
    try {
      const [{data:p,error},metrics]=await Promise.all([client.rpc("radar_pilot_admin"),
        Promise.resolve(client.rpc("radar_source_metrics")).catch(()=>({data:null}))]);
      if(owner!==user?.id || profile?.role!=="admin" || profile?.status!=="active") return;
      if(error || !p?.report) throw new Error("Brak bieżącego raportu");
      const r=p.report, last=p.last||{};
      const label=value=>({missing:"brak klucza",idle:"brak tras",ok:"działa",error:"brak odczytu",
        partial:"częściowy odczyt",running:"w trakcie",not_free:"plan niepotwierdzony — wyłączone",paused:"przerwa po blokadzie",
        paused_or_limit:"przerwa lub limit",limit:"limit darmowy"}[value]||"brak danych");
      $("pilotReport").innerHTML=`<section class="health-row">
        <h3>Test źródeł · 7 dni · ${p.complete?"zakończony":"w toku"}</h3>
        <span>${dateTimeFmt(p.start)} – ${dateTimeFmt(p.end)}</span>
        <progress value="${Math.max(0,Math.min(1,(Date.now()-Date.parse(p.start))/604800000))}" max="1"></progress>
        <span>Pomiary: ${metric(r.batches)} · niedokończone: ${metric(r.incomplete)} · alerty lotnicze: ${metric(r.alerts)} · czarterowe: ${metric(r.charters)}</span>
        <span>Google: ${metric(r.google_ok)} odczytów OK / ${metric(r.scans)} skanów · ${metric(r.checked)} kombinacji z powtórkami</span>
        <span>Pomiary ze świeżym katalogiem Rainbow: ${metric(r.rainbow)} · z działającym RSS: ${metric(r.rss_ok)}</span>
        <span>Wskazówki z powtórkami: ${metric(r.signals)} · daty z kalendarza: ${metric(r.calendar_dates)} · potwierdzenia SerpApi: ${metric(r.verified)}</span>
        <small>Ostatni pomiar źródeł dodatkowych: ${dateTimeFmt(last.at)}</small>
        ${last.combinations!=null?`<span>${metric(last.monitors)} monitorów · ${metric(last.combinations)} kombinacji · ${metric(last.calendar_groups)} grup w kalendarzu (plan, nie wykonane zapytania)</span>`:""}
        <span>SerpApi: ${label(last.serpapi)} · Aviasales: ${label(last.aviasales)}</span>
        ${last.match_errors || last.reconcile_errors ? `<span class="scan-health-warning">Ostatni pomiar · błędy zapisu dopasowań: ${Number(last.match_errors||0)} · błędy kontroli alertów: ${Number(last.reconcile_errors||0)}</span>` : ""}
        ${last.at && Date.now()-Date.parse(last.at)>8*3600000 ? '<span class="scan-health-warning">Od ponad 8 godzin nie ma nowego pomiaru źródeł dodatkowych.</span>' : ""}
        <small>Próby wyszukiwania SerpApi w teście: ${metric(r.requests)}.</small>
        ${sourceMetrics(metrics.data)}
        </section>`;
    } catch {
      if(owner===user?.id && profile?.role==="admin") $("pilotReport").textContent="Nie udało się odświeżyć raportu źródeł.";
    }
  }

  async function pairMail(enable) {
    const owner=user?.id;
    const state=$("pairState");
    $("pairMail").disabled=$("stopMail").disabled=true;
    try {
      let template;
      if(enable) {
        const response=await fetch("./mail-relay.txt",{cache:"no-store"});
        if(!response.ok) throw Error();
        template=await response.text();
        if(!template.includes("__PAIR__")) throw Error();
      }
      if(owner!==user?.id || profile?.status!=="active") return;
      const {data,error}=await client.rpc("radar_pair_mail",{p_enable:enable});
      if(owner!==user?.id) return;
      if(error || !data) throw Error();
      if(!enable){state.textContent="Połączenie odłączone.";return;}
      const script=template.replace("__PAIR__",data).replace("__API__",cfg.supabaseUrl.replace(/\/$/,"")).replace("__PUBLIC__",cfg.supabaseAnonKey);
      const a=document.createElement("a");
      a.href=URL.createObjectURL(new Blob([script],{type:"text/plain"}));
      a.download="FlightRadar-prywatny.txt"; a.click(); setTimeout(()=>URL.revokeObjectURL(a.href),30000);
      state.textContent="Skrypt gotowy. Dokończ konfigurację na koncie Google.";
    } catch { state.textContent="Nie udało się zmienić połączenia."; }
    finally { $("pairMail").disabled=$("stopMail").disabled=false; }
  }

  function routePanel(m) {
    const f=m.filters || {};
    const options=codes=>(codes||[]).map(c=>`<option value="${esc(c)}">${esc(airportLabel(c))}</option>`).join("");
    const dates=[];
    for (let d=f.from; d && d<=f.to && dates.length<14; d=addDays(d,1)) dates.push(d);
    return `<details class="route-check"><summary>Sprawdź wyniki konkretnej trasy</summary>
      <p class="field-help">Wybierz trasę i datę. Przy każdym wyniku możesz otworzyć wyszukiwanie w Google Flights. Sprawdź tam cenę, czas i przesiadki.</p>
      <div class="route-fields"><label>Wylot<select>${options(f.origins)}</select></label>
      <label>Cel<select>${options(f.destinations)}</select></label>
      <label>Data wylotu<select>${dates.map(d=>`<option value="${esc(d)}">${dateFmt(d)}</option>`).join("")}</select></label>
      <button type="button" class="secondary" data-diagnose="${esc(m.id)}">Pokaż wyniki</button></div>
      <div role="status"></div></details>`;
  }

  // The same single-adult flight filter as gflights.build_url. No background
  // requests, monitor IDs or user settings are sent when rendering a link.
  function flightSearchUrl(origin, destination, day, cabin, back) {
    const seat = {economy:1,"premium-economy":2,business:3,first:4}[String(cabin).toLowerCase().replace("_","-")];
    if (!Number.isInteger(seat) || ![origin,destination].every(x=>/^[A-Z]{3}$/.test(x)) ||
        ![day,...(back?[back]:[])].every(x=>/^\d{4}-\d{2}-\d{2}$/.test(x)) || (back && back<=day)) return "";
    // Length-prefixed fields are fixed ASCII dates and three-letter codes.
    const bytes = String.fromCharCode;
    const field = (tag, value) => bytes(tag,value.length)+value;
    const leg = (a,b,date) => field(26,field(18,date)+field(106,field(18,a))+field(114,field(18,b)));
    const legs = leg(origin,destination,day)+(back ? leg(destination,origin,back) : "");
    const tfs = btoa(legs + bytes(66,1,1,72,seat,152,1,back?1:2));
    return "https://www.google.com/travel/flights?"+new URLSearchParams({tfs,hl:"pl",gl:"PL",curr:"PLN"});
  }

  function coveragePercent(recent,total) {
    return (100*recent/total).toLocaleString("pl-PL",{maximumFractionDigits:2});
  }

  function coverageNote(progress) {
    if (!progress?.total_count || progress.recent_count == null) return "";
    const total = Number(progress.total_count), recent = Number(progress.recent_count);
    if (recent >= total && !progress.failed) return "";
    const text = recent === 0 && progress.failed
      ? "W ostatnich 24 h nie udało się potwierdzić żadnego wyniku. To nie oznacza braku lotów."
      : recent === 0 ? "Nie ma jeszcze wyników z ostatnich 24 h. Trasy czekają na sprawdzenie."
      : recent < total ? `W ostatnich 24 h sprawdzono ${recent} z ${total} kombinacji. Wyniki są niepełne.`
      : "Część cen nie została odświeżona. Sprawdź szczegóły trasy.";
    return `<p class="field-help${progress.failed?" scan-health-warning":""}">${text}</p>`;
  }

  async function inspectRoute(button) {
    const panel=button.closest("details"), out=panel.querySelector('[role="status"]');
    const fields=[...panel.querySelectorAll("select")];
    const [p_origin,p_destination,p_day]=fields.map(x=>x.value);
    fields.forEach(x=>{x.disabled=true; x.onchange=()=>out.replaceChildren();});
    button.disabled=true;
    out.textContent="Pobieram wynik ostatniego sprawdzenia…";
    try {
      const {data,error}=await client.rpc("radar_route",{p_monitor:button.dataset.diagnose,p_origin,p_destination,p_day});
      if(error) throw error;
      if(!data?.length) {out.textContent="Brak takiej kombinacji w kolejce. Po edycji monitora poczekaj na synchronizację.";return;}
      const reasons={budget:"cena",duration:"czas",stops:"przesiadki",airline:"linia",unconfirmed:"brak potwierdzenia"};
      out.innerHTML=data.map(row=>{
        const r=row.report;
        const search=flightSearchUrl(p_origin,p_destination,p_day,row.cabin,row.back);
        const declined=Object.entries(reasons).filter(([k])=>r?.[k]>0).map(([k,v])=>v+": "+Number(r[k])).join(" · ");
        const result=r?.failed?"Błąd odczytu lub zapisu":!r?"Brak raportu":!Object.keys(r).length?"Brak lotów":
          "Dopasowania: "+Number(r.matched||0)+(declined?" · Odrzucone: "+declined:"");
        return `<div class="health-row"><strong>${esc(CABINS[String(row.cabin).toUpperCase()]||row.cabin)}${row.back?" · powrót "+dateFmt(row.back):""}</strong>
          <span>${esc(result)}${r?.near?" · poza filtrem od "+money(r.near):""}</span>
          <small>Ostatni udany odczyt: ${dateTimeFmt(row.checked)} · ${row.priority?"priorytet":Date.parse(row.due)<=Date.now()?"czeka w kolejce":"kolejne sprawdzenie od "+dateTimeFmt(row.due)}</small>
          ${search?`<a href="${esc(search)}" target="_blank" rel="noopener noreferrer">Sprawdź w Google Flights ↗</a>`:""}</div>`;
      }).join("");
    } catch { out.textContent="Nie udało się odczytać diagnostyki. Spróbuj ponownie."; }
    finally {button.disabled=false;fields.forEach(x=>x.disabled=false);}
  }

  function renderMonitor(m) {
    const f = m.filters || {};
    const cabins = monitorCabins(f);
    const cabinLabel = cabins.map(cabin => CABINS[cabin] || cabin).join(", ");
    const route = `${(f.origins || []).map(airportLabel).join(", ")} → ${(f.destinations || []).map(airportLabel).join(", ")}`;
    const tooLarge = monitorCombinationCount(f) > MAX_MONITOR_COMBINATIONS;
    const nextScan = m.status === "active" ? (!m.next_scan_at || Date.parse(m.next_scan_at) <= Date.now() ? "Czeka na skan" :
      `Następne sprawdzenie od: ${dateTimeFmt(m.next_scan_at)}`) : tooLarge ? `Przekroczono limit ${MAX_MONITOR_COMBINATIONS} kombinacji. Zawęź filtry, zapisz i kliknij „Wznów”.` : "Skan wstrzymany";
    const progress = monitorProgress[m.id];
    const airlineRules = [(f.preferred_airlines || []).length ? `Preferowane: ${(f.preferred_airlines || []).join(", ")}` : "", (f.excluded_airlines || []).length ? `Wykluczone: ${(f.excluded_airlines || []).join(", ")}` : ""].filter(Boolean).join(" · ");
    const durationLabel = f.max_duration_h ? `maks. ${esc(f.max_duration_h)}h` : "bez limitu czasu";
    const dateLabel = f.trip_type === "round_trip" ? `${dateFmt(f.from)}–${dateFmt(f.to)} · powrót ${dateFmt(f.return_from)}–${dateFmt(f.return_to)}` : `${dateFmt(f.from)}–${dateFmt(f.to)}`;
    const clone = `<button data-duplicate="${m.id}" ${occupied()>=2?'disabled title="Limit 2 monitorów"':""}>Duplikuj</button>`;
    if(m.status==="expired") return `<article class="monitor-card"><h3>${esc(m.name)}</h3><div>${esc(route)} · ${esc(dateLabel)}</div><div class="card-actions">${clone}<button data-action="delete" data-id="${m.id}">Usuń</button></div></article>`;
    const info = overview[m.id];
    const percent = progress?.total_count && progress.recent_count!=null ? coveragePercent(progress.recent_count, progress.total_count) : null;
    const meter = m.status==="active" ? `<div class="coverage">
      <div><strong>${info ? "Aktualne oferty: "+Number(info.offers) : "Pobieranie statystyk niedostępne"}</strong>
      ${info?.cheapest ? "<strong>od "+money(info.cheapest)+"</strong>" : ""}</div>
      ${percent!=null ? `<div><span>Pokrycie w 24 h</span><b>${percent}%</b></div><progress aria-label="Pokrycie w 24 godziny" max="${Number(progress.total_count)}" value="${Number(progress.recent_count)}"></progress>`:""}
      ${observationSummary(progress)}${coverageNote(progress)}${nearMiss(info)}</div>` : "";
    return `<article class="monitor-card"><div class="monitor-card-head"><div><h3>${esc(m.name)}</h3><div class="monitor-route">${esc(route)}</div></div><span class="monitor-status ${m.status === "active" ? "status-active" : "status-suspended"}">${m.status === "active" ? "Aktywny" : "Wstrzymany"}</span></div><div class="monitor-info"><div class="monitor-info-row"><span>Klasa</span><strong>${esc(cabinLabel || "—")}</strong></div><div class="monitor-info-row"><span>Daty</span><strong>${esc(dateLabel)}</strong></div><div class="monitor-info-row"><span>Budżet</span><strong>Do ${esc(f.budget_pln ?? "—")} PLN</strong></div><div class="monitor-info-row"><span>Lot</span><strong>${durationLabel} · maks. ${esc(f.max_stops ?? "—")} przesiad.</strong></div><div class="monitor-info-row"><span>Telegram</span><strong>Wszystkie oferty spełniające filtry</strong></div>${airlineRules ? `<div class="monitor-info-row monitor-info-wide"><span>Linie</span><strong>${esc(airlineRules)}</strong></div>` : ""}<div class="monitor-info-row monitor-info-wide"><span>Status skanu</span><strong>${esc(nextScan)}${m.last_scanned_at?" · Ostatnio: "+esc(dateTimeFmt(m.last_scanned_at)):""}</strong></div></div>${meter}${m.status==="active"?routePanel(m):""}${m.status==="active"?scanBreakdown(progress):""}<div class="card-actions">${m.status==="active"?`<button class="open-results" data-open-monitor="${m.id}">Zobacz oferty</button>`:""}${clone}<button data-action="edit" data-id="${m.id}">Edytuj</button><button data-action="pause" ${tooLarge && m.status !== "active" ? "disabled" : ""} data-id="${m.id}" data-status="${m.status}">${m.status === "active" ? "Wstrzymaj" : "Wznów"}</button><button data-action="delete" data-id="${m.id}">Usuń</button></div></article>`;
  }

  function updateRoundTripFields() {
    const roundTrip = $("monitorTripType").value === "round_trip";
    show("roundTripFields", roundTrip);
    ["monitorReturnFrom", "monitorReturnTo"].forEach(id => $(id).required = roundTrip);
    updateDateConstraints();
    updateMonitorEstimate();
  }

  function updateDateConstraints() {
    const today = todayIso();
    const from = $("monitorFrom"), to = $("monitorTo");
    const returnFrom = $("monitorReturnFrom"), returnTo = $("monitorReturnTo");
    if (!from || !to || !returnFrom || !returnTo) return;

    from.min = today;
    to.min = from.value && from.value >= today ? from.value : today;
    to.max = addDays(from.value && from.value >= today ? from.value : today, MAX_MONITOR_DATE_WINDOW_DAYS - 1);

    // A value already loaded from an old monitor must not survive outside the
    // new selectable range. This also keeps the form valid when the calendar
    // rolls past an existing departure date.
    if (from.value && from.value < today) from.value = "";
    if (to.value && to.value < to.min) to.value = "";
    if (to.value && to.value > to.max) to.value = "";
    if (from.value && to.value && to.value < from.value) to.value = from.value;

    const minimumReturn = from.value ? addDays(from.value, 1) : addDays(today, 1);
    returnFrom.min = minimumReturn;
    if (returnFrom.value && returnFrom.value < minimumReturn) returnFrom.value = "";
    returnTo.min = returnFrom.value || minimumReturn;
    returnTo.max = addDays(returnFrom.value || minimumReturn, MAX_MONITOR_DATE_WINDOW_DAYS - 1);
    if (returnTo.value && returnTo.value < returnTo.min) returnTo.value = "";
    if (returnTo.value && returnTo.value > returnTo.max) returnTo.value = "";
  }

  function monitorCombinationCount(f) {
    const {from, to, return_from: returnFrom, return_to: returnTo, trip_type: trip} = f;
    if (!from || !to || from > to) return 0;
    const pairCount = trip === "round_trip"
      ? validRoundTripPairCount(from, to, returnFrom, returnTo)
      : Math.round((Date.parse(to) - Date.parse(from)) / 86400000) + 1;
    return pairCount * (f.origins?.length || 0) * (f.destinations?.length || 0) * monitorCabins(f).length;
  }

  function setupEstimateHelp() {
    const dialog = $("monitorDialog"), help = $("estimateHelp");
    const info = $("estimateInfo"), tip = $("estimateTip");
    let pinned = false;
    function showTip() {
      tip.hidden = false;
      info.setAttribute("aria-expanded", "true");
      const bounds = dialog.getBoundingClientRect();
      const anchor = info.getBoundingClientRect();
      const below = bounds.bottom - anchor.bottom;
      tip.classList.toggle("above", below < tip.offsetHeight && anchor.top - bounds.top > below);
    }
    function hideTip() {
      pinned = false;
      tip.hidden = true;
      info.setAttribute("aria-expanded", "false");
    }
    help.onpointerenter = e => { if (e.pointerType === "mouse") showTip(); };
    help.onpointerleave = () => { if (!pinned && !info.matches(":focus-visible")) hideTip(); };
    info.onfocus = () => { if (info.matches(":focus-visible")) showTip(); };
    info.onblur = hideTip;
    info.onclick = () => {
      if (pinned) return hideTip();
      pinned = true;
      showTip();
    };
    dialog.addEventListener("pointerdown", e => { if (!help.contains(e.target)) hideTip(); });
    dialog.addEventListener("keydown", e => {
      if (e.key === "Escape" && !tip.hidden) {
        e.preventDefault();
        hideTip();
      }
    });
    dialog.addEventListener("close", hideTip);
  }

  function updateMonitorEstimate() {
    const field = $("monitorQueryEstimate");
    const round = $("monitorTripType").value === "round_trip";
    const cabins = [...document.querySelectorAll("input[name='monitorCabin']:checked")].map(input => input.value);
    const total = monitorCombinationCount({
      ...airportSelections, cabins, trip_type: $("monitorTripType").value,
      from: $("monitorFrom").value, to: $("monitorTo").value,
      return_from: $("monitorReturnFrom").value, return_to: $("monitorReturnTo").value
    });
    const over = total > MAX_MONITOR_COMBINATIONS;
    field.classList.toggle("scan-health-warning", over);
    const label = round ? "Kombinacji wylot/powrót" : "Kombinacji do sprawdzenia";
    $("estimateCount").textContent = `${label}: ${total.toLocaleString("pl-PL")} / ${MAX_MONITOR_COMBINATIONS}`;
    const routes = airportSelections.origins.length * airportSelections.destinations.length;
    $("estimateExample").textContent = total
      ? `Trasy × ${round ? "pary dat" : "dni wylotu"} × klasy: ${routes} × ${total / (routes * cabins.length)} × ${cabins.length} = ${total}`
      : round ? "Przykład: 1 trasa × 14 dat wylotu × 14 późniejszych dat powrotu × 1 klasa = 196."
        : "Przykład: 2 trasy × 14 dni wylotu × 1 klasa = 28.";
    const hint = "Zakres dat: maksymalnie 14 dni.";
    $("estimateDetail").textContent = over
      ? "Przekroczono limit. Skróć zakres dat lub wybierz mniej lotnisk albo klas."
      : total ? hint : `${hint} ${!cabins.length ? "Wybierz klasę." : "Wybierz lotniska i daty."}`;
  }

  function openMonitorDialog(monitor = null) {
    editingMonitorId = monitor?.id || null;
    const f = monitor?.filters || {}, r = monitor?.telegram_rules || {};
    $("monitorDialogEyebrow").textContent = editingMonitorId ? "Edycja monitora" : "Nowy monitor";
    $("monitorDialogTitle").textContent = editingMonitorId ? "Zmień własne kryteria" : "Ustaw własne kryteria";
    $("monitorName").value = monitor?.name || "";
    setAirportSelections("origins", f.origins || []); setAirportSelections("destinations", f.destinations || []);
    $("monitorOrigins").value = ""; $("monitorDestinations").value = "";
    $("monitorTripType").value = f.trip_type || "one_way";
    $("monitorFrom").value = f.from || ""; $("monitorTo").value = f.to || "";
    $("monitorReturnFrom").value = f.return_from || ""; $("monitorReturnTo").value = f.return_to || "";
    const selectedCabins = monitor ? monitorCabins(f) : ["ECONOMY"]; document.querySelectorAll("input[name='monitorCabin']").forEach(input => { input.checked = selectedCabins.includes(input.value); }); $("monitorBudget").value = f.budget_pln || "";
    $("monitorDuration").value = f.max_duration_h || ""; $("monitorStops").value = Number.isInteger(f.max_stops) ? f.max_stops : "";
    $("monitorPreferredAirlines").value = (f.preferred_airlines || []).join(", ");
    $("monitorExcludedAirlines").value = (f.excluded_airlines || []).join(", "); $("monitorDirectOnly").checked = Boolean(f.direct_only);
    $("telegramDrop").value = r.drop_percent || 10;
    $("formMessage").textContent = ""; updateRoundTripFields(); $("monitorDialog").showModal();
  }

  async function saveMonitor(e) {
    e.preventDefault(); if (!editingMonitorId && occupied() >= 2) { $("formMessage").textContent = "Limit dwóch monitorów na osobę."; return; }
    const name = $("monitorName").value.trim();
    const origins = [...airportSelections.origins], destinations = [...airportSelections.destinations];
    const trip = $("monitorTripType").value, from = $("monitorFrom").value, to = $("monitorTo").value;
    const returnFrom = $("monitorReturnFrom").value, returnTo = $("monitorReturnTo").value;
    const cabins = [...document.querySelectorAll("input[name='monitorCabin']:checked")].map(input => input.value), budgetRaw = $("monitorBudget").value.trim(), durationRaw = $("monitorDuration").value.trim(), stopsRaw = $("monitorStops").value.trim();
    const dropRaw = $("telegramDrop").value.trim();
    const budget = Number(budgetRaw), maxDuration = durationRaw ? Number(durationRaw) : null, maxStops = Number(stopsRaw), telegramDrop = Number(dropRaw);
    const validIata = values => values.length > 0 && values.every(value => /^[A-Z]{3}$/.test(value) && (!airportDataReady || Boolean(AIRPORTS[value])));
    if (!name) { $("formMessage").textContent = "Podaj nazwę monitoringu."; return; }
    if (!validIata(origins) || !validIata(destinations) || origins.length > 5 || destinations.length > 5) { $("formMessage").textContent = "Wybierz od 1 do 5 lotnisk wylotu i celu z podpowiedzi."; return; }
    const days = from && to ? Math.round((new Date(`${to}T12:00:00`) - new Date(`${from}T12:00:00`)) / 86400000) + 1 : 0;
    if (!from || !to || from > to || days > MAX_MONITOR_DATE_WINDOW_DAYS) { $("formMessage").textContent = "Zakres dat wylotu jest nieprawidłowy (maksymalnie 14 dni)."; return; }
    const returnDays = returnFrom && returnTo ? Math.round((new Date(`${returnTo}T12:00:00`) - new Date(`${returnFrom}T12:00:00`)) / 86400000) + 1 : 0;
    if (trip === "round_trip" && (!returnFrom || !returnTo || returnFrom > returnTo || returnDays > MAX_MONITOR_DATE_WINDOW_DAYS || returnTo <= from)) { $("formMessage").textContent = "Zakres powrotu jest nieprawidłowy (maksymalnie 14 dni i po wylocie)."; return; }
    if (monitorCombinationCount({origins, destinations, from, to, trip_type: trip,
          return_from: returnFrom, return_to: returnTo, cabins}) > MAX_MONITOR_COMBINATIONS) {
      $("formMessage").textContent = "";
      updateMonitorEstimate();
      $("monitorQueryEstimate").focus();
      $("monitorQueryEstimate").scrollIntoView({block:"center"});
      return;
    }
    if (!cabins.length || cabins.length > 4 || !budgetRaw || !stopsRaw || !dropRaw || !Number.isFinite(budget) || budget <= 0 || (durationRaw && (!Number.isFinite(maxDuration) || maxDuration <= 0)) || !Number.isInteger(maxStops) || maxStops < 0 || maxStops > 9 || !Number.isFinite(telegramDrop) || telegramDrop < 1 || telegramDrop > 50) { $("formMessage").textContent = "Wybierz co najmniej jedną klasę i uzupełnij wymagane kryteria. Maksymalny czas możesz pozostawić pusty, aby nie ograniczać długości połączenia."; return; }
    const excludedAirlines = csv($("monitorExcludedAirlines").value);
    const preferredAirlines = csv($("monitorPreferredAirlines").value);
    const f = { origins, destinations, from, to, trip_type: trip, return_from: trip === "round_trip" ? returnFrom : null, return_to: trip === "round_trip" ? returnTo : null, cabins, cabin: cabins[0], budget_pln: budget, max_duration_h: maxDuration, max_stops: maxStops, preferred_airlines: preferredAirlines, direct_only: $("monitorDirectOnly").checked, excluded_airlines: excludedAirlines };
    const r = { min_stars: 3, drop_percent: telegramDrop, immediate_new_low: true };
    const payload = { name, filters: f, app_rules: { min_stars: 1 }, telegram_rules: r, expires_at: f.to || null };
    let result;
    try {
      const original = monitors.find(m=>m.id===editingMonitorId);
      const changed = !original || Object.keys(f).some(k=>JSON.stringify(original.filters?.[k]??null)!==JSON.stringify(f[k]??null));
      const refreshed = changed ? { ...payload, last_scanned_at: null, next_scan_at: new Date().toISOString() } : payload;
      result = editingMonitorId
        ? await client.from("monitors").update(refreshed).eq("id", editingMonitorId).eq("user_id", user.id).select("id").maybeSingle()
        : await client.from("monitors").insert({ ...payload, user_id: user.id }).select("id").single();
    } catch (error) {
      $("formMessage").textContent = `Nie udało się zapisać: ${error.message || "błąd połączenia"}`;
      return;
    }
    if (result.error) { $("formMessage").textContent = result.error.message; return; }
    if (editingMonitorId && !result.data?.id) { $("formMessage").textContent = "Nie znaleziono tego monitora albo nie masz do niego dostępu."; return; }
    $("formMessage").textContent = "Zapisano.";
    $("monitorDialog").close(); $("monitorForm").reset(); editingMonitorId = null; await loadMonitors(); await loadOffers(true);
  }
  async function updateMonitor(id, patch) { const update = patch.status === "active" ? { ...patch, last_scanned_at: null, next_scan_at: new Date().toISOString() } : patch; try { const { error } = await client.from("monitors").update(update).eq("id", id).eq("user_id", user.id); if (error) throw error; await loadMonitors(); await loadOffers(true); } catch (error) { alert(`Nie udało się zmienić monitora: ${error.message || "błąd połączenia"}`); } }
  async function deleteMonitor(id) { if (!confirm("Usunąć ten monitoring?")) return; try { const { error } = await client.from("monitors").delete().eq("id", id).eq("user_id", user.id); if (error) throw error; await loadMonitors(); await loadOffers(true); } catch (error) { alert(`Nie udało się zmienić monitora: ${error.message || "błąd połączenia"}`); } }

  async function loadOffers(reset = true) {
    // Do not rely on PostgREST's nested relationship response here. Depending
    // on the schema cache/RLS state it can return the match while leaving the
    // related offer as null. Fetch the two tables explicitly and join in the
    // browser using the guaranteed foreign key.
    if (offersLoading) { if (reset) queuedOfferReset = true; return; }
    const requestOwner = user?.id;
    offersLoading = true;
    const button = $("loadMoreOffersButton");
    button.disabled = true;
    if (reset) { offerOffset = 0; offers = []; priceHistory = {}; }
    const from = offerOffset;
    const to = from + OFFER_PAGE_SIZE - 1;
    const target = $("offerMonitor").value;
    $("favoritesOnly").setAttribute("aria-pressed",String(favoritesOnly));
    $("favoritesOnly").textContent = favoritesOnly ? "♥ Ulubione" : "♡ Ulubione";
    const days = overview[target]?.calendar || [];
    if (!days.some(x=>x.day===activeDay)) activeDay="";
    $("fareCalendar").innerHTML = days.length ? `<details ${activeDay?"open":""}><summary>Najniższe ceny według dnia wylotu</summary>
      <p class="field-help">Aktualne ceny całego monitora, przed dodatkowymi filtrami.</p><div class="fare-days">
      ${days.map(x=>`<button type="button" aria-pressed="${x.day===activeDay}" data-day="${esc(x.day)}">${dateFmt(x.day)}<strong>${money(x.best)}</strong></button>`).join("")}</div></details>`:"";
    $("fareCalendar").querySelectorAll("[data-day]").forEach(b=>b.onclick=()=>{
      activeDay=activeDay===b.dataset.day?"":b.dataset.day;loadOffers(true);
    });
    const displayQuery = String($("offerSearch")?.value || "").trim();
    const displayCabin = $("offerCabinFilter")?.value || "";
    const displayStars = Number($("offerStarsFilter")?.value || 0);
    const displayFreshness = $("offerFreshnessFilter")?.value || "fresh";
    const displaySort = $("offerSort")?.value || "newest";
    const airportCodes = airportCodesForQuery(displayQuery);
    try {
      // The RPC applies monitor filters before pagination. The compatibility
      // path below remains available while an older database is deploying the
      // migration, but production never paginates invalid matches first.
      const args = {
        p_limit: OFFER_PAGE_SIZE,
        p_offset: from,
        p_query: displayQuery,
        p_cabin: displayCabin,
        p_min_stars: displayStars,
        p_freshness: displayFreshness,
        p_sort: displaySort,
        p_airport_codes: airportCodes,
      };
      let current = await client.rpc("radar_offers", {...args, p_monitor:target||null,p_day:activeDay||null,p_saved:favoritesOnly});
      if (current.error && !target && !favoritesOnly && !activeDay && ["PGRST202","42883"].includes(current.error.code))
        current=await client.rpc("get_my_offer_matches",args);
      if (user?.id !== requestOwner || queuedOfferReset) return;
      if (current.error && (target || favoritesOnly || activeDay || !["PGRST202","42883"].includes(current.error.code))) {
        $("offerList").textContent="Nie udało się odczytać wyników. Spróbuj odświeżyć.";
        $("offerCount").textContent=""; show("loadMoreOffersButton",false); return;
      }
      if (!current.error) {
        const page = (current.data || []).map(row => ({
          id: row.match_id,
          bookmarked: row.bookmarked, other_min: row.other_min, total_count:row.total_count,
          monitor_id: row.monitor_id,
          offer_id: row.offer_id,
          stars: row.stars,
          feedback: row.feedback,
          notified_at: row.notified_at,
          updated_at: row.updated_at,
          flight_offers: {
            id: row.offer_id,
            fingerprint: row.fingerprint,
            source: row.source,
            route: row.route,
            origin: row.origin,
            destination: row.destination,
            travel_date: row.travel_date,
            return_date: row.return_date,
            trip_type: row.trip_type,
            cabin: row.cabin,
            airline: row.airline,
            airline_name: row.airline_name,
            price_pln: row.price_pln,
            duration_minutes: row.duration_minutes,
            stops: row.stops,
            aircraft: row.aircraft,
            link: row.link,
            tags: row.tags,
            raw: row.raw,
            last_seen_at: row.last_seen_at,
            verification_status: row.verification_status,
            verification_note: row.verification_note,
          },
        }));
        const offerIds = [...new Set(page.map(match => match.offer_id).filter(Boolean))];
        if (offerIds.length) {
          const [history,delivery] = await Promise.all([
            client.rpc("offer_price_history_for_user", { p_offer_ids: offerIds }),
            client.rpc("radar_delivery",{p_ids:page.map(m=>m.id)})
          ]);
          let { data: historyRows, error: historyError } = history;
          for(const m of page) m.deliveries=delivery.error?null:(delivery.data||[]).filter(d=>d.match_id===m.id);
          if (historyError) ({ data: historyRows, error: historyError } = await client.from("offer_price_history").select("offer_id,price_pln,observed_at").in("offer_id", offerIds).order("observed_at", { ascending: false }).limit(600));
          if (user?.id !== requestOwner || queuedOfferReset) return;
          if (!historyError) for (const row of historyRows || []) (priceHistory[row.offer_id] ||= []).push(row);
        }
        offers = reset ? page : [...offers, ...page];
        offerOffset += page.length;
        offersHaveMore = page.length === OFFER_PAGE_SIZE && (page[0].total_count==null || offerOffset<page[0].total_count);
        show("loadMoreOffersButton", offersHaveMore);
        renderOffers();
        const last = offers.map(m=>m.flight_offers.last_seen_at).filter(Boolean).sort().pop();
        const telegramStatus = telegramConnectionReady ? "✅ Telegram połączony" : "⚠️ Telegram niepołączony — otwórz bota i wyślij /start";
        $("statusStrip").innerHTML = `<span>🔎 <strong>Ostatnia oferta:</strong> ${last ? new Date(last).toLocaleString("pl-PL") : "brak aktualnych ofert"}</span><span>⏱ Plan: 4 skany na dobę + wznowienia</span><span>${telegramStatus}</span>`;
        return;
      }
      const { data: matches, error: matchError } = await client.from("user_matches")
        .select("id, monitor_id, offer_id, stars, feedback, notified_at, updated_at")
        .eq("user_id", user.id)
        .eq("visible", true)
        .order("updated_at", { ascending: false })
        .range(from, to);
      if (matchError) throw matchError;
      const matchRows = matches || [];
      const offerIds = [...new Set(matchRows.map(match => match.offer_id).filter(Boolean))];
      let offerRows = [];
      if (offerIds.length) {
        const modern = await client.from("flight_offers")
          .select("id,fingerprint,route,origin,destination,travel_date,return_date,trip_type,airline,airline_name,price_pln,cabin,duration_minutes,stops,aircraft,link,source,tags,raw,last_seen_at,verification_status,verification_note")
          .in("id", offerIds);
        if (modern.error && /verification_status|verification_note|column/i.test(modern.error.message || "")) {
          // Compatibility with databases that have not run the additive
          // quality migration yet.
          const legacy = await client.from("flight_offers")
            .select("id,fingerprint,route,origin,destination,travel_date,return_date,trip_type,airline,airline_name,price_pln,cabin,duration_minutes,stops,aircraft,link,source,tags,raw,last_seen_at")
            .in("id", offerIds);
          if (legacy.error) throw legacy.error;
          offerRows = legacy.data || [];
        } else {
          if (modern.error) throw modern.error;
          offerRows = modern.data || [];
        }
      }
      if (offerIds.length) {
        let { data: historyRows, error: historyError } = await client.rpc("offer_price_history_for_user", { p_offer_ids: offerIds });
        // Compatibility fallback while the additive database migration is
        // rolling out. The RPC keeps at most 30 rows per offer, unlike the
        // old global limit which favored the most frequently changing fares.
        if (historyError) ({ data: historyRows, error: historyError } = await client.from("offer_price_history").select("offer_id,price_pln,observed_at").in("offer_id", offerIds).order("observed_at", { ascending: false }).limit(600));
        if (user?.id !== requestOwner || queuedOfferReset) return;
        if (!historyError) for (const row of historyRows || []) (priceHistory[row.offer_id] ||= []).push(row);
      }
      if (user?.id !== requestOwner || queuedOfferReset) return;
      const byId = new Map(offerRows.map(offer => [offer.id, offer]));
      const page = matchRows.map(match => ({ ...match, flight_offers: byId.get(match.offer_id) || null }));
      offers = reset ? page : [...offers, ...page];
      offerOffset += matchRows.length;
      offersHaveMore = matchRows.length === OFFER_PAGE_SIZE;
      show("loadMoreOffersButton", offersHaveMore);
      renderOffers();
      const last = offers[0]?.updated_at;
      const telegramStatus = telegramConnectionReady ? "✅ Telegram połączony" : "⚠️ Telegram niepołączony — otwórz bota i wyślij /start";
      $("statusStrip").innerHTML = `<span>🔎 <strong>Ostatnia oferta:</strong> ${last ? new Date(last).toLocaleString("pl-PL") : "brak aktualnych ofert"}</span><span>⏱ Plan: 4 skany na dobę + wznowienia</span><span>${telegramStatus}</span>`;
    } finally {
      offersLoading = false;
      button.disabled = false;
      if (queuedOfferReset) {
        queuedOfferReset = false;
        if (user && profile?.status === "active") await loadOffers(true);
      }
    }
  }
  // Update ages without collapsing diagnostics or resetting the current page.
  setInterval(()=>{
    if(document.hidden || !user || profile?.status!=="active") return;
    if(!$("adminView").classList.contains("hidden") && profile.role==="admin") refreshAdminHealth();
    if(offersLoading) return;
    renderSignals();
    const cards=$("offerList").querySelectorAll("[data-age]");
    const loaded=new Map(offers.map(m=>[m.id,offerData(m)]));
    for(const span of cards){
      const o=loaded.get(span.dataset.age);
      if(!o) continue;
      if($("offerFreshnessFilter").value==="fresh" && !isOfferVerified(o)) {renderOffers();break;}
      span.textContent=ageLabel(o);
      span.classList.toggle("scan-health-warning",isOfferStale(o)||Date.now()-Date.parse(o.last_seen_at)>=21600000);
    }
  },30000);
  function scheduleOffersReload() {
    renderSignals();
    clearTimeout(offerReloadTimer);
    offerReloadTimer = setTimeout(() => loadOffers(true), 250);
  }
  function renderOffers() {
    renderSignals();
    const query = String($("offerSearch")?.value || "").trim().toLowerCase();
    const cabin = $("offerCabinFilter")?.value || "";
    const minStars = Number($("offerStarsFilter")?.value || 0);
    const freshness = $("offerFreshnessFilter")?.value || "fresh";
    const sort = $("offerSort")?.value || "newest";
    const filtered = offers.filter(match => {
      const offer = offerData(match);
      if (!offer.route || !offer.travel_date || !offer.airline_name || !Number.isFinite(Number(offer.price_pln)) || Number(offer.price_pln) <= 0) return false;
      const monitor = monitors.find(item => item.id === match.monitor_id);
      const budget = Number(monitor?.filters?.budget_pln);
      if (!monitor || !Number.isFinite(budget) || budget <= 0 || Number(offer.price_pln) > budget) return false;
      const stale = isOfferStale(offer);
      const verified = isOfferVerified(offer);
      // "Aktualna" means that the complete itinerary was verified, not merely
      // that Google returned a card. Pending/partial reads must never look
      // like confirmed prices in the default view.
      if (freshness === "fresh" && !verified) return false;
      if (freshness === "stale" && !stale) return false;
      const haystack = `${offer.route || ""} ${routeName(offer.route)} ${offer.airline_name || ""} ${offer.source || ""}`.toLowerCase();
      const normalizedCabin = String(offer.cabin || "").replace("-", "_");
      return (!query || fold(haystack).includes(fold(query))) && (!cabin || normalizedCabin === cabin) && Number(match.stars || 0) >= minStars;
    }).sort((a, b) => {
      const ao = offerData(a), bo = offerData(b);
      // These modes are ranked across all matching offers by SQL before pagination.
      if (sort === "fastest" || sort === "value") return 0;
      if (sort === "price") return Number(ao.price_pln || Infinity) - Number(bo.price_pln || Infinity);
      if (sort === "stars") return Number(b.stars || 0) - Number(a.stars || 0) || Number(ao.price_pln || Infinity) - Number(bo.price_pln || Infinity);
      return new Date(b.updated_at || 0) - new Date(a.updated_at || 0);
    });
    $("offerCount").textContent = offers.length ? `Pokazano ${filtered.length} z ${offers[0].total_count ?? offers.length}` : "";
    $("offerList").innerHTML = filtered.length ? filtered.map(renderOffer).join("") : `<div class="empty">${favoritesOnly ? "Nie ma ulubionych dla tych filtrów. Wybierz ♡ Zapisz przy ofercie." : !monitors.length ? "Nie masz jeszcze monitora. W zakładce Moje monitory wybierz + Nowy." : "Nie ma ofert dla tych filtrów widoku. W Moich monitorach sprawdzisz, ile tras skaner już sprawdził."}</div>`;
    document.querySelectorAll("[data-feedback]").forEach(btn => btn.onclick = () => sendFeedback(btn.dataset.feedback, btn.dataset.match));
    if (!filtered.length && !favoritesOnly) {
      for (const m of monitors.filter(m=>m.status==="active" && (!$("offerMonitor").value || m.id===$("offerMonitor").value))) {
        const info=overview[m.id], report=scanBreakdown(monitorProgress[m.id]);
        if (info && !info.offers && report) $("offerList").insertAdjacentHTML("beforeend",
          `<article class="monitor-card"><strong>${esc(m.name)}</strong>${coverageNote(monitorProgress[m.id])}${nearMiss(info)}${report.replace("<details ","<details open ")}</article>`);
      }
    }
    $("offerList").querySelectorAll("[data-recheck]").forEach(b=>b.onclick=async()=>{
      const out=b.nextElementSibling;
      b.disabled=true;
      try {
        const {data,error}=await client.rpc("radar_recheck",{p_match:b.dataset.recheck});
        if(error) throw error;
        out.textContent=data==="queued"?"Dodano priorytet. To nadal cena z ostatniego odczytu.":
          data==="cooldown"?"Można zlecić jedno sprawdzenie na monitor co 10 minut.":"Ta trasa nie jest już w kolejce monitora.";
        if(data==="queued") b.textContent="W kolejce";
        else b.disabled=false;
      } catch { b.disabled=false;out.textContent="Nie udało się dodać do kolejki."; }
    });
    document.querySelectorAll("[data-bookmark]").forEach(b=>b.onclick=async()=>{
      const m=offers.find(m=>m.id===b.dataset.bookmark);
      if (!m) return;
      b.disabled=true;
      const result=await client.rpc("radar_bookmark",{p_id:m.id,p_saved:!m.bookmarked});
      b.disabled=false;
      if(result.error || !result.data) return alert("Nie zapisano zmiany. Spróbuj ponownie.");
      m.bookmarked=!m.bookmarked;
      if(favoritesOnly) await loadOffers(true); else renderOffers();
    });
  }
  // Match the database's per-offer window on the compatibility path as well.
  function isOfferVerified(offer) {
    return offer.verification_status === "verified" && Date.parse(offer.last_seen_at) > Date.now()-86400000;
  }
  function isOfferStale(offer) {
    return offer.verification_status === "stale" || (offer.verification_status === "verified" && !isOfferVerified(offer));
  }
  function renderPriceHistory(offer) {
    const rows = (priceHistory[offer.id] || []).filter(row => Number(row.price_pln) > 0).slice(0, 12).reverse();
    if (!rows.length) return "";
    const prices = rows.map(row => Number(row.price_pln));
    const min = Math.min(...prices), max = Math.max(...prices), span = Math.max(1, max - min);
    const bars = rows.map(row => {
      const level = Math.max(1, Math.min(10, Math.round(((Number(row.price_pln) - min) / span) * 9) + 1));
      return `<span class="price-history-bar" data-level="${level}" title="${Number(row.price_pln).toLocaleString("pl-PL")} PLN"></span>`;
    }).join("");
    const trend = prices[prices.length - 1] < prices[0] ? "↓ taniej" : prices[prices.length - 1] > prices[0] ? "↑ drożej" : "→ bez zmiany";
    return `<div class="price-history"><span>Historia ceny: ${min.toLocaleString("pl-PL")}–${max.toLocaleString("pl-PL")} PLN · ${trend}</span><span class="price-history-bars" aria-label="Historia ceny">${bars}</span></div>`;
  }
  function alertHistory(match) {
    const rows=match.deliveries;
    const latest=rows?.[0];
    const label={sent:"wysłano",retry:"do ponowienia",pending:"w kolejce",sending:"wysyłanie",dead:"błąd wysyłki"};
    const fallback=match.notified_at?"ostatnia wysyłka: "+dateTimeFmt(match.notified_at):
      rows?"brak zapisanej wysyłki":"historia niedostępna";
    const line=r=>`${label[r.state]||"brak danych"} · ${money(r.price)}${r.delivered?" · "+dateTimeFmt(r.delivered):""}`;
    if(!latest) return `<span class="delivery-note">Telegram: ${esc(fallback)}</span>`;
    return `<details class="delivery-note"><summary>Telegram: ${esc(line(latest))}</summary>
      ${rows.map(r=>`<div>${esc(line(r))}</div>`).join("")}</details>`;
  }
  function ageLabel(o) {
    const min=Math.max(0,Math.floor((Date.now()-Date.parse(o.last_seen_at))/60000));
    if(!Number.isFinite(min)) return "Brak czasu odczytu";
    const age=min<1?"przed chwilą":min<60?min+" min temu":min<1440?Math.floor(min/60)+" godz. temu":Math.floor(min/1440)+" d temu";
    return (isOfferStale(o)?"Cena historyczna":min>=360?"Starsza cena":"Odczyt")+" · "+age;
  }
  function renderOffer(m) {
    const o = offerData(m);
    const raw = o.raw && typeof o.raw === "object" ? o.raw : {};
    const leg = value => value == null || value === "" || !Number.isFinite(Number(value)) ? "—" : `${Math.floor(Number(value))}h ${Math.round((Number(value) % 1) * 60).toString().padStart(2, "0")}m`;
    const stops = value => value == null || value === "" || !Number.isFinite(Number(value)) ? "? przes." : (Number(value) === 0 ? "bez przesiadek" : `${Number(value)} przes.`);
    const isVerifiedRoundTrip = o.return_date && raw.round_trip_verified && raw.return_duration_h != null;
    const stale = isOfferStale(o);
    const tags = [...(o.tags || []), ...(stale ? ["Cena niepotwierdzona"] : []), ...(o.verification_status === "pending_return" ? ["Powrót do potwierdzenia"] : []), ...(o.verification_status === "pending_verification" ? ["Do potwierdzenia"] : [])].filter((tag, index, all) => all.indexOf(tag) === index).map(tag => `<span class="tag">${esc(tag)}</span>`).join("");
    const dates = o.return_date ? `${dateFmt(o.travel_date)} → ${dateFmt(o.return_date)}` : dateFmt(o.travel_date);
    const journeyRows = isVerifiedRoundTrip
      ? `<div class="offer-info-row"><span>Wylot</span><strong>${esc(leg(raw.outbound_duration_h))} · ${esc(stops(raw.outbound_stops))}</strong></div><div class="offer-info-row"><span>Powrót</span><strong>${esc(leg(raw.return_duration_h))} · ${esc(stops(raw.return_stops))}</strong></div>`
      : `<div class="offer-info-row"><span>Podróż</span><strong>${esc(leg(o.duration_minutes ? Number(o.duration_minutes) / 60 : null))} · ${esc(stops(o.stops))}</strong></div>`;
    return `<article class="offer-card"><div class="offer-card-head"><div class="offer-card-title"><div class="stars" aria-label="Ocena: ${m.stars || 1} na 5">${"⭐".repeat(m.stars || 1)}</div><div class="route">${esc(routeName(o.route))}</div></div><div class="price">${Number(o.price_pln || 0).toLocaleString("pl-PL")} PLN</div></div><div class="offer-info"><div class="offer-info-row"><span>Linia</span><strong>${esc(o.airline_name || "—")}</strong></div><div class="offer-info-row"><span>Klasa</span><strong>${esc(CABINS[o.cabin] || o.cabin || "—")}</strong></div><div class="offer-info-row offer-info-wide"><span>Termin</span><strong>${esc(dates)}</strong></div>${journeyRows}<div class="offer-info-row"><span>Samolot</span><strong>${o.aircraft ? `🛫 ${esc(o.aircraft)}` : "—"}</strong></div><div class="offer-info-row"><span>Źródło</span><strong>${esc(String(o.source || "—").replace(" (cena na żywo)", ""))} · odczyt: ${esc(dateTimeFmt(o.last_seen_at))}</strong></div></div>${tags ? `<div class="tags">${tags}</div>` : ""}${renderPriceHistory(o)}
      <div class="price-check"><span data-age="${esc(m.id)}" class="${isOfferStale(o)||Date.now()-Date.parse(o.last_seen_at)>=21600000?"scan-health-warning":""}">${ageLabel(o)}</span>
        ${String(o.source||"").includes("Google")?`<button type="button" class="secondary" data-recheck="${esc(m.id)}">Sprawdź w kolejnym skanie</button>`:""}
        <span role="status"></span></div>${alertHistory(m)}
      ${isOfferVerified(o)&&m.other_min?`<p class="comparison">Najtańszy inny termin na tej trasie w tej klasie: ${money(m.other_min)} · ${o.price_pln==m.other_min?"ta sama cena":money(Math.abs(o.price_pln-m.other_min))+(o.price_pln<m.other_min?" drożej":" taniej")}</p>`:""}
      <div class="card-actions"><button data-bookmark="${m.id}" aria-pressed="${Boolean(m.bookmarked)}">${m.bookmarked?"♥ Zapisano":"♡ Zapisz"}</button><button data-feedback="buy" data-match="${m.id}">👍 Kupiłbym</button><button data-feedback="expensive" data-match="${m.id}">💸 Za drogo</button><button data-feedback="skip" data-match="${m.id}">🙅 Nie</button></div><a href="${safeHref(o.link)}" target="_blank" rel="noopener noreferrer">${String(o.source || "").includes("Google") && !raw.purchase_link_verified ? "Sprawdź cenę w Google Flights" : "Otwórz ofertę"} →</a></article>`;
  }
  async function sendFeedback(verdict, matchId) { const { error } = await client.from("feedback").upsert({ user_id: user.id, match_id: matchId, verdict }, { onConflict: "user_id,match_id" }); if (error) { alert(error.message); return; } const updated = await client.from("user_matches").update({ feedback: verdict }).eq("id", matchId).eq("user_id", user.id); if (updated.error) { alert(updated.error.message); return; } const label = { buy: "Kupiłbym", expensive: "Za drogo", skip: "Pominięto" }[verdict] || verdict; alert(`Zapisano: ${label}`); }
  async function signInWithTelegram() {
    const button = $("telegramLoginButton");
    if (!window.Telegram?.Login?.auth) { message("Nie udało się załadować logowania Telegram. Odśwież stronę."); return; }
    const clientId = Number(cfg.telegramClientId || "8897966422");
    if (!Number.isInteger(clientId) || clientId <= 0) { message("Brak prawidłowej konfiguracji logowania Telegram."); return; }
    button.disabled = true;
    message("Potwierdź logowanie w oknie Telegrama…");
    window.Telegram.Login.auth({ client_id: clientId, scope: ["profile", "write"], lang: "pl" }, async result => {
      try {
        if (!result?.id_token) throw new Error(result?.error || "Logowanie zostało anulowane.");
        const inviteToken = new URLSearchParams(location.search).get("invite") || "";
        const response = await fetch(`${cfg.supabaseUrl}/functions/v1/telegram-auth`, {
          method: "POST",
          headers: { "Content-Type": "application/json", apikey: cfg.supabaseAnonKey },
          body: JSON.stringify({ id_token: result.id_token, invite_token: inviteToken })
        });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(body.error || "Nie udało się zweryfikować logowania Telegram.");
        const { error } = await client.auth.signInWithPassword({ email: body.email, password: body.password });
        if (error) throw error;
      } catch (error) {
        message(`Nie udało się zalogować przez Telegram: ${error.message || "błąd logowania"}`);
      } finally {
        button.disabled = false;
      }
    });
  }
  async function syncTelegramConnection() {
    const metadata = user.user_metadata || {};
    const telegramId = String(metadata.id || metadata.sub || "").trim();
    if (!telegramId) { telegramConnectionReady = false; return false; }
    const username = String(metadata.preferred_username || metadata.username || "").trim();
    const { data, error } = await client.rpc("sync_telegram_connection", { telegram_chat_id: telegramId, telegram_username: username });
    telegramConnectionReady = !error && data === true;
    if (error) console.warn("Nie udało się zsynchronizować Telegrama", error.message);
    return telegramConnectionReady;
  }

  let healthUsers=[], healthBusy=false;
  async function refreshAdminHealth() {
    if(healthBusy || profile?.role!=="admin" || !user) return;
    const owner=user.id;
    healthBusy=true;
    try {
      await loadScanStatus();
      const [health,delivery] = await Promise.all([client.rpc("radar_admin"),client.rpc("admin_delivery_summary")]);
      if (user?.id!==owner || profile?.role!=="admin") return;
      renderDeliverySummary(delivery);
      loadPilot(owner);
      renderAdminHealth(healthUsers,health.data,scanHistoryRows);
    } finally { healthBusy=false; }
  }
  function renderDeliverySummary(delivery) {
    if (!delivery.error && delivery.data) {
      const summary = delivery.data;
      $("deliverySummary").innerHTML = `<strong>Telegram</strong>${adminNumbers([
        ["W kolejce",summary.pending],["Wysłane · 24 h",summary.sent_24h],["Nieudane",summary.failed]])}`;
    } else {
      $("deliverySummary").textContent = "Telegram: nie udało się pobrać stanu dostarczania.";
    }
  }
  async function loadAdmin() {
    const { data, error } = await client.from("profiles").select("id,email,display_name,telegram_user_id,status,role,last_seen_at,created_at").order("created_at"); if (error) throw error;
    const users = data || [];
    const labels = {active:"Aktywne", suspended:"Zawieszone", pending:"Oczekujące", deleted:"Usunięte"};
    $("seatCount").textContent = `Aktywne konta: ${users.filter(x => x.status === "active").length} / 10`;
    $("userList").innerHTML = users.map(u => `<div class="user-row">
      <span><strong>${esc(u.display_name || u.email || "Telegram użytkownik")}</strong><br>
      <small class="muted">Telegram ID: ${esc(u.telegram_user_id || "—")}</small></span>
      <span class="status-${esc(u.status)}">${esc(labels[u.status] || "Nieznany")}</span>
      <div class="user-controls">${u.id === user.id ? "<span class='muted'>Twoje konto</span>" :
        `<button class="secondary" data-user="${u.id}" data-status="${u.status}" data-action="toggle-user">${u.status === "active" ? "Zawieś" : "Aktywuj"}</button>
         <button class="danger" data-user="${u.id}" data-action="delete-user">Usuń</button>`}</div>
    </div>`).join("");

    document.querySelectorAll("[data-action='toggle-user']").forEach(btn => btn.onclick = async () => { const next = btn.dataset.status === "active" ? "suspended" : "active"; const result = await client.rpc("set_profile_status", { target_id: btn.dataset.user, next_status: next }); if (result.error || result.data !== true) alert(result.error?.message || "Nie zmieniono statusu."); else await loadAdmin(); });
    document.querySelectorAll("[data-action='delete-user']").forEach(btn => btn.onclick = async () => { if (!confirm("Usunąć konto, jego monitory i alerty? Tego nie można cofnąć.")) return; const result = await client.rpc("admin_delete_profile", { target_id: btn.dataset.user }); if (result.error || result.data !== true) alert(result.error?.message || "Nie usunięto konta."); else await loadAdmin(); });
    $("inviteButton").onclick = createInvite;
    // Older versions of admin-scan ignore failed_only and force a full scan.
    // Enable selective controls only after the Edge deployment is verified.
    const selective = cfg.selectiveScans === true;
    setScanAccess(false);
    show("scanUpgrade",!selective);
    $("scanDueButton").onclick = () => selective && requestImmediateScan(false);
    $("scanErrorsButton").onclick = () => selective && requestImmediateScan(false,true);
    $("scanFullButton").onclick = () => requestImmediateScan(true);
    healthUsers=users;
    await refreshAdminHealth();
  }
  const metric = value => value == null || !Number.isFinite(Number(value)) ? "—" : Number(value).toLocaleString("pl-PL");
  const adminNumbers = entries => `<dl class="admin-numbers">${entries.map(([key,value]) =>
    `<div><dt>${esc(key)}</dt><dd>${metric(value)}</dd></div>`).join("")}</dl>`;
  function renderAdminHealth(users, stats, scans) {
    if (!Array.isArray(stats?.rows)) {
      $("liveQueue").textContent="Nie udało się pobrać stanu kolejki.";
      $("scannerDetails").replaceChildren();
      $("monitorHealth").replaceChildren();
      return;
    }
    const completed = Number(stats.completed_24h ?? NaN);
    const pending = Number(stats.due_unique ?? NaN);
    const rate = completed / 24;
    const hours = Math.ceil(pending / rate);
    const src = stats.sources || {}, timer=stats.timer || {};
    const unavailable = ["unavailable","blocked"].includes(src.google) || ["error","blocked"].includes(scans[0]?.status) ||
      (src.at && Date.now()-Date.parse(src.at)>24*3600000);
    const eta = pending === 0 ? "brak zaległości" : !scanAllowed || unavailable || !Number.isFinite(hours) || hours <= 0
      ? "brak prognozy" : hours < 48 ? "ok. "+hours+" godz." : "ok. "+Math.ceil(hours/24)+" dni";
    const sourceLabel = {ok:"działa",running:"trwa odczyt",error:"błąd",blocked:"blokada",partial:"częściowo",idle:"brak zapytań",unavailable:"brak czytelnej odpowiedzi · kolejka zachowana"};
    const feeds = Object.entries(src.rss||{}).map(([name,ok])=>esc(name)+": "+(ok?"OK":"błąd")).join(" · ");
    const retries = Object.entries(src.rss_retry||{}).map(([name,state])=>esc(name)+": "+
      (state.until*1000>Date.now() ? "najwcześniej "+dateTimeFmt(state.until*1000) : "przy kolejnym skanie")).join(" · ");
    const late = !timer.tick || (timer.waiting && Date.now()-Date.parse(timer.tick)>180000) || Date.now()-Date.parse(timer.tick)>25*60000;
    const active=new Set(stats.rows.map(m=>m.user_id));
    const withOffers=new Set(stats.rows.filter(m=>m.found>0).map(m=>m.user_id));
    const empty=stats.rows.filter(m=>Number(m.found)===0);
    const byAttention=[...stats.rows].sort((a,b)=>Number(a.found>0)-Number(b.found>0) ||
      Number(b.failed||0)-Number(a.failed||0) || Number(b.unchecked||0)-Number(a.unchecked||0));
    const waiting=stats.rows.reduce((n,m)=>n+Number(m.due||0),0);
    const incomplete=stats.rows.filter(m=>!m.total||m.recent<m.total).length;
    const failures={};
    for(const run of stats.source_history||[]) {
      if(["blocked","partial","error","unavailable"].includes(run.google)) failures["Google Flights"]=(failures["Google Flights"]||0)+1;
      for(const [name,ok] of Object.entries(run.rss||{})) if(ok===false) failures[name]=(failures[name]||0)+1;
    }
    const issues=Object.entries(failures).map(([k,v])=>esc(k)+": "+v).join(" · ");
    const startDelayed=timer.last_scan_request && !timer.scan_start && Date.now()-Date.parse(timer.last_scan_request)>15*60000;
    const total = stats.rows.reduce((sum,m)=>sum+Number(m.total||0),0);
    const shared = waiting - pending;
    const updated = new Date().toLocaleTimeString("pl-PL",{hour:"2-digit",minute:"2-digit"});
    $("liveQueue").innerHTML=`
      <div class="admin-heading"><h3>Stan teraz</h3><span>Odczyt: ${updated}</span></div>
      <div class="radar-metrics live-metrics">
        <div><span>W kolejce</span><strong>${metric(pending)}</strong><small>unikalne zapytania</small></div>
        <div><span>Aktywne monitory</span><strong>${stats.rows.length}</strong><small>Kombinacje: ${metric(total)}</small></div>
        <div><span>Osoby z ofertami</span><strong>${withOffers.size}/${active.size}</strong><small>z aktywnym monitorem</small></div>
        <div><span>Sprawdzono · 24&nbsp;h</span><strong>${metric(completed)}</strong><small>łącznie z powtórkami</small></div>
      </div>
      <p class="queue-note">${metric(waiting)} z ${metric(total)} kombinacji czeka na sprawdzenie. ${shared>0 ?
        `Po połączeniu powtarzających się tras, dat i klas: ${metric(pending)} zapytań.` :
        "Jedno zapytanie może obsłużyć kilka monitorów."}</p>`;
    $("monitorHealth").innerHTML=`
      <div class="admin-heading"><h3>Aktywne monitory</h3><span>Bez aktualnych ofert: ${empty.length} z ${stats.rows.length}</span></div>
      ${byAttention.map(m=>{
        const u=users.find(u=>u.id===m.user_id);
        const overdue=Date.now()-Date.parse(m.checked||m.created_at)>8*3600000;
        const pct = m.total ? coveragePercent(m.recent,m.total)+"%" : "—";
        return `<article class="health-row">
          <div class="health-owner"><strong>${esc(m.name || "Monitor")}</strong><small>${esc(u?.display_name || u?.email || "Użytkownik")}</small></div>
          <div class="health-coverage">
            <div>Pokrycie · 24 h <b>${pct}</b></div>
            <progress aria-label="Pokrycie w ciągu 24 godzin" value="${Number(m.recent)}" max="${Number(m.total)||1}"></progress>
            <small>Sprawdzono ${metric(m.recent)} z ${metric(m.total)}</small>
          </div>
          ${adminNumbers([["W kolejce",m.due],["Oferty",m.found],["Alerty · 24 h",m.sent],["Błędy odczytu",m.failed]])}
          <small class="health-note">${!m.total?"Przygotowanie kolejki":!m.found && m.recent<m.total?"Niepełne wyniki":!m.found?"Brak dopasowań":"Aktualne oferty"} ·
            Bez pierwszego wyniku: ${metric(m.unchecked)} · ${overdue?"Ponad 8 h bez wyniku · ":""}Ostatni wynik: ${dateTimeFmt(m.checked)}</small>
        </article>`;
      }).join("")||"Brak aktywnych monitorów"}`;
    $("scannerDetails").innerHTML=`
      <p class="${late?"scan-health-warning":""}">Zegar Supabase: ${timer.waiting?(late?"brak potwierdzenia z serwera":"oczekiwanie na potwierdzenie"):late?"brak świeżego sygnału":dateTimeFmt(timer.tick)}</p>
      ${timer.last_scan_request?`<p class="${startDelayed?"scan-health-warning":""}">Zapasowy skan zlecono: ${dateTimeFmt(timer.last_scan_request)} · ${timer.scan_start?"start potwierdzony: "+dateTimeFmt(timer.scan_start):startDelayed?"brak potwierdzenia startu":"czeka na start"}${timer.last_http && timer.last_http!==204?" · HTTP "+Number(timer.last_http):""}</p>`:""}
      <div class="radar-metrics">
        <div><strong>${incomplete}/${stats.rows.length}</strong>monitorów bez pełnego pokrycia w 24 h</div>
        <div><strong>${Number.isFinite(rate)?rate.toLocaleString("pl-PL",{maximumFractionDigits:2}):"—"}</strong>zapytań na godzinę z przerwami</div>
        <div><strong>${eta}</strong>na obecną kolejkę</div>
      </div>
      ${pending>0 && scanAllowed && !unavailable && rate>0 && Number.isFinite(hours)
        ?`<p>Obecna kolejka · orientacyjnie do ${dateTimeFmt(Date.now()+hours*3600000)}</p>`:""}
      <p class="muted">Szacunek przy tempie z ostatnich 24 h, bez nowych zadań i odświeżeń. Jedno zapytanie może obsłużyć kilka monitorów.</p>
      ${src.first_checks!=null?`<p>Ostatni skan · pierwsze sprawdzenia: ${Number(src.first_checks)} · odświeżenia: ${Number(src.refreshes)} · dodatkowe pozycje sprawdzone wspólnie: ${Number(src.shared_savings)}</p>
        <p class="muted">Pierwsze sprawdzenie oznacza nowy wynik dla co najmniej jednego monitora od zmiany filtrów.</p>`:""}
      ${stats.source_history?.length?`<p>Problemy w ostatnich skanach (${stats.source_history.length}): ${issues||"brak"}</p>`:""}
      <p>Google Flights: ${sourceLabel[src.google]||"brak danych"} · ${dateTimeFmt(src.at)}<br>
      ${src.google_incident_at?`<span class="scan-health-warning">Awaria od ${dateTimeFmt(src.google_incident_at)} · pełne skany po awarii: ${Number(src.google_clean_scans||0)}/2</span><br>`:""}
      Rainbow: ${Date.now()-Date.parse(stats.charters)>43200000?"nieaktualne · ":""}${dateTimeFmt(stats.charters)}<br>RSS: ${feeds||"brak danych"}</p>
      ${retries?`<p>Powtórki RSS: ${retries}</p>`:""}`;
  }
  let scanHistoryRows = [], pauseTimer, pauseRequest = 0, scanAllowed = false;
  const pendingScans = new Set();
  function setScanAccess(allowed) {
    scanAllowed = allowed;
    for (const id of ["scanFullButton", "scanDueButton", "scanErrorsButton"]) {
      $(id).disabled = !allowed || pendingScans.has(id) || (id !== "scanFullButton" && cfg.selectiveScans !== true);
    }
  }
  async function checkScanPause() {
    const request = ++pauseRequest;
    const { data: until, error } = await client.rpc("google_scan_pause_until");
    if (request !== pauseRequest || profile?.role !== "admin") return false;
    clearTimeout(pauseTimer);
    const available = !error && !until;
    setScanAccess(available);
    show("scanPause", !available);
    if (!available) {
      const end = new Date(until);
      const valid = !error && Number.isFinite(end.getTime());
      $("scanPause").textContent = valid
        ? "Przerwa po blokadzie Google (6 h). Skan można uruchomić od " +
          end.toLocaleString("pl-PL", {dateStyle:"short", timeStyle:"medium", timeZone:"Europe/Warsaw"}) +
          " (czas w Polsce). Kolejka jest zachowana."
        : "Nie udało się sprawdzić przerwy po blokadzie Google. Ponowię sprawdzenie automatycznie.";
      pauseTimer = setTimeout(() => {
        if (profile?.role === "admin") checkScanPause();
      }, valid ? Math.max(10000, Math.min(21601000, end.getTime() - Date.now() + 1000)) : 30000);
    }
    return available;
  }
  const SCAN_STATUS_LABELS = { queued: "W kolejce", running: "W toku", ok: "OK", partial: "Częściowy", blocked: "Zablokowany", paused: "Pominięty podczas przerwy", error: "Błąd" };
  const scanStatusLabel = value => SCAN_STATUS_LABELS[String(value || "")] || "Nieznany";
  const scanStatusClass = value => value === "ok" ? "active" : value === "running" || value === "queued" ? "pending" : "suspended";
  const scanErrorDetails = value => value ? `<details class="scan-error-details"><summary>Pokaż szczegóły techniczne</summary><div>${esc(value)}</div></details>` : "";
  async function loadScanStatus() {
    await checkScanPause();
    const fields = "id,started_at,finished_at,query_count,due_count,due_item_count,total_queue_count,selected_count,failed_count,deferred_count,coverage_percent,standard_limit,first_limit,blocked,offer_count,status,error,google_source:sources->>google";
    let { data, error } = await client.from("scan_runs").select(fields).order("started_at", { ascending: false }).limit(8);
    if (error && /due_count|coverage_percent|column/i.test(error.message || "")) {
      ({ data, error } = await client.from("scan_runs").select("id,started_at,finished_at,query_count,standard_limit,first_limit,blocked,offer_count,status,error").order("started_at", { ascending: false }).limit(8));
    }
    if (error) {
      scanHistoryRows = [];
      $("scanHistory").textContent = $("scanStatus").textContent = "Brak danych o skanach.";
      return null;
    }
    const rows = data || [], latest = rows[0];
    const changed = !rows.length || JSON.stringify(scanHistoryRows) !== JSON.stringify(rows);
    scanHistoryRows = rows;
    function scanCard(row, current) {
      const known = row.due_count > 0 && row.deferred_count != null;
      const done = known ? Math.max(0, row.due_count - row.deferred_count) : null;
      const percent = known && row.coverage_percent != null
        ? Number(row.coverage_percent).toLocaleString("pl-PL",{maximumFractionDigits:2})+"%" : "—";
      return `<div class="scan-heading"><h3>${current?"Ostatni skan":dateTimeFmt(row.started_at)}</h3>
        <span class="status-${scanStatusClass(row.status)}">${esc(scanStatusLabel(row.status))}</span>
        ${current?`<time>${dateTimeFmt(row.started_at)}</time>`:""}</div>
        ${adminNumbers([["Plan",row.selected_count],["Próby",row.query_count],["Sprawdzono",done],["Oferty",row.offer_count]])}
        ${!current && known ? `<p>Na początku: ${metric(row.due_count)} zapytań · pozostało: ${metric(row.deferred_count)} · pokrycie: ${percent}</p>
          ${row.total_queue_count>0?`<small>Kombinacje przed połączeniem duplikatów: ${metric(row.due_item_count)} z ${metric(row.total_queue_count)}.</small>`:""}`:""}
        ${scanErrorDetails(row.error)}`;
    }
    const lastScanTime = latest ? new Date(latest.finished_at || latest.started_at || 0).getTime() : 0;
    const age = (Date.now()-lastScanTime)/60000;
    const warning = latest?.status === "blocked" && scanAllowed ? "Przerwa minęła. Można wznowić skan." :
      latest?.status === "error" ? "Skan zakończył się błędem. Szczegóły poniżej." :
      latest?.google_source === "unavailable" ? "Google nie zwrócił czytelnych wyników. Skaner ponowi odczyt automatycznie." :
      ["running","queued"].includes(latest?.status) ? (age > 35 ? "Skan nie zakończył się w ciągu 35 minut." : "") :
      age > 480 ? "Od ponad 8 godzin nie zakończono skanu." :
      latest?.deferred_count > 0 && age > 95 ? "Od ponad 95 minut nie wznowiono zaległej kolejki." : "";
    const healthWarning = warning ? `<div class="scan-health-warning">⚠️ ${warning}</div>` : "";
    $("scanStatus").innerHTML = latest ? scanCard(latest,true) + healthWarning : "Brak uruchomionych skanów.";
    if (changed) $("scanHistory").innerHTML = rows.length ? `<h3>Historia skanów</h3>
      <p class="muted">Liczby dotyczą chwili wykonania skanu, nie obecnej kolejki. Próby obejmują również nieudane odczyty.</p>
      ${rows.map(row=>`<article class="scan-row">${scanCard(row,false)}</article>`).join("")}` : "Brak uruchomionych skanów.";
    return latest;
  }
  async function requestImmediateScan(fullQueueScan = false,failedOnly = false) {
    const button = $(failedOnly ? "scanErrorsButton" : fullQueueScan ? "scanFullButton" : "scanDueButton"), output = $("scanNowMessage");
    pendingScans.add(button.id);
    button.disabled = true; output.textContent = failedOnly ? "Ponawianie błędnych pozycji…" : fullQueueScan ? "Uruchamianie pełnej kolejki…" : "Uruchamianie zaległych skanów…"; output.className = "message";
    try {
      if (!await checkScanPause()) { output.textContent = ""; return; }
      const { data: sessionData, error: sessionError } = await client.auth.getSession();
      if (sessionError || !sessionData.session?.access_token) throw new Error("Sesja administratora wygasła. Odśwież stronę.");
      const response = await fetch(`${cfg.supabaseUrl}/functions/v1/admin-scan`, {
        method: "POST",
        headers: { "Content-Type": "application/json", apikey: cfg.supabaseAnonKey, Authorization: `Bearer ${sessionData.session.access_token}` },
        body: JSON.stringify({ full_queue_scan: fullQueueScan, failed_only: failedOnly })
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.error || "Nie udało się uruchomić skanu.");
      output.textContent = fullQueueScan ? "Zlecono pełny skan." : failedOnly ? "Zlecono ponowienie błędów." : "Zlecono skan zaległych pozycji."; output.className = "message good";
      loadScanStatus();
      pollScanStatus(body.run_id || null);
    } catch (error) {
      output.textContent = error.message || "Nie udało się uruchomić skanu."; output.className = "message";
    } finally {
      window.setTimeout(() => { pendingScans.delete(button.id); setScanAccess(scanAllowed); }, 4000);
    }
  }
  async function pollScanStatus(runId, requestedAt = Date.now()) { for (let attempt = 0; attempt < 600; attempt++) { await new Promise(resolve => window.setTimeout(resolve, 5000)); const latest = await loadScanStatus(); if (!latest || (runId && latest.id !== runId) || (!runId && new Date(latest.started_at || 0).getTime() < requestedAt - 5000)) continue; if (["ok", "partial", "blocked", "paused", "error"].includes(latest.status)) { const output = $("scanNowMessage"); output.textContent = `Skan zakończony: ${scanStatusLabel(latest.status)}. Zapytania: ${latest.query_count || 0}, oferty: ${latest.offer_count || 0}.`; output.className = latest.status === "ok" ? "message good" : "message"; await refreshRadar(); return; } } $("scanNowMessage").textContent = "Skan nadal trwa. Status sprawdzisz w historii skanów."; }
  async function copyInviteLink(link, button) {
    let copied = false;
    try {
      if (navigator.clipboard?.writeText) { await navigator.clipboard.writeText(link); copied = true; }
    } catch (_error) {
      // Przeglądarki mogą zablokować Clipboard API, np. w niektórych trybach prywatnych.
    }
    if (!copied) {
      const input = document.createElement("textarea");
      input.value = link; input.setAttribute("readonly", ""); input.style.position = "fixed"; input.style.opacity = "0";
      document.body.appendChild(input); input.select();
      try { copied = document.execCommand("copy"); } catch (_error) { copied = false; }
      input.remove();
    }
    const previous = button.textContent;
    button.textContent = copied ? "Skopiowano ✓" : "Zaznacz link";
    button.classList.toggle("copy-failed", !copied);
    if (!copied) { const input = $("inviteOutput").querySelector("input"); input?.focus(); input?.select(); }
    window.setTimeout(() => { button.textContent = previous; button.classList.remove("copy-failed"); }, 2200);
  }
  async function createInvite() {
    const token = crypto.randomUUID().replaceAll("-", ""); const hash = await hashToken(token);
    const { error } = await client.rpc("create_invite", { p_token_hash: hash, p_email: null });
    if (error) { $("inviteOutput").textContent = error.message; return; }
    const link = `${location.origin}${location.pathname}?invite=${token}`;
    $("inviteOutput").innerHTML = `<span class="invite-link-row"><input class="invite-link" aria-label="Link zaproszenia" readonly value="${esc(link)}"><button type="button" class="secondary compact-button" data-copy-invite="true">Kopiuj</button></span>`;
    const copyButton = $("inviteOutput").querySelector("[data-copy-invite]");
    copyButton.onclick = () => copyInviteLink(link, copyButton);
  }
  init().catch(err => { if (!configReady) return; if (user) { show("authView", false); show("appView"); $("statusStrip").textContent = "Nie udało się odczytać panelu. Odśwież stronę, aby spróbować ponownie."; } else { show("authView"); message(`Nie udało się uruchomić panelu: ${err.message}`); } });
})();

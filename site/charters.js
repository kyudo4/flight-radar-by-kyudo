// The charter board is intentionally separate from verified, cabin-specific
// alerts. An advertised destination minimum is not a dated individual fare.
window.FlightCharters = (() => {
  const $ = id => document.getElementById(id);
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  const pln = n => Number(n).toLocaleString("pl-PL") + " zł";
  const duration = n => `${Math.floor(n / 60)} godz. ${n % 60} min`;
  // The ISO offset belongs to the departure airport, not the viewer's phone.
  const localTime = iso => `${iso.slice(8,10)}.${iso.slice(5,7)}.${iso.slice(0,4)}, ${iso.slice(11,16)}`;
  const inboundNote = "Przed zakupem sprawdź warunki przewoźnika. Niektóre czartery do Polski wymagają wcześniejszego przylotu określonym rejsem.";
  const timeNote = leg => leg.published_minutes ? ` (wg godzin lokalnych; biuro podaje ${duration(leg.published_minutes)})` : "";
  function link(label, url, host) {
    try {
      const target = new URL(url);
      if (target.protocol !== "https:" || target.host !== host || target.username || target.password) return el("span", label);
      const a = el("a", label); a.href = target.href; a.target = "_blank"; a.rel = "noopener noreferrer"; return a;
    } catch { return el("span", label); }
  }
  function card(row, airport) {
    const leg = row.leg, onward = row.onward;
    const box = el("article", null, "charter-card"), actions = el("div", null, "charter-actions");
    if (row.kind === "feeder") {
      const first=row.feeder;
      box.append(el("small","Dolot i czarter do Polski · dwa osobne bilety"),
        el("h3",airport(first.origin)+" → "+airport(first.destination)+" → "+airport(leg.destination)),
        el("strong",pln(row.price)+" łącznie za osobę · "+duration(row.minutes)),
        el("p","Dolot: "+localTime(first.depart_at)+" · "+first.airline+" · "+pln(first.price)),
        el("p","Samodzielna przesiadka: "+duration(row.wait_minutes)),
        el("p","Czarter: "+localTime(leg.depart_at)+" · "+leg.airline+" · "+pln(leg.price)),
        el("p",inboundNote,"field-help"));
      actions.append(link("Sprawdź dolot ↗",first.link,"www.google.com"),link("Sprawdź czarter ↗",leg.link,"r.pl"));
      box.append(actions); return box;
    }
    if (row.kind === "round_trip") {
      const back = row.return_leg;
      box.append(el("small", "Tam i z powrotem · dwa osobne bilety"),
        el("h3", `${airport(leg.origin)} ↔ ${airport(leg.destination)}`),
        el("strong", `${pln(row.price)} łącznie za osobę`));
      for (const [label, part] of [["Wylot",leg],["Powrót",back]]) {
        box.append(el("p", `${label}: ${airport(part.origin)} → ${airport(part.destination)} · ${localTime(part.depart_at)} · ${duration(part.minutes)}${timeNote(part)} · ${part.airline} ${part.number} · ${pln(part.price)}`));
        actions.append(link(`${label} w Rainbow ↗`,part.link,"r.pl"));
      }
      box.append(el("p", "To suma dwóch biletów, nie jedna rezerwacja. " + inboundNote, "field-help"), actions);
      return box;
    }
    const last = onward?.destination || row.destination || leg.destination;
    box.append(el("small", {lead:"Tylko pierwszy bilet", direct:"Sam czarter", combined:"Dwa osobne bilety"}[row.kind]),
      el("h3", `${airport(leg.origin)} → ${airport(last)}`),
      el("strong", row.kind === "lead" ? `${pln(leg.price)} za czarter · cena całości nieznana` :
        `${pln(row.price)} za osobę${onward ? " łącznie" : ""} · ${duration(row.minutes)}${timeNote(leg)}`),
      el("p", `Czarter: ${airport(leg.origin)} → ${airport(leg.destination)} · ${localTime(leg.depart_at)} · ${leg.airline} ${leg.number} · ${pln(leg.price)}`));
    actions.append(link("Otwórz listę Rainbow i wybierz ten rejs ↗", leg.link, "r.pl"));
    if (onward) {
      box.append(el("p", `Na przesiadkę: ${duration(row.wait_minutes)} na lotnisku ${leg.destination}`),
        el("p", `Dalszy lot: ${airport(onward.origin)} → ${airport(onward.destination)} · ${localTime(onward.depart_at)} · ${onward.airline} · ${pln(onward.price)}`),
        el("p", "Samodzielna przesiadka. Sprawdź bagaż, odprawę i obie ceny przed zakupem.", "field-help"));
      actions.append(link("Sprawdź dalszy lot ↗", onward.link, "www.google.com"));
    } else if (row.kind === "lead") {
      box.append(el("p", `Nie potwierdziliśmy dalszego biletu ${leg.destination} → ${last}. To nie jest cena podróży do celu.`));
      actions.append(link("Poszukaj dalszego lotu ↗", row.onward_link, "www.google.com"));
    }
    if (Object.hasOwn(leg, "origin_country")) box.append(el("p", inboundNote, "field-help"));
    box.append(actions); return box;
  }
  let serial = 0, toPL = false;
  function directionButtons() {
    for (const [id,on] of [["charterFromPL",!toPL],["charterToPL",toPL]]) {
      $(id).setAttribute("aria-pressed", String(on)); $(id).classList.toggle("active",on);
    }
  }
  function clear() {
    serial++;
    toPL = false; directionButtons();
    $("charterFromPL").onclick = $("charterToPL").onclick = null;
    $("charterSearch").value = "";
    $("charterSearch").oninput = null;
    for (const id of ["charterList","charterCatalog","charterMonitor","charterState","charterExamples"]) $(id).replaceChildren();
  }
  async function open(client, monitors, airport) {
    const select = $("charterMonitor"), saved = select.value;
    const eligible = monitors.filter(m => m.status === "active" && ["one_way","round_trip"].includes(m.filters?.trip_type || "one_way")
      && (m.filters?.cabins || [m.filters?.cabin]).includes("ECONOMY"));
    select.replaceChildren(...eligible.map(m => new Option(m.name, m.id)));
    if (eligible.some(m => m.id === saved)) select.value = saved;
    select.disabled = !eligible.length;
    if (!eligible.length) select.add(new Option("Brak aktywnego monitora z Economy", ""));
    const load = async () => {
      const req = ++serial, id = select.value;
      $("charterState").textContent = "Pobieram aktualny odczyt…";
      $("charterList").replaceChildren(); $("charterCatalog").replaceChildren(); $("charterExamples").replaceChildren();
      $("charterSearch").oninput = null;
      $("charterFromPL").onclick = $("charterToPL").onclick = null;
      try {
        const [catalog, mine] = await Promise.all([
          client.from("charter_catalog").select("*").eq("id",1).maybeSingle(),
          id ? client.from("monitor_charters").select("checked_at,items,partial").eq("monitor_id",id).maybeSingle() : {}
        ]);
        if (serial !== req) return;
        const freshFlight = leg => Date.parse(leg.depart_at) > Date.now();
        const fold = x => String(x).toLowerCase().replaceAll("ł", "l").normalize("NFD").replace(/\p{M}/gu,"").trim();
        const filterCatalog = () => {
          directionButtons();
          const entries = (toPL ? catalog.data?.arrivals : catalog.data?.destinations) || [];
          const query = fold($("charterSearch").value);
          const shown = [], examples = [];
          for (const x of entries) {
            const boardName = `${airport(x.destination)} ${x.country || ""}`;
            const showBoard = fold(boardName).includes(query);
            const recent = !toPL || Date.parse(x.checked_at) > Date.now() - 12 * 3600000;
            const matches = (recent ? x.examples || [] : []).filter(leg => freshFlight(leg) &&
              (showBoard || fold(`${airport(leg.origin)} ${leg.origin_country || ""}`).includes(query)));
            if (showBoard || matches.length) shown.push(x);
            examples.push(...matches);
          }
          examples.sort((a,b) => a.price - b.price || a.depart_at.localeCompare(b.depart_at));
          $("charterExamples").replaceChildren(...examples.map(leg => card({kind:"direct",leg,minutes:leg.minutes,price:leg.price}, airport)));
          if (!examples.length) $("charterExamples").textContent = catalog.error ? "Nie udało się odczytać cen." :
            query ? "Brak sprawdzonych biletów pasujących do wyszukiwania." : "Brak jeszcze potwierdzonych biletów w tym kierunku.";
          $("charterDirectionHelp").textContent = toPL ? "Najtańszy sprawdzony bilet z każdego lotniska wylotu na dane polskie lotnisko. Cena dotyczy przelotu do Polski, nie całego wyjazdu." : "Sam wylot z Polski. Każda cena dotyczy jednej osoby i podanego terminu.";
          $("charterCatalogTitle").textContent = toPL ? "Polskie lotniska przylotu" : "Wszystkie kierunki w katalogu";
          $("charterCatalogHelp").textContent = toPL ? "Otwórz lotnisko w Rainbow, aby sprawdzić inne daty i miasta wylotu." : "Poniżej ceny „od” w obie strony za osobę, bez wybranego terminu.";
          $("charterCatalog").replaceChildren(...shown.map(x => link(toPL ? `Przyloty: ${airport(x.destination)}` : `${airport(x.destination)} · od ${pln(x.from_pln)}`, x.link, "r.pl")));
          if (!shown.length) $("charterCatalog").textContent = catalog.error ? "Nie udało się odczytać katalogu." : entries.length ? "Brak takiego kierunku w katalogu." : "Brak świeżego odczytu katalogu.";
        };
        $("charterSearch").oninput = filterCatalog;
        $("charterFromPL").onclick = () => { toPL = false; filterCatalog(); };
        $("charterToPL").onclick = () => { toPL = true; filterCatalog(); };
        filterCatalog();
        if (mine.error) throw mine.error;
        const data = mine.data, items = (data?.items || []).filter(x => freshFlight(x.feeder || x.leg));
        let note = !id ? "Możesz przejrzeć kierunki Rainbow poniżej." : !data
          ? "Nie ma jeszcze świeżego odczytu dla tych ustawień."
          : `Sprawdzono: ${new Date(data.checked_at).toLocaleString("pl-PL")}. ${data.partial ? "Sprawdzono część tras. " : ""}${items.length ? "" : "Nie znaleziono propozycji w sprawdzonych trasach. "}`;
        if (id) note += " Na Telegram trafiają tylko dopasowane czartery z ceną całej trasy. Klasa kabiny nie jest potwierdzona.";
        $("charterState").textContent = note;
        $("charterList").replaceChildren(...items.map(x => card(x, airport)));
        if (!items.length) $("charterIdeas").open = true;
      } catch {
        if (serial === req) $("charterState").textContent = "Nie udało się pobrać propozycji. Wybierz Odśwież, aby spróbować ponownie.";
      }
    };
    select.onchange = load; $("charterRefresh").onclick = load;
    await load();
  }
  return {open, clear};
})();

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
    const last = onward?.destination || row.destination || leg.destination;
    box.append(el("small", {lead:"Tylko pierwszy bilet", direct:"Sam czarter", combined:"Dwa osobne bilety"}[row.kind]),
      el("h3", `${airport(leg.origin)} → ${airport(last)}`),
      el("strong", row.kind === "lead" ? `${pln(leg.price)} za czarter · cena całości nieznana` :
        `${pln(row.price)} za osobę${onward ? " łącznie" : ""} · ${duration(row.minutes)}`),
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
    box.append(actions); return box;
  }
  let serial = 0;
  function clear() {
    serial++;
    $("charterSearch").value = "";
    $("charterSearch").oninput = null;
    for (const id of ["charterList","charterCatalog","charterMonitor","charterState","charterExamples"]) $(id).replaceChildren();
  }
  async function open(client, monitors, airport) {
    const select = $("charterMonitor"), saved = select.value;
    const eligible = monitors.filter(m => m.status === "active" && (m.filters?.trip_type || "one_way") === "one_way"
      && (m.filters?.cabins || [m.filters?.cabin]).includes("ECONOMY"));
    select.replaceChildren(...eligible.map(m => new Option(m.name, m.id)));
    if (eligible.some(m => m.id === saved)) select.value = saved;
    select.disabled = !eligible.length;
    if (!eligible.length) select.add(new Option("Brak aktywnego monitora w jedną stronę z Economy", ""));
    const load = async () => {
      const req = ++serial, id = select.value;
      $("charterState").textContent = "Pobieram aktualny odczyt…";
      $("charterList").replaceChildren(); $("charterCatalog").replaceChildren(); $("charterExamples").replaceChildren();
      $("charterSearch").oninput = null;
      try {
        const [catalog, mine] = await Promise.all([
          client.from("charter_catalog").select("checked_at,destinations").eq("id",1).maybeSingle(),
          id ? client.from("monitor_charters").select("checked_at,items,partial").eq("monitor_id",id).maybeSingle() : {}
        ]);
        if (serial !== req) return;
        const entries = catalog.data?.destinations || [];
        const freshFlight = leg => Date.parse(leg.depart_at) > Date.now();
        const examples = entries.flatMap(x => x.examples || []).filter(freshFlight).sort((a,b) => a.price-b.price);
        $("charterExamples").replaceChildren(...examples.map(leg => card({kind:"direct",leg,minutes:leg.minutes,price:leg.price}, airport)));
        if (!examples.length) $("charterExamples").textContent = "W ostatnim odczycie nie potwierdzono pojedynczych biletów w tej sekcji.";
        const fold = x => String(x).toLowerCase().replaceAll("ł", "l").normalize("NFD").replace(/\p{M}/gu,"").trim();
        const filterCatalog = () => {
          const query = fold($("charterSearch").value);
          const shown = entries.filter(x => fold(`${airport(x.destination)} ${x.country || ""}`).includes(query));
          $("charterCatalog").replaceChildren(...shown.map(x => link(`${airport(x.destination)} · od ${pln(x.from_pln)}`, x.link, "r.pl")));
          if (!shown.length) $("charterCatalog").textContent = catalog.error ? "Nie udało się odczytać katalogu." : entries.length ? "Brak takiego kierunku w katalogu." : "Brak świeżego odczytu katalogu.";
        };
        $("charterSearch").oninput = filterCatalog; filterCatalog();
        if (mine.error) throw mine.error;
        const data = mine.data, items = (data?.items || []).filter(x => freshFlight(x.leg));
        let note = !id ? "Możesz przejrzeć kierunki Rainbow poniżej." : !data
          ? "Nie ma jeszcze świeżego odczytu dla tych ustawień."
          : `Sprawdzono: ${new Date(data.checked_at).toLocaleString("pl-PL")}. ${data.partial ? "Sprawdzono część tras. " : ""}${items.length ? "" : "Nie znaleziono propozycji w sprawdzonych trasach. "}`;
        if (id) note += " To propozycje czarterowe, nie alerty na Telegram: biuro nie potwierdza klasy kabiny w tym zestawieniu.";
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

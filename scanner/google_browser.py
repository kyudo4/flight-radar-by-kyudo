"""Rendered Google Flights fallback used when server HTML no longer has fares.

Google periodically moves flight cards out of the initial ``ds:1`` payload and
loads them with JavaScript.  The normal lightweight collector remains the
first choice; this module starts one reusable headless Chrome instance only
when that response cannot be parsed.
"""

import atexit
import os
import re
import time
from urllib.parse import urlsplit


class BrowserBlockedError(RuntimeError):
    """The rendered page is a consent/CAPTCHA/block page."""


class BrowserCapacityError(RuntimeError):
    """The bounded browser fallback budget for this run has been used."""


class BrowserRuntimeError(RuntimeError):
    """Local browser setup failed, rather than a bad response from Google."""


class BrowserParseError(RuntimeError):
    """Chrome loaded the page but no trustworthy flight cards were found."""


class BrowserNoFlightsError(RuntimeError):
    """Google explicitly rendered a valid page without any flights."""


class BrowserTransientEmptyError(RuntimeError):
    """Google rendered an empty/error shell that needs a retry."""


class BrowserMissingCardsError(BrowserParseError):
    """No cards and no explicit confirmation of an empty search."""


_RUNTIME = None
_PLAYWRIGHT = None
_BROWSER = None
_CONTEXT = None
_PAGE = None
_QUERY_COUNT = 0
_LAST_NAVIGATION = None
_LIVE_RETURNS = 0
_EARLY_ERRORS = 0


def scan_counters():
    return _QUERY_COUNT, _LIVE_RETURNS, _EARLY_ERRORS


def _number(value):
    raw = re.sub(r"\s", "", value or "").strip(".,")
    # Keep whole-PLN storage conservative. Never turn 1,299.50 into 129950.
    cents = re.search(r"[.,](\d{1,2})$", raw)
    if cents:
        raw = raw[:cents.start()]
    if not re.fullmatch(r"\d+|\d{1,3}(?:[.,]\d{3})+", raw):
        return None
    return int(re.sub(r"[.,]", "", raw)) + int(bool(cents and int(cents[1])))


def parse_card_label(label):
    """Parse Google's accessible flight-card description.

    Accessible labels are intentionally preferred over CSS class names.  The
    labels are the same data exposed to screen readers and have remained much
    more stable than Google's generated class names.
    """
    text = " ".join(str(label or "").split())
    price_match = re.search(
        r"(?:From\s+)?([0-9][0-9 ,.\u00a0]*)\s+(?:Polish\s+z[lł][oó]tys?|PLN|zł)(?:\b|$)",
        text,
        re.I,
    )
    if not price_match:
        price_match = re.search(r"\bPLN\s*((?:\d{1,3}(?:[ ,.]\d{3})+|\d+)(?:[.,]\d{1,2})?)(?!\d)", text, re.I)
    duration_match = re.search(
        r"Total duration\s+(?:(\d+)\s*(?:hours|hour|hrs|hr))?"
        r"(?:\s*(\d+)\s*(?:minutes|minute|mins|min))?",
        text,
        re.I,
    )
    airline_match = re.search(
        r"(?:Nonstop|\d+\s+stops?) flight (?:with|on) (.+?)"
        r"(?:\.\s+(?:Operated by .+?\.\s+)?Leaves\b|\s+Leaves\b)",
        text,
        re.I,
    )
    departure_match = re.search(
        r"Leaves .+? at (.+?) and arrives at .+? at (.+?)\.\s+Total duration",
        text,
        re.I,
    )
    nonstop = re.search(r"\bNonstop flight\b", text, re.I)
    stops_match = re.search(r"\b(\d+)\s+stops? flight\b", text, re.I)
    if not (price_match and duration_match and airline_match and (nonstop or stops_match)):
        raise BrowserParseError("Niepełna karta dostępności Google Flights")
    hours = int(duration_match.group(1) or 0)
    minutes = int(duration_match.group(2) or 0)
    duration_h = round(hours + minutes / 60, 2)
    price = _number(price_match.group(1))
    if not price or duration_h <= 0:
        raise BrowserParseError("Nieprawidłowa cena lub czas w karcie Google Flights")
    departure = ""
    if departure_match:
        departure = "%s → %s" % (departure_match.group(1), departure_match.group(2))
    return {
        "airline_name": airline_match.group(1).strip(),
        "price_pln": price,
        "duration_h": duration_h,
        "stops": 0 if nonstop else int(stops_match.group(1)),
        "departure": departure,
        "aircraft": "",
        "_label": text,
    }


def _card_labels(page):
    """Collect accessible flight-card labels across Google's changing DOM.

    Google has alternated between links, buttons and plain elements carrying
    ``aria-label``.  Restricting the fallback to ``Select flight`` links made
    otherwise valid searches look empty after a harmless UI rollout.
    """
    selectors = (
        '[aria-label*="Select flight" i], [aria-label*="Choose flight" i], [aria-label*="Total duration" i]',
    )
    labels = []
    seen = set()

    def add(locator):
        # One browser round trip for all visible card attributes.
        if hasattr(locator, "evaluate_all"):
            values = locator.evaluate_all(
                "(nodes) => nodes.slice(0,120).map(n => n.getAttribute('aria-label'))")
        else:
            values = (locator.nth(i).get_attribute("aria-label") for i in range(min(locator.count(),120)))
        for label in values:
            if label and label not in seen:
                seen.add(label)
                labels.append(label)

    # Keep the original semantic query first: it is the safest selector and
    # is also used by the round-trip picker below.
    links = page.get_by_role("link", name=re.compile(r"(?:Select|Choose) flight", re.I))
    if links.count():
        links.first.wait_for(timeout=25000)
        add(links)

    # Newer Google layouts expose the same cards as buttons or aria-labelled
    # containers.  These selectors are intentionally narrow enough not to
    # parse unrelated navigation labels.
    for selector in selectors:
        try:
            add(page.locator(selector))
        except Exception:
            continue
    # One page can mix both label formats. A readable top result must not
    # suppress other itineraries whose accessible name uses aria-labelledby.
    try:
        add_names = page.locator(
            'a[aria-labelledby]:visible, button[aria-labelledby]:visible, '
            '[role="link"][aria-labelledby]:visible, [role="button"][aria-labelledby]:visible'
        ).evaluate_all("""nodes => nodes.slice(0,120).map(n =>
            n.getAttribute('aria-labelledby').split(/\\s+/).map(
                id => (n.ownerDocument.getElementById(id)?.textContent || '').trim()
            ).join(' ')
        ).filter(name => /total duration/i.test(name))""")
        labels.extend(name for name in dict.fromkeys(add_names) if name not in seen)
    except Exception:
        pass
    return labels


def _visible_body_text(page):
    """Return visible text used to distinguish no-results from a slow render."""
    try:
        return " ".join(page.locator("body").inner_text(timeout=3000).split()).lower()
    except Exception:
        return ""


def block_reason(text):
    """Return only a fixed diagnostic code, never the challenge text or URL."""
    body = " ".join(text.casefold().split())
    for marker, reason in (
        ("unusual traffic", "unusual_traffic"), ("automated queries", "automated_queries"),
        ("not a robot", "robot_check"), ("verify you are human", "human_check"),
        ("verify that you are human", "human_check"), ("before you continue to google", "consent"),
    ):
        if marker in body:
            return reason
    # A privacy notice alone isn't a challenge. Keep a bare CAPTCHA page
    # or explicit verification instructions as a hard stop, even on HTTP 200.
    if "captcha" in body:
        if re.fullmatch(r"(?:google )?(?:re)?captcha[\s.:!]*", body):
            return "captcha"
        if re.search(r"\b(?:complete|solve|enter|verify|pass|fill (?:out|in))\b.{0,60}\b(?:re)?captcha\b"
                     r"|\b(?:re)?captcha (?:required|verification|challenge|check|failed)\b", body):
            return "captcha"
    return None


def page_block_reason(url):
    """Some access restrictions are served as normal HTTP 200 pages."""
    location = urlsplit(url or "")
    path = location.path.rstrip("/")
    if path == "/travel/flights/unsupported":
        return "unsupported"
    if path == "/sorry" or path.startswith("/sorry/"):
        return "access_denied"
    return None


def _response_block(response):
    """Only the main search and its flight-data requests count, not ads or images."""
    location = urlsplit(response.url)
    if location.hostname not in {"google.com", "www.google.com", "www.google.pl"}:
        return None
    kind = response.request.resource_type
    if kind not in {"document", "xhr", "fetch"}:
        return None
    denied = page_block_reason(response.url)
    if denied:
        return denied
    if ("flight" in location.path.lower() and response.status in {403, 409, 429, 503}):
        return "http_%d_%s" % (response.status, kind)
    return None


def _check_block(page, body, stage):
    reason = page_block_reason(getattr(page, "url", "")) or block_reason(body)
    if not reason and page is _PAGE:
        reason = page._radar_block
    if not reason and hasattr(page, "main_frame"):
        # A visible challenge is sufficient even with no readable body text.
        challenge = page.locator(
            'form#captcha-form:visible, iframe[title*="recaptcha challenge" i]:visible, '
            'iframe[src*="/recaptcha/"][src*="size=normal"]:visible'
        )
        if challenge.count():
            reason = "captcha_widget"
    if reason:
        raise BrowserBlockedError("Google: %s (%s)" % (reason, stage))


def _dismiss_consent(page):
    """Choose the public opt-out button; don't preseed or accept cookies."""
    interstitial = urlsplit(getattr(page, "url", "")).hostname == "consent.google.com"
    body = _visible_body_text(page)
    if not interstitial and "before you continue to google" not in body:
        return False
    reason = block_reason(body)
    if reason and reason != "consent":
        raise BrowserBlockedError("Google: %s (ekran zgody)" % reason)
    try:
        button = page.get_by_role("button", name="Reject all", exact=True)
        if not button.count():
            raise BrowserBlockedError("Google: consent (brak przycisku Odrzuć wszystko)")
        button.first.click(timeout=15000)
        if interstitial:
            page.wait_for_url(re.compile(r"^https://www\.google\.com/"), wait_until="domcontentloaded", timeout=20000)
        else:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        return True
    except BrowserBlockedError:
        raise
    except Exception as exc:
        raise BrowserBlockedError("Google: consent (nie zakończono przekierowania)") from exc


def _wait_for_cards(page, timeout_ms=25000, *, retry_available=False):
    """Wait for cards instead of sampling the DOM immediately after the heading.

    Google renders the result heading before the flight cards, especially on a
    cold GitHub runner. A single ``locator.count()`` at that point used to
    turn a slow but valid result into a source failure.
    """
    global _EARLY_ERRORS
    deadline = time.monotonic() + timeout_ms / 1000
    error_since = None
    no_flight_markers = (
        "no flights found", "no available flights", "no matching flights",
        "couldn't find any flights", "could not find any flights",
        "no results returned",
    )
    labels = []
    transient_error = False
    while time.monotonic() < deadline:
        labels = _card_labels(page)
        body = _visible_body_text(page)
        _check_block(page, body, "wyniki")
        if labels:
            # Google exposes clickable skeletons before filling in prices.
            # Reloading immediately repeats the same incomplete render.
            for label in labels:
                try:
                    parse_card_label(label)
                except BrowserParseError:
                    continue
                return labels
        transient_error = "something went wrong" in body or ("no results returned" in body and "reload" in body)
        # A persistent explicit reload prompt is different from a slow page.
        # Give the final attempt the entire window, even on an error shell.
        if retry_available and transient_error and "reload" in body and not labels:
            now = time.monotonic()
            if error_since is None:
                error_since = now
            elif now - error_since >= 4:
                _EARLY_ERRORS += 1
                raise BrowserTransientEmptyError("Google zwrócił niekompletny ekran wyników")
        else:
            error_since = None
        if not transient_error and any(marker in body for marker in no_flight_markers):
            raise BrowserNoFlightsError("Google nie znalazł lotów")
        page.wait_for_timeout(500)
    if transient_error:
        raise BrowserTransientEmptyError("Google zwrócił niekompletny ekran wyników")
    if labels:
        if all("total price is unavailable" in label.lower() for label in labels):
            raise BrowserNoFlightsError("Google pokazuje wyłącznie połączenia bez dostępnej ceny")
        raise BrowserParseError("Niepełne karty Google po oczekiwaniu: %s" % labels[0][:320])
    raise BrowserMissingCardsError("Brak kart lotów na stronie po oczekiwaniu")


def _pace_navigation():
    """Space both initial searches and return selections, including retries."""
    global _LAST_NAVIGATION
    delay = float(os.getenv("GOOGLE_NAVIGATION_INTERVAL_SECONDS", "0"))
    if delay <= 0:
        return
    if _LAST_NAVIGATION is not None:
        remaining = delay - (time.monotonic() - _LAST_NAVIGATION)
        if remaining > 0:
            time.sleep(remaining)
    _LAST_NAVIGATION = time.monotonic()


def _consume_query_slot():
    """Count every rendered page load, including round-trip sub-pages."""
    global _QUERY_COUNT
    # Keep a hard ceiling, but honor the 800-page budget configured for an
    # explicit full-queue scan. The previous 500 clamp silently discarded
    # 300 pages even though the workflow and administrator panel requested
    # the larger bounded pass.
    maximum = max(1, min(1000, int(os.environ.get("GOOGLE_BROWSER_QUERY_LIMIT", "80"))))
    if _QUERY_COUNT >= maximum:
        raise BrowserCapacityError(
            "Awaryjny odczyt Chrome osiągnął bezpieczny limit %d zapytań" % maximum
        )
    _QUERY_COUNT += 1


def _click_card(page, label):
    """Open a selected outbound card regardless of its current ARIA role."""
    escaped = str(label).replace("\\", "\\\\").replace('"', '\\"')
    candidates = (
        page.get_by_role("link", name=label, exact=True),
        page.get_by_role("button", name=label, exact=True),
        page.locator('[aria-label="%s"]' % escaped),
    )
    for candidate in candidates:
        if candidate.count():
            # Google places clickable duration/price descendants over the
            # accessible card container.  A normal Playwright click is then
            # rejected as "pointer events intercepted" even though the card
            # is visible and uniquely identified by its complete label.
            _pace_navigation()
            candidate.first.click(timeout=15000, force=True)
            return True
    return False


def _selected_itinerary_link(page, previous_url, wait_ms=1200):
    """Return the URL after selecting an inbound card, if Google exposes one.

    The return-results URL is only a list of choices.  Google normally
    navigates to a selected itinerary/booking view after the inbound card is
    clicked, but some layouts expose that URL through a booking link instead
    of changing the browser location immediately.  Never pretend the list
    URL is an exact itinerary link.
    """
    try:
        page.wait_for_timeout(wait_ms)
    except Exception:
        pass
    current_url = str(getattr(page, "url", "") or "")
    if current_url and current_url != previous_url and "/travel/flights/booking" in current_url:
        return current_url
    selectors = (
        'a[href*="/travel/flights/booking"]',
    )
    for selector in selectors:
        try:
            links = page.locator(selector)
            for index in range(min(links.count(), 20)):
                href = links.nth(index).get_attribute("href") or ""
                if (re.match(r"^https?://", href, re.I)
                        and "/travel/flights/booking" in href
                        and href != previous_url):
                    return href
        except Exception:
            continue
    return ""


def _close():
    global _RUNTIME, _PLAYWRIGHT, _BROWSER, _CONTEXT, _PAGE
    for resource in (_PAGE, _CONTEXT, _BROWSER):
        if resource is not None:
            try:
                resource.close()
            except Exception:
                pass
    if _PLAYWRIGHT is not None:
        try:
            _PLAYWRIGHT.stop()
        except Exception:
            pass
    _RUNTIME = _PLAYWRIGHT = _BROWSER = _CONTEXT = _PAGE = None


atexit.register(_close)


def _page():
    global _RUNTIME, _PLAYWRIGHT, _BROWSER, _CONTEXT, _PAGE
    if _PAGE is not None:
        return _PAGE
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise BrowserRuntimeError("Brak modułu Playwright dla odczytu Google") from exc
    try:
        _PLAYWRIGHT = sync_playwright().start()
        try:
            _BROWSER = _PLAYWRIGHT.chromium.launch(channel="chrome", headless=True)
        except Exception:
            # Local development may have Playwright Chromium instead of the
            # Chrome channel.  Production runners normally use the first path.
            _BROWSER = _PLAYWRIGHT.chromium.launch(headless=True)
        _CONTEXT = _BROWSER.new_context(
            locale="en-US",
            timezone_id="Europe/Warsaw",
            viewport={"width": 1440, "height": 1100},
        )
        _PAGE = _CONTEXT.new_page()
        # A shell can load with HTTP 200 while the actual results are refused.
        # Retain only a fixed reason code and stop this browser on the first refusal.
        page = _PAGE
        page._radar_block = None
        def observe(response):
            if not page._radar_block:
                page._radar_block = _response_block(response)
        page.on("response", observe)
        return _PAGE
    except Exception as exc:
        _close()
        raise BrowserRuntimeError("Nie udało się uruchomić Chrome: %s" % type(exc).__name__) from exc


def _load_cards(page, url, returning=False, *, probe=False):
    """Load cards with bounded retries for Google's slow/consent renders."""
    last_error = None
    blank_pages = 0
    for attempt in range(3):
        response = None
        try:
            if page is _PAGE and page._radar_block:
                raise BrowserBlockedError("Google: %s" % page._radar_block)
            _consume_query_slot()
            _pace_navigation()
            response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            if getattr(response, "status", None) in {403, 409, 429, 503}:
                raise BrowserBlockedError("Google: http_status")
            redirect_block = page_block_reason(getattr(page, "url", ""))
            if redirect_block:
                raise BrowserBlockedError("Google: %s (strona docelowa)" % redirect_block)
            _dismiss_consent(page)
            # Wait for the actual cards below; headings also appear on
            # incomplete/error shells and can otherwise waste another 25 s.
            cards = []
            seen = set()
            labels = _wait_for_cards(page, retry_available=not probe and attempt < 2)
            for label in labels:
                label = " ".join((label or "").split())
                if not label or label in seen:
                    continue
                seen.add(label)
                try:
                    cards.append(parse_card_label(label))
                except BrowserParseError:
                    continue
            if cards:
                return cards
            last_error = BrowserParseError(
                "Google zwrócił karty bez pełnej ceny/czasu/przesiadek"
            )
        except BrowserBlockedError as exc:
            status = getattr(response, "status", None) or "?"
            phase = "powrót" if returning else "wylot"
            raise BrowserBlockedError("%s; HTTP %s, %s, próba %d" % (exc, status, phase, attempt+1)) from exc
        except BrowserNoFlightsError:
            raise
        except BrowserCapacityError:
            # Capacity is a deliberate global safety stop, not a malformed
            # Google response. Preserve the type so the scanner can stop and
            # leave the unprocessed queue items due for the next run.
            raise
        except Exception as exc:
            if hasattr(page, "is_closed") and page.is_closed():
                raise BrowserRuntimeError("Chrome zakończył pracę podczas skanu") from exc
            last_error = exc
            try:
                body = " ".join(page.locator("body").inner_text(timeout=5000).lower().split())
            except Exception:
                body = ""
            _check_block(page, body, "błąd odczytu")
            if probe and isinstance(exc, (BrowserMissingCardsError, BrowserTransientEmptyError)):
                kind = ("reload" if isinstance(exc, BrowserTransientEmptyError) else
                        "empty" if not body else "loading" if "loading" in body else
                        "results" if "search results" in body else "other")
                raise BrowserMissingCardsError(
                    "Próba wznowienia: brak kart (HTTP %s, ekran: %s)" %
                    (getattr(response, "status", None) or "?", kind)) from exc
            if isinstance(exc, BrowserMissingCardsError):
                blank_pages += 1
                if blank_pages >= 2:
                    phase = "powrót" if returning else "wylot"
                    # Two full waits with no cards are a source failure, not
                    # evidence of no fares. Leave the next poll to the queue.
                    raise BrowserMissingCardsError(
                        "Dwie strony bez kart lotów (%s; HTTP %s)" %
                        (phase, getattr(response, "status", None) or "?")
                    ) from exc
        if attempt < 2:
            # The first post-consent navigation on a cold GitHub runner can
            # need more time for Google's result RPC. Keep this bounded so a
            # real block still fails quickly and the browser budget remains
            # finite.
            page.wait_for_timeout(1800 * (attempt + 1))
    direction = "powrotnych" if returning else "wylotowych"
    raise BrowserParseError(
        "Awaryjny Chrome po trzech próbach nie znalazł kart %s: %s"
        % (direction, str(last_error)[:120])
    ) from last_error


def _outbound_candidates(cards, maximum=3):
    """Pick complementary outbound choices without exploding browser traffic."""
    if not cards:
        return []
    cheapest = min(cards, key=lambda item: (item["price_pln"], item["duration_h"], item["stops"]))
    practical = min(
        cards,
        key=lambda item: (
            item["price_pln"] + max(0, item["duration_h"] - 24) * 350 + item["stops"] * 120,
            item["duration_h"],
            item["price_pln"],
        ),
    )
    shortest = min(cards, key=lambda item: (item["duration_h"], item["price_pln"], item["stops"]))
    selected = []
    for card in (practical, cheapest, shortest):
        if card not in selected:
            selected.append(card)
        if len(selected) >= maximum:
            break
    return selected


def _one_way_cards(url, cards):
    """Keep every priced rendered card without reloading the same search.

    One-way alerts require the rendered fare, not a checkout URL. Reloading
    three times just to look for optional booking links wasted most of the
    scan budget and also discarded all but three available itineraries.
    """
    verified = []
    for card in cards:
        item = dict(card)
        item.pop("_label", None)
        item.update({
            "round_trip_verified": True,
            "purchase_link_verified": False,
            "outbound_duration_h": card["duration_h"],
            "outbound_stops": card["stops"],
            "return_duration_h": None,
            "return_stops": None,
            "return_departure": "",
            "link": url,
        })
        verified.append(item)
    return verified


def _endpoints(label):
    match = re.search(r"\bLeaves (.+?) at .+? and arrives at (.+?) at ", label, re.I)
    return tuple(s.strip().casefold() for s in match.groups()) if match else ()


def _live_returns(page, outbound, original_url):
    """Reuse only a stable, complete reverse list after the return heading.

    An in-place navigation can leave stale outbound labels or partially
    populated cards on screen. Any ambiguity uses the normal reload path.
    """
    global _LIVE_RETURNS
    endpoints = _endpoints(outbound["_label"])
    if not endpoints or not page.url or page.url == original_url:
        return []
    previous = None
    for _ in range(5):
        body = _visible_body_text(page)
        _check_block(page, body, "lista powrotów")
        if "something went wrong" in body or "no results returned" in body:
            return []
        if page.locator('[role="progressbar"]:visible, [aria-busy="true"]:visible').count():
            previous = None
            page.wait_for_timeout(300)
            continue
        labels = _card_labels(page)
        snapshot = (page.url, tuple(labels))
        if (labels and snapshot == previous and page.url != original_url
                and all(_endpoints(label) == endpoints[::-1] for label in labels)):
            try:
                cards = [parse_card_label(label) for label in labels]
            except BrowserParseError:
                pass
            else:
                # Account for the return page opened by the click even though
                # it required no second navigation. Keep the same page cap.
                _consume_query_slot()
                _LIVE_RETURNS += 1
                return cards
        previous = snapshot
        page.wait_for_timeout(300)
    return []


def fetch_rendered(url, return_date=None, *, probe=False):
    """Return normalized one-way or fully verified round-trip cards."""
    page = _page()
    outbound_cards = _load_cards(page, url, probe=probe)
    if not return_date:
        verified = _one_way_cards(url, outbound_cards)
        if not verified:
            raise BrowserParseError("Nie udało się potwierdzić linku rezerwacji dla lotu w jedną stronę")
        return verified

    combined = []
    no_return_flights = False
    return_parse_failures = 0
    for candidate_index, outbound in enumerate(_outbound_candidates(outbound_cards)):
        # Two complementary outbound choices provide airline variety.  A
        # third is attempted only when both produced no valid return.
        if candidate_index >= 2 and combined:
            break
        # Reload the original list so every candidate is selected from a clean
        # state.  Exact accessible name avoids brittle CSS classes.
        if candidate_index:
            _load_cards(page, url)
        try:
            original_url = page.url
            if not _click_card(page, outbound["_label"]):
                raise BrowserParseError("Nie znaleziono wybranej karty wylotowej Google")
            heading_confirmed = True
            try:
                page.get_by_role("heading", name="Returning flights", exact=True).wait_for(timeout=25000)
            except Exception:
                heading_confirmed = False
            _check_block(page, _visible_body_text(page), "wybór powrotu")
            inbound_cards = []
            if heading_confirmed:
                try:
                    inbound_cards = _live_returns(page, outbound, original_url)
                except (BrowserBlockedError, BrowserCapacityError):
                    raise
                except Exception:
                    # The page can change while inspecting a client-side transition.
                    pass
            return_url = page.url
            if not inbound_cards:
                inbound_cards = _load_cards(page, return_url, returning=True)
            endpoints = _endpoints(outbound["_label"])
            inbound_cards = [card for card in inbound_cards
                             if card["_label"] != outbound["_label"] and
                             ((_endpoints(card["_label"]) == endpoints[::-1]) if endpoints and
                              _endpoints(card["_label"]) else heading_confirmed)]
            if not inbound_cards:
                raise BrowserParseError("Karty nie potwierdzają odwrotnego kierunku lotu")
        except (BrowserBlockedError, BrowserCapacityError):
            raise
        except BrowserNoFlightsError:
            no_return_flights = True
            continue
        except BrowserParseError:
            return_parse_failures += 1
            continue
        except Exception:
            return_parse_failures += 1
            continue
        inbound_cards.sort(key=lambda item: (
            item["price_pln"] + max(0, item["duration_h"] - 24) * 350 + item["stops"] * 120,
            item["price_pln"], item["duration_h"],
        ))
        for inbound in inbound_cards:
            # The confirmed return card carries the complete price. A
            # checkout link is optional. Don't reload for each option or
            # discard the fifth (possibly the only matching) return.
            airlines = outbound["airline_name"]
            if inbound["airline_name"].lower() not in airlines.lower():
                airlines += " / " + inbound["airline_name"]
            combined.append({
                "airline_name": airlines,
                "price_pln": inbound["price_pln"],
                "duration_h": max(outbound["duration_h"], inbound["duration_h"]),
                "stops": max(outbound["stops"], inbound["stops"]),
                "departure": outbound["departure"],
                "aircraft": "",
                "round_trip_verified": True,
                "purchase_link_verified": False,
                "outbound_duration_h": outbound["duration_h"],
                "outbound_stops": outbound["stops"],
                "return_duration_h": inbound["duration_h"],
                "return_stops": inbound["stops"],
                "return_departure": inbound["departure"],
                "link": return_url or url,
            })
    if not combined:
        # A positively empty return list is not the same as a failed read.
        if no_return_flights and not return_parse_failures:
            raise BrowserNoFlightsError("Google nie znalazł potwierdzonego lotu powrotnego")
        raise BrowserParseError("Nie udało się potwierdzić odcinka powrotnego w Google")
    return combined

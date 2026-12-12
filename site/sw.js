// Never cache a session, private fares, user identifiers or invitation URLs.
self.addEventListener("fetch", event => {
  if (event.request.mode !== "navigate" || new URL(event.request.url).origin !== self.location.origin) return;
  event.respondWith(fetch(event.request).catch(()=>new Response(
    '<!doctype html><html lang="pl"><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Flight Radar</title><h1>Brak połączenia</h1><p>Połącz się z internetem i odśwież stronę, aby sprawdzić ceny.</p></html>',
    {headers:{"Content-Type":"text/html; charset=utf-8","Cache-Control":"no-store"}})));
});

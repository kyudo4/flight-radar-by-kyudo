-- Owner-scoped favorites. Do not touch match.updated_at or alert state on a bookmark.
create table if not exists public.radar_bookmarks (
  match_id uuid primary key references public.user_matches(id) on delete cascade,
  user_id uuid not null references public.profiles(id) on delete cascade
);
alter table public.radar_bookmarks enable row level security;
revoke all on public.radar_bookmarks from public,anon,authenticated;
create or replace function public.radar_bookmark(p_id uuid,p_saved boolean)
returns boolean language plpgsql security definer set search_path=public as $$
begin
  if not exists(select from public.user_matches x where x.id=p_id and x.user_id=auth.uid()
        and public.is_active_user(x.user_id)) then return false; end if;
  if p_saved then
    insert into public.radar_bookmarks values (p_id,auth.uid()) on conflict do nothing;
  else
    delete from public.radar_bookmarks where match_id=p_id and user_id=auth.uid();
  end if;
  return true;
end $$;
revoke all on function public.radar_bookmark(uuid,boolean) from public,anon;
grant execute on function public.radar_bookmark(uuid,boolean) to authenticated;

-- One row per active monitor, not just the first page of offers.
create or replace function public.radar_overview()
returns table(monitor_id uuid, offers integer, cheapest integer, calendar jsonb, near_misses jsonb)
language sql stable security definer set search_path=public as $$
  select m.id, coalesce(sum(d.n),0)::integer,min(d.best),
    coalesce(jsonb_agg(to_jsonb(d) order by d.day) filter(where d.day is not null),'[]'),
    (select coalesce(jsonb_agg(to_jsonb(s) order by s.price),'[]') from (
       select distinct on (q.last_report->>'reason') q.origin,q.destination,q.travel_date,q.return_date,
         q.last_report->>'reason' reason,(q.last_report->>'near')::int price
       from public.monitor_scan_items q where q.monitor_id=m.id and q.queue_generation=m.queue_generation
       and q.last_scanned_at>now()-interval '24 hours' and q.travel_date>=current_date
       and q.last_report ? 'near' order by q.last_report->>'reason', (q.last_report->>'near')::int
    ) s)
  from public.monitors m left join lateral (
    select f.travel_date as day,count(*) n,min(f.price_pln) best
    from public.user_matches x join public.flight_offers f on f.id=x.offer_id
    where x.monitor_id=m.id and x.user_id=m.user_id and x.visible and f.travel_date>=current_date
      and f.verification_status='verified' and f.last_seen_at>now()-interval '24 hours'
      and public.offer_matches_monitor_filters(f.id,m.filters)
    group by f.travel_date
  ) d on true
  where m.user_id=auth.uid() and public.is_active_user(m.user_id) and m.status='active'
  group by m.id
$$;
revoke all on function public.radar_overview() from public,anon;
grant execute on function public.radar_overview() to authenticated;

create or replace function public.radar_offers(
  p_limit integer default 40,
  p_offset integer default 0,
  p_query text default '',
  p_cabin text default '',
  p_min_stars integer default 0,
  p_freshness text default 'fresh',
  p_sort text default 'newest',
  p_airport_codes text[] default '{}'::text[],
  p_monitor uuid default null, p_saved boolean default false, p_day date default null
)
returns table(
  match_id uuid,
  monitor_id uuid,
  offer_id uuid,
  stars integer,
  feedback text,
  notified_at timestamptz,
  updated_at timestamptz,
  fingerprint text,
  source text,
  route text,
  origin text,
  destination text,
  travel_date date,
  return_date date,
  trip_type text,
  cabin text,
  airline text,
  airline_name text,
  price_pln integer,
  duration_minutes integer,
  stops integer,
  aircraft text,
  link text,
  tags jsonb,
  raw jsonb,
  last_seen_at timestamptz,
  verification_status text,
  verification_note text, bookmarked boolean, total_count bigint, other_min integer
)
language sql
stable
security definer
set search_path = public
as $$
  select matches.id, matches.monitor_id, matches.offer_id, matches.stars,
         matches.feedback, matches.notified_at, matches.updated_at,
         offer.fingerprint, offer.source, offer.route, offer.origin,
         offer.destination, offer.travel_date, offer.return_date,
         offer.trip_type, offer.cabin, offer.airline, offer.airline_name,
         offer.price_pln, offer.duration_minutes, offer.stops, offer.aircraft,
         offer.link, offer.tags, offer.raw, offer.last_seen_at,
         case when offer.verification_status='verified' and offer.last_seen_at <= now()-interval '24 hours'
              then 'stale' else offer.verification_status end, offer.verification_note, b.match_id is not null, count(*) over(),
         (select min(f2.price_pln) from public.user_matches x2 join public.flight_offers f2 on f2.id=x2.offer_id
          where x2.monitor_id=matches.monitor_id and x2.user_id=matches.user_id and x2.visible
          and f2.origin=offer.origin and f2.destination=offer.destination and f2.cabin=offer.cabin
          and f2.trip_type=offer.trip_type and (f2.travel_date,f2.return_date) is distinct from (offer.travel_date,offer.return_date)
          and f2.verification_status='verified' and f2.last_seen_at>now()-interval '24 hours' and f2.travel_date>=current_date
          and public.offer_matches_monitor_filters(f2.id,monitor.filters))
  from public.user_matches matches
  join public.monitors monitor on monitor.id = matches.monitor_id
  join public.flight_offers offer on offer.id = matches.offer_id
  left join public.radar_bookmarks b on b.match_id=matches.id and b.user_id=matches.user_id
  where (p_monitor is null or matches.monitor_id=p_monitor)
    and (not p_saved or b.match_id is not null)
    and (p_day is null or offer.travel_date=p_day)
    and matches.user_id = auth.uid()
    and public.is_active_user(matches.user_id)
    and monitor.status = 'active' and monitor.user_id=matches.user_id and offer.travel_date>=current_date
    and matches.visible
    and public.offer_matches_monitor_filters(offer.id, monitor.filters)
    and (
      nullif(trim(coalesce(p_query, '')), '') is null
      or lower(coalesce(offer.route, '')) like '%' || lower(trim(p_query)) || '%'
      or lower(coalesce(offer.airline_name, '')) like '%' || lower(trim(p_query)) || '%'
      or lower(coalesce(offer.source, '')) like '%' || lower(trim(p_query)) || '%'
      or upper(offer.origin) = any(coalesce(p_airport_codes, '{}'::text[]))
      or upper(offer.destination) = any(coalesce(p_airport_codes, '{}'::text[]))
    )
    and (nullif(trim(coalesce(p_cabin, '')), '') is null or upper(offer.cabin) = upper(trim(p_cabin)))
    and matches.stars >= greatest(coalesce(p_min_stars, 0), 0)
    and (
      coalesce(p_freshness, 'fresh') = 'all'
      or (p_freshness = 'fresh' and offer.verification_status = 'verified' and offer.last_seen_at > now()-interval '24 hours')
      or (p_freshness = 'stale' and (offer.verification_status = 'stale'
          or (offer.verification_status='verified' and offer.last_seen_at<=now()-interval '24 hours')))
    )
  order by
    case when p_sort = 'price' then offer.price_pln end asc nulls last,
    case when p_sort = 'stars' then matches.stars end desc nulls last,
    case when p_sort = 'newest' then matches.updated_at end desc nulls last,
    matches.updated_at desc, matches.id desc
  limit least(greatest(coalesce(p_limit, 40), 1), 100)
  offset greatest(coalesce(p_offset, 0), 0);
$$;

revoke all on function public.radar_offers(integer, integer, text, text, integer, text, text, text[],uuid,boolean,date) from public, anon;
grant execute on function public.radar_offers(integer, integer, text, text, integer, text, text, text[],uuid,boolean,date) to authenticated;

alter table public.scan_runs add column if not exists sources jsonb;
create schema if not exists radar_private;
revoke all on schema radar_private from public,anon,authenticated;
create table if not exists radar_private.timer (
  singleton boolean primary key default true check(singleton),
  ticket uuid, tick timestamptz, dispatched timestamptz, delivery timestamptz, outcome text
);
insert into radar_private.timer(singleton) values(true) on conflict do nothing;
revoke all on radar_private.timer from public,anon,authenticated;

create or replace function public.consume_radar_tick(p_ticket uuid)
returns text language plpgsql security definer set search_path=public as $$
declare t radar_private.timer; last_run public.scan_runs;
begin
  update radar_private.timer set ticket=null,outcome='idle'
  where ticket=p_ticket and tick>now()-interval '3 minutes' returning * into t;
  if not found then return null; end if;
  select * into last_run from public.scan_runs order by started_at desc limit 1;
  if coalesce(t.dispatched,'epoch') < now()-interval '90 minutes'
    and coalesce(last_run.finished_at,last_run.started_at,'epoch') < now()-interval '95 minutes'
    and not exists(select from public.scan_runs where status='blocked' and finished_at>now()-interval '6 hours')
    and exists(select from public.monitors m join public.profiles p on p.id=m.user_id
         where m.status='active' and p.status='active' and (m.expires_at is null or m.expires_at>=current_date)
         and (m.next_scan_at is null or m.next_scan_at<=now() or exists(
          select from public.monitor_scan_items q where q.monitor_id=m.id and q.next_scan_at<=now()
          and q.queue_generation=m.queue_generation))) then
    update radar_private.timer set dispatched=now(),outcome='scan';
    return 'scan';
  end if;
  if coalesce(t.delivery,'epoch')<now()-interval '25 minutes' and exists(
    select from public.telegram_outbox where (status in ('pending','retry') and available_at<now()-interval '15 minutes')
       or (status='sending' and updated_at<now()-interval '20 minutes')) then
    update radar_private.timer set delivery=now(),outcome='delivery';
    return 'delivery';
  end if;
  return 'idle';
end $$;
revoke all on function public.consume_radar_tick(uuid) from public,anon,authenticated;
grant execute on function public.consume_radar_tick(uuid) to service_role;

create or replace function public.radar_admin()
returns jsonb language plpgsql stable security definer set search_path=public as $$
begin
  if not public.is_admin() then raise exception 'Brak uprawnień'; end if;
  return jsonb_build_object(
    'timer',(select jsonb_build_object('tick',tick,'last_scan_request',dispatched,'waiting',ticket is not null) from radar_private.timer),
    'sources',(select sources from public.scan_runs where sources is not null order by started_at desc limit 1),
    'charters',(select checked_at from public.charter_catalog where id=1),
    'rows',(select coalesce(jsonb_agg(to_jsonb(rowdata)),'[]') from (
      select m.user_id,m.id,m.name,m.created_at,
        (select max(q.last_scanned_at) from public.monitor_scan_items q where q.monitor_id=m.id and q.queue_generation=m.queue_generation) as checked,
        (select count(*) from public.monitor_scan_items q where q.monitor_id=m.id and q.queue_generation=m.queue_generation) as total,
        (select count(*) from public.monitor_scan_items q where q.monitor_id=m.id and q.queue_generation=m.queue_generation
          and q.last_scanned_at>now()-interval '24 hours') as recent,
        (select count(*) from public.monitor_scan_items q where q.monitor_id=m.id and q.queue_generation=m.queue_generation
          and q.last_report ? 'failed') as failed,
        (select count(*) from public.user_matches x join public.flight_offers f on x.offer_id=f.id where x.monitor_id=m.id
          and x.visible and f.verification_status='verified' and f.last_seen_at>now()-interval '24 hours'
          and f.travel_date>=current_date and public.offer_matches_monitor_filters(f.id,m.filters)) as found,
        (select count(*) from public.telegram_outbox o where o.monitor_id=m.id and o.status='sent'
          and o.sent_at>now()-interval '24 hours') as sent
      from public.monitors m join public.profiles p on p.id=m.user_id where m.status='active' and p.status='active'
      order by m.user_id,m.name
    ) rowdata)
  );
end $$;
revoke all on function public.radar_admin() from public,anon;
grant execute on function public.radar_admin() to authenticated;
create or replace function public.claim_radar_notice(p_user uuid,p_key text,p_monitor uuid,
    p_generation bigint,p_item jsonb)
returns jsonb language plpgsql security definer set search_path = public as $$
declare
  chat text;
  price integer;
  threshold numeric;
  ticket uuid;
  is_admin_notice boolean := p_monitor is null;
begin
  select c.chat_id into chat from public.telegram_connections c join public.profiles p on p.id=c.user_id
  where c.user_id=p_user and p.status='active' and (not is_admin_notice or p.role='admin');
  if chat is null then return null; end if;
  if not is_admin_notice then
    select coalesce((m.telegram_rules->>'drop_percent')::numeric,10) into threshold
    from public.monitors m join public.monitor_charters b on b.monitor_id=m.id
    where m.id=p_monitor and m.user_id=p_user and m.status='active'
      and m.queue_generation=p_generation and b.generation=p_generation
      and b.checked_at > now()-interval '12 hours'
      and exists (select from jsonb_array_elements(b.items) r where r=p_item)
      and p_item->>'kind' in ('direct','combined','round_trip','feeder')
      and (p_item#>>'{leg,depart_at}')::timestamptz>now()
      and (p_item->>'price')::int between 1 and (m.filters->>'budget_pln')::int;
    if not found then return null; end if;
    price := (p_item->>'price')::integer;
  end if;
  insert into public.radar_receipts as old(user_id,notice_key,token,next_try,expires_at)
  values(p_user,p_key,gen_random_uuid(),now()+interval '15 minutes',now()+interval '45 days')
  on conflict(user_id,notice_key) do update set token=excluded.token,next_try=excluded.next_try,expires_at=excluded.expires_at
  where old.next_try<=now() and (old.sent_at is null or
      (not is_admin_notice and price < old.sent_price and price<=old.sent_price*(1-threshold/100)))
  returning token into ticket;
  if ticket is null then return null; end if;
  return jsonb_build_object('token',ticket,'chat_id',chat);
end $$;
revoke all on function public.claim_radar_notice(uuid,text,uuid,bigint,jsonb) from public,anon,authenticated;
grant execute on function public.claim_radar_notice(uuid,text,uuid,bigint,jsonb) to service_role;
-- The background worker has no browser session. Validate the active recipient
-- through the actual owner relation, not the interactive auth.uid() predicate.
create or replace function public.claim_telegram_outbox(p_limit integer default 50)
returns setof public.telegram_outbox
language plpgsql security definer set search_path = public as $$
begin
  return query
  with candidates as (
    select o.id, exists(
      select from public.user_matches x
      join public.monitors m on m.id=x.monitor_id and m.user_id=x.user_id
      join public.flight_offers f on f.id=x.offer_id
      join public.telegram_connections c on c.user_id=x.user_id
      join public.profiles recipient on recipient.id=x.user_id and recipient.status='active'
      where x.id=o.match_id and x.monitor_id=o.monitor_id and x.user_id=o.user_id
        and x.visible and m.status='active'
        and m.queue_generation=o.generation and c.chat_id=o.chat_id
        and f.price_pln=o.price_pln and f.verification_status='verified'
        and f.last_seen_at>now()-interval '24 hours' and f.travel_date>=current_date
        and public.offer_matches_monitor_filters(f.id,m.filters)
    ) as valid
    from public.telegram_outbox o
    where (o.status in ('pending','retry') and o.available_at<=now())
       or (o.status='sending' and o.updated_at<=now()-interval '15 minutes')
    order by o.available_at,o.created_at,o.id
    limit greatest(1,least(coalesce(p_limit,50),200))
    for update of o skip locked
  ), changed as (
    update public.telegram_outbox o
    set status=case when c.valid then 'sending' else 'dead' end,
        -- Discarded, unsent alerts must not block a later verified price.
        dedupe_key=case when c.valid then o.dedupe_key else 'obsolete:'||o.id::text end,
        attempts=o.attempts+1, updated_at=now(),
        last_error=case when not c.valid then 'Nieaktualna oferta, monitor lub odbiorca' end
    from candidates c where c.id=o.id returning o.*
  ) select * from changed where status='sending';
end $$;
revoke all on function public.claim_telegram_outbox(integer) from public,anon,authenticated;
grant execute on function public.claim_telegram_outbox(integer) to service_role;

create or replace function public.admin_delivery_summary()
returns jsonb
language sql stable security definer set search_path = public as $$
  select jsonb_build_object(
    'pending', count(*) filter (where status in ('pending', 'retry', 'sending')),
    'sent_24h', count(*) filter (where status = 'sent' and sent_at >= now() - interval '24 hours'),
    'failed', count(*) filter (where status = 'dead' and dedupe_key not like 'obsolete:%'),
    'last_sent_at', max(sent_at)
  )
  from public.telegram_outbox
  where public.is_admin();
$$;
notify pgrst,'reload schema';

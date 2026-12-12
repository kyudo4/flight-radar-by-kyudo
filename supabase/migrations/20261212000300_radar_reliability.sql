-- Task outcomes are overwritten in place. No per-scan history of rejected fares.
alter table public.monitor_scan_items add column if not exists last_report jsonb;

create or replace function public.clear_radar_report()
returns trigger language plpgsql set search_path = public as $$
begin
  new.last_report := null;
  new.last_scanned_at := null;
  return new;
end $$;
revoke all on function public.clear_radar_report() from public, anon, authenticated;
drop trigger if exists clear_radar_report on public.monitor_scan_items;
create trigger clear_radar_report before update of queue_generation on public.monitor_scan_items
for each row when (new.queue_generation is distinct from old.queue_generation)
execute function public.clear_radar_report();

create or replace function public.finish_radar_task(p_items jsonb, p_failed boolean, p_at timestamptz)
returns integer language plpgsql security definer set search_path = public as $$
declare
  n integer;
begin
  update public.monitor_scan_items q
  set last_report = case when p_failed then '{"failed":1}'::jsonb else t.report end,
      last_scanned_at = case when p_failed then q.last_scanned_at else p_at end,
      next_scan_at = p_at + case when p_failed then interval '1 hour' else interval '6 hours' end
  from jsonb_to_recordset(p_items) as t(id uuid, generation bigint, report jsonb), public.monitors m
  where q.id=t.id and m.id=q.monitor_id and m.status='active'
    and q.queue_generation=t.generation and m.queue_generation=t.generation;
  get diagnostics n = row_count;
  return n;
end $$;
revoke all on function public.finish_radar_task(jsonb,boolean,timestamptz) from public, anon, authenticated;
grant execute on function public.finish_radar_task(jsonb,boolean,timestamptz) to service_role;

create or replace function public.get_monitor_scan_progress(p_monitor_id uuid)
returns jsonb language sql stable security definer set search_path = public as $$
  select jsonb_build_object(
    'total_count',count(q.id), 'due_count',count(q.id) filter(where q.next_scan_at <= now()),
    'scanned_count',count(q.last_scanned_at),
    'recent_count',count(q.id) filter(where q.last_scanned_at > now()-interval '24 hours'),
    'failed',count(q.id) filter(where q.last_report ? 'failed'),
    'no_flights',count(q.id) filter(where q.last_report='{}'::jsonb and q.last_scanned_at is not null),
    'budget',coalesce(sum((q.last_report->>'budget')::int),0),
    'duration',coalesce(sum((q.last_report->>'duration')::int),0),
    'stops',coalesce(sum((q.last_report->>'stops')::int),0),
    'airline',coalesce(sum((q.last_report->>'airline')::int),0),
    'unconfirmed',coalesce(sum((q.last_report->>'unconfirmed')::int),0),
    'matched',coalesce(sum((q.last_report->>'matched')::int),0))
  from public.monitors m left join public.monitor_scan_items q
    on q.monitor_id=m.id and q.queue_generation=m.queue_generation
  where m.id=p_monitor_id and m.user_id=auth.uid() and public.is_active_user(m.user_id)
  group by m.id
$$;
revoke all on function public.get_monitor_scan_progress(uuid) from public, anon;
grant execute on function public.get_monitor_scan_progress(uuid) to authenticated;

-- One receipt per charter itinerary/admin incident, never store the chat or message.
create table if not exists public.radar_receipts (
  user_id uuid not null references public.profiles(id) on delete cascade,
  notice_key text not null,
  token uuid not null,
  next_try timestamptz not null,
  sent_at timestamptz,
  sent_price integer,
  expires_at timestamptz not null,
  primary key(user_id,notice_key)
);
alter table public.radar_receipts enable row level security;
revoke all on public.radar_receipts from public,anon,authenticated;
grant select,update,delete on public.radar_receipts to service_role;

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
      and p_item->>'kind' in ('direct','combined','round_trip')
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

-- Validate the recipient, current filter generation and current price again at delivery.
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
      where x.id=o.match_id and x.monitor_id=o.monitor_id and x.user_id=o.user_id
        and x.visible and m.status='active' and public.is_active_user(x.user_id)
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

create or replace function public.get_my_offer_matches(
  p_limit integer default 40,
  p_offset integer default 0,
  p_query text default '',
  p_cabin text default '',
  p_min_stars integer default 0,
  p_freshness text default 'fresh',
  p_sort text default 'newest',
  p_airport_codes text[] default '{}'::text[]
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
  verification_note text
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
              then 'stale' else offer.verification_status end, offer.verification_note
  from public.user_matches matches
  join public.monitors monitor on monitor.id = matches.monitor_id
  join public.flight_offers offer on offer.id = matches.offer_id
  where matches.user_id = auth.uid()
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

revoke all on function public.get_my_offer_matches(integer, integer, text, text, integer, text, text, text[]) from public, anon;
grant execute on function public.get_my_offer_matches(integer, integer, text, text, integer, text, text, text[]) to authenticated;

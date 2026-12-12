-- Owner-scoped queue inspection and single-combination priority requests.
alter table public.monitor_scan_items add column if not exists recheck_at timestamptz;
alter table public.monitor_scan_items add column if not exists requested_at timestamptz;
alter table radar_private.timer add column if not exists request_id bigint;
alter table radar_private.timer add column if not exists last_http int;
alter table radar_private.timer add column if not exists last_attempt timestamptz;


create or replace function public.radar_route(p_monitor uuid,p_origin text,p_destination text,p_day date)
returns table (back date,cabin text,checked timestamptz,due timestamptz,report jsonb,priority boolean)
language sql stable security definer set search_path=public as $$
  select q.return_date,q.cabin,q.last_scanned_at,q.next_scan_at,q.last_report,q.recheck_at is not null
  from public.monitor_scan_items q join public.monitors m on m.id=q.monitor_id
  where m.user_id=auth.uid() and public.is_active_user(m.user_id) and m.id=p_monitor
    and m.status='active' and q.queue_generation=m.queue_generation
    and q.origin=p_origin and q.destination=p_destination and q.travel_date=p_day
  order by q.return_date,q.cabin limit 100
$$;
revoke all on function public.radar_route(uuid,text,text,date) from public,anon;
grant execute on function public.radar_route(uuid,text,text,date) to authenticated;

create or replace function public.radar_recheck(p_match uuid)
returns text language plpgsql security definer set search_path=public as $$
declare mid uuid; qid uuid;
begin
  select m.id into mid from public.monitors m join public.user_matches x on x.monitor_id=m.id
  where x.id=p_match and x.visible and x.user_id=auth.uid() and m.user_id=auth.uid()
    and m.status='active' and public.is_active_user(m.user_id) for update of m;
  if not found then return 'missing'; end if;
  select q.id into qid from public.monitor_scan_items q join public.monitors m on m.id=q.monitor_id
  join public.user_matches x on x.monitor_id=m.id join public.flight_offers f on f.id=x.offer_id
  where x.id=p_match and m.id=mid and q.queue_generation=m.queue_generation
    and q.origin=f.origin and q.destination=f.destination and q.travel_date=f.travel_date
    and q.return_date is not distinct from f.return_date
    and lower(replace(f.cabin,'_','-'))=lower(replace(q.cabin,'_','-'))
    and f.travel_date >= (now() at time zone 'Europe/Warsaw')::date
    and public.offer_matches_monitor_filters(f.id,m.filters) for update of q;
  if not found then return 'missing'; end if;
  if exists(select from public.monitor_scan_items where id=qid and recheck_at is not null) then return 'queued'; end if;
  if exists(select from public.monitor_scan_items where monitor_id=mid and requested_at>now()-interval '10 minutes')
    then return 'cooldown'; end if;
  update public.monitor_scan_items set recheck_at=now(),requested_at=now(),next_scan_at=now() where id=qid;
  update public.monitors set next_scan_at=now() where id=mid;
  return 'queued';
end $$;
revoke all on function public.radar_recheck(uuid) from public,anon;
grant execute on function public.radar_recheck(uuid) to authenticated;

create or replace function public.radar_clear_request()
returns trigger language plpgsql set search_path=public as $$
begin
  if new.queue_generation is distinct from old.queue_generation then
    new.requested_at=null;
    new.recheck_at=null;
  elsif new.last_scanned_at is distinct from old.last_scanned_at or new.last_report ? 'failed' then
    new.recheck_at=null;
  end if;
  return new;
end $$;
revoke all on function public.radar_clear_request() from public,anon,authenticated;
drop trigger if exists clear_radar_request on public.monitor_scan_items;
create trigger clear_radar_request before update of queue_generation,last_scanned_at,last_report
  on public.monitor_scan_items for each row execute function public.radar_clear_request();

create or replace function public.radar_delivery(p_ids uuid[])
returns table(match_id uuid,price int,state text,delivered timestamptz)
language sql stable security definer set search_path=public as $$
  select o.match_id,o.price_pln,case when o.sent_at is not null then 'sent' else o.status end,o.sent_at
  from public.telegram_outbox o
  where o.user_id=auth.uid() and public.is_active_user(o.user_id)
    and o.match_id=any(p_ids[1:100]) and o.dedupe_key not like 'obsolete:%'
  order by o.created_at desc,o.id desc limit 500
$$;
revoke all on function public.radar_delivery(uuid[]) from public,anon;
grant execute on function public.radar_delivery(uuid[]) to authenticated;

create or replace function public.complete_telegram_outbox(p_outbox_id uuid)
returns boolean language plpgsql security definer set search_path=public as $$
declare receipt public.telegram_outbox;
begin
  select * into receipt from public.telegram_outbox where id=p_outbox_id for update;
  if not found then return false; end if;
  if receipt.status='sent' then return true; end if;
  if receipt.status<>'sending' then return false; end if;
  update public.telegram_outbox set status='sent',sent_at=coalesce(sent_at,now()),
    last_error=null,updated_at=now() where id=p_outbox_id returning * into receipt;
  update public.user_matches set notified_at=receipt.sent_at,last_notified_price=receipt.price_pln,
    notified_generation=receipt.generation,updated_at=now()
    where id=receipt.match_id and user_id=receipt.user_id and monitor_id=receipt.monitor_id
      and (notified_at is null or notified_at<=receipt.sent_at);
  return true;
end $$;
revoke all on function public.complete_telegram_outbox(uuid) from public,anon,authenticated;
grant execute on function public.complete_telegram_outbox(uuid) to service_role;

create or replace function public.claim_telegram_outbox(p_limit integer default 50)
returns setof public.telegram_outbox
language plpgsql security definer set search_path = public as $$
begin
  -- Repair accepted deliveries without ever claiming them for another send.
  perform public.complete_telegram_outbox(o.id) from public.telegram_outbox o
    where o.status='sending' and o.sent_at is not null order by o.sent_at limit 100;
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
       or (o.status='sending' and o.sent_at is null and o.updated_at<=now()-interval '15 minutes')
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
    update radar_private.timer set dispatched=now(),last_attempt=now(),last_http=null,outcome='scan' where singleton;
    return 'scan';
  end if;
  if coalesce(t.delivery,'epoch')<now()-interval '25 minutes' and exists(
    select from public.telegram_outbox where (status in ('pending','retry') and available_at<now()-interval '15 minutes')
       or (status='sending' and updated_at<now()-interval '20 minutes')) then
    update radar_private.timer set delivery=now(),outcome='delivery' where singleton;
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
    'timer',(select jsonb_build_object('tick',tick,'last_scan_request',last_attempt,'last_http',last_http,
      'scan_start',(select min(started_at) from public.scan_runs where started_at>=last_attempt and sources->>'watchdog'='true'),
      'waiting',ticket is not null) from radar_private.timer),
    'source_history',(select coalesce(jsonb_agg(history.sources),'[]') from (
        select sources from public.scan_runs where sources is not null order by started_at desc limit 10
    ) history),
    'sources',(select sources from public.scan_runs where sources is not null order by started_at desc limit 1),
    'charters',(select checked_at from public.charter_catalog where id=1),
    'rows',(select coalesce(jsonb_agg(to_jsonb(rowdata)),'[]') from (
      select m.user_id,m.id,m.name,m.created_at,
        (select count(*) from public.monitor_scan_items q where q.monitor_id=m.id
          and q.queue_generation=m.queue_generation and q.next_scan_at<=now()) as due,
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
  cross join lateral (
    select case when offer.return_date is null then offer.duration_minutes
      when offer.raw->>'outbound_duration_h' ~ '^[0-9]{1,4}([.][0-9]+)?$'
       and offer.raw->>'return_duration_h' ~ '^[0-9]{1,4}([.][0-9]+)?$'
      then 60*((offer.raw->>'outbound_duration_h')::numeric+(offer.raw->>'return_duration_h')::numeric)
      end as minutes
  ) journey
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
    case when p_sort = 'fastest' then nullif(journey.minutes,0) end asc nulls last,
    case when p_sort = 'value' then offer.price_pln + 50*nullif(journey.minutes,0)/60 end asc nulls last,
    case when p_sort = 'price' then offer.price_pln end asc nulls last,
    case when p_sort = 'stars' then matches.stars end desc nulls last,
    case when p_sort = 'newest' then matches.updated_at end desc nulls last,
    matches.updated_at desc, matches.id desc
  limit least(greatest(coalesce(p_limit, 40), 1), 100)
  offset greatest(coalesce(p_offset, 0), 0);
$$;

revoke all on function public.radar_offers(integer, integer, text, text, integer, text, text, text[],uuid,boolean,date) from public, anon;
grant execute on function public.radar_offers(integer, integer, text, text, integer, text, text, text[],uuid,boolean,date) to authenticated;

notify pgrst,'reload schema';

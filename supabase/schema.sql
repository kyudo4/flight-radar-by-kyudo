-- Flight Radar by Kyudo
-- Execute once in Supabase SQL Editor.

create extension if not exists pgcrypto;

-- Keep a small migration ledger for the automated deployment workflow.
create schema if not exists supabase_migrations;
create table if not exists supabase_migrations.schema_migrations (
  version text primary key,
  name text not null,
  statements text[] not null default '{}'::text[]
);

create type public.profile_status as enum ('pending', 'active', 'suspended', 'deleted');
create type public.profile_role as enum ('user', 'admin');

create table public.profiles (
  id uuid primary key references auth.users(id) on delete cascade,
  email text not null,
  display_name text not null default '',
  telegram_user_id text unique,
  role public.profile_role not null default 'user',
  status public.profile_status not null default 'pending',
  quiet_from time,
  quiet_to time,
  created_at timestamptz not null default now(),
  last_seen_at timestamptz
);

create table public.invites (
  id uuid primary key default gen_random_uuid(),
  token_hash text not null unique,
  email text,
  created_by uuid not null references public.profiles(id),
  expires_at timestamptz not null default (now() + interval '7 days'),
  claimed_at timestamptz,
  revoked_at timestamptz,
  created_at timestamptz not null default now()
);

create table public.monitors (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.profiles(id) on delete cascade,
  name text not null,
  status text not null default 'active' check (status in ('active', 'paused', 'expired')),
  filters jsonb not null default '{}'::jsonb,
  app_rules jsonb not null default '{}'::jsonb,
  telegram_rules jsonb not null default '{}'::jsonb,
  expires_at date,
  filters_changed_at timestamptz not null default now(),
  queue_generation bigint not null default 0,
  last_scanned_at timestamptz,
  next_scan_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table public.monitor_scan_items (
  id uuid primary key default gen_random_uuid(),
  monitor_id uuid not null references public.monitors(id) on delete cascade,
  origin text not null,
  destination text not null,
  travel_date date not null,
  return_date date,
  trip_type text not null default 'one_way' check (trip_type in ('one_way', 'round_trip')),
  cabin text not null,
  queue_generation bigint not null default 0,
  last_scanned_at timestamptz,
  next_scan_at timestamptz not null default now(),
  created_at timestamptz not null default now()
);

create table public.flight_offers (
  id uuid primary key default gen_random_uuid(),
  fingerprint text not null unique,
  source text not null,
  route text not null,
  origin text not null,
  destination text not null,
  travel_date date not null,
  return_date date,
  trip_type text not null default 'one_way' check (trip_type in ('one_way', 'round_trip')),
  cabin text not null,
  airline text not null default '',
  airline_name text not null default '',
  price_pln integer,
  duration_minutes integer,
  stops integer,
  departure text,
  aircraft text,
  tags jsonb not null default '[]'::jsonb,
  verification_status text not null default 'verified' check (verification_status in ('verified', 'pending_return', 'pending_verification', 'stale')),
  verification_note text not null default '',
  link text not null default '',
  raw jsonb not null default '{}'::jsonb,
  first_seen_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now()
);

create table public.offer_price_history (
  id bigint generated always as identity primary key,
  offer_id uuid not null references public.flight_offers(id) on delete cascade,
  price_pln integer not null check (price_pln > 0),
  observed_at timestamptz not null default now()
);

-- Write a bounded set of filtered Google results for ONE source query.
-- No user-specific matches, notifications or ratings are shared.
create or replace function public.save_radar_fares(p_fares jsonb)
returns setof public.flight_offers
language plpgsql security invoker set search_path=public as $$
begin
  if jsonb_typeof(p_fares) is distinct from 'array' or jsonb_array_length(p_fares) not between 1 and 50 then
    raise exception 'Expected 1 to 50 fares';
  end if;
  return query
  with saved as (
    insert into public.flight_offers(
      fingerprint,source,route,origin,destination,travel_date,return_date,trip_type,
      cabin,airline,airline_name,price_pln,duration_minutes,stops,departure,aircraft,
      tags,verification_status,verification_note,link,last_seen_at,raw
    )
    select f.fingerprint,f.source,f.route,f.origin,f.destination,f.travel_date,f.return_date,f.trip_type,
      f.cabin,f.airline,f.airline_name,f.price_pln,f.duration_minutes,f.stops,f.departure,f.aircraft,
      f.tags,f.verification_status,f.verification_note,f.link,f.last_seen_at,f.raw
    from jsonb_populate_recordset(null::public.flight_offers,p_fares) f
    order by f.fingerprint
    on conflict(fingerprint) do update set
      source=excluded.source,route=excluded.route,origin=excluded.origin,destination=excluded.destination,
      travel_date=excluded.travel_date,return_date=excluded.return_date,trip_type=excluded.trip_type,
      cabin=excluded.cabin,airline=excluded.airline,airline_name=excluded.airline_name,
      price_pln=excluded.price_pln,duration_minutes=excluded.duration_minutes,stops=excluded.stops,
      departure=excluded.departure,aircraft=excluded.aircraft,tags=excluded.tags,
      verification_status=excluded.verification_status,verification_note=excluded.verification_note,
      link=excluded.link,last_seen_at=excluded.last_seen_at,raw=excluded.raw
    returning *
  ), history as (
    insert into public.offer_price_history(offer_id,price_pln)
    select s.id,s.price_pln from saved s
    where s.price_pln>0 and s.price_pln is distinct from (
      select h.price_pln from public.offer_price_history h where h.offer_id=s.id
      order by h.observed_at desc,h.id desc limit 1
    )
  )
  select * from saved;
end $$;
revoke all on function public.save_radar_fares(jsonb) from public,anon,authenticated;
grant execute on function public.save_radar_fares(jsonb) to service_role;

create table public.offer_mutes (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.profiles(id) on delete cascade,
  kind text not null check (kind in ('offer', 'airline', 'route')),
  value text not null,
  label text not null default '',
  created_at timestamptz not null default now(),
  unique (user_id, kind, value)
);

create table public.user_matches (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.profiles(id) on delete cascade,
  monitor_id uuid not null references public.monitors(id) on delete cascade,
  offer_id uuid not null references public.flight_offers(id) on delete cascade,
  stars integer not null default 1 check (stars between 1 and 5),
  visible boolean not null default true,
  telegram_eligible boolean not null default false,
  new_airline boolean not null default false,
  notified_at timestamptz,
  notified_generation bigint not null default 0,
  last_notified_price integer,
  min_price_for_user integer,
  feedback text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (user_id, monitor_id, offer_id)
);

create table public.telegram_connections (
  user_id uuid primary key references public.profiles(id) on delete cascade,
  chat_id text not null unique,
  username text,
  linked_at timestamptz not null default now(),
  last_update_id bigint not null default 0
);

-- Durable delivery queue.  A Google scan only creates a pending message;
-- Telegram delivery is retried independently and is acknowledged only after
-- Telegram returns ok=true.
create table public.telegram_outbox (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.profiles(id) on delete cascade,
  monitor_id uuid not null references public.monitors(id) on delete cascade,
  match_id uuid not null references public.user_matches(id) on delete cascade,
  chat_id text not null,
  dedupe_key text not null unique,
  price_pln integer not null check (price_pln > 0),
  generation bigint not null default 0,
  message_text text not null,
  reply_markup jsonb not null default '{}'::jsonb,
  status text not null default 'pending' check (status in ('pending', 'sending', 'retry', 'sent', 'dead')),
  attempts integer not null default 0 check (attempts >= 0),
  available_at timestamptz not null default now(),
  sent_at timestamptz,
  last_error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table public.telegram_state (
  id integer primary key default 1 check (id = 1),
  update_offset bigint not null default 0
);
insert into public.telegram_state(id, update_offset) values (1, 0) on conflict (id) do nothing;

create table public.telegram_auth_attempts (
  id bigint generated always as identity primary key,
  telegram_user_id text not null,
  attempted_at timestamptz not null default now()
);

create table public.scan_runs (
  id uuid primary key default gen_random_uuid(),
  started_at timestamptz not null default now(),
  finished_at timestamptz,
  query_count integer not null default 0,
  standard_limit integer,
  first_limit integer,
  blocked boolean not null default false,
  due_count integer not null default 0,
  due_item_count integer not null default 0,
  total_queue_count integer not null default 0,
  selected_count integer not null default 0,
  failed_count integer not null default 0,
  deferred_count integer not null default 0,
  coverage_percent numeric(5,2) not null default 0.00 check (coverage_percent >= 0 and coverage_percent <= 100),
  offer_count integer not null default 0,
  status text not null default 'running',
  error text
);

create table public.feedback (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.profiles(id) on delete cascade,
  match_id uuid not null references public.user_matches(id) on delete cascade,
  verdict text not null check (verdict in ('buy', 'expensive', 'skip', 'toolong', 'badairline')),
  created_at timestamptz not null default now(),
  unique (user_id, match_id)
);

create table public.user_preference_signals (
  user_id uuid not null references public.profiles(id) on delete cascade,
  dimension text not null check (dimension in ('airline', 'route', 'destination', 'duration', 'price')),
  value text not null,
  cabin text not null default '*',
  score integer not null default 0 check (score between -20 and 20),
  positive_count integer not null default 0 check (positive_count >= 0),
  negative_count integer not null default 0 check (negative_count >= 0),
  updated_at timestamptz not null default now(),
  primary key (user_id, dimension, value, cabin)
);

create index monitors_queue_idx on public.monitors(status, next_scan_at);
create index monitor_scan_queue_idx on public.monitor_scan_items(next_scan_at, last_scanned_at);
create index monitor_scan_monitor_idx on public.monitor_scan_items(monitor_id);
create unique index monitor_scan_items_one_way_key on public.monitor_scan_items(monitor_id, origin, destination, travel_date, cabin) where return_date is null and trip_type = 'one_way';
create unique index monitor_scan_items_round_trip_key on public.monitor_scan_items(monitor_id, origin, destination, travel_date, return_date, cabin) where return_date is not null and trip_type = 'round_trip';

create or replace function public.sync_monitor_scan_items(
  p_monitor_id uuid,
  p_items jsonb
)
returns jsonb language plpgsql security definer set search_path = public as $$
declare
  desired_count integer;
  queue_count integer;
  current_generation bigint;
begin
  if jsonb_typeof(coalesce(p_items, 'null'::jsonb)) <> 'array' then
    raise exception 'Pozycje kolejki muszą być tablicą JSON';
  end if;
  desired_count := jsonb_array_length(p_items);
  if desired_count > 200 then
    raise exception 'Kolejka monitora przekracza limit 200 kombinacji';
  end if;
  select queue_generation into current_generation
  from public.monitors
  where id = p_monitor_id;
  if not found then
    raise exception 'Monitor nie istnieje';
  end if;
  if exists (
    select 1
    from jsonb_to_recordset(p_items) as candidate(
      origin text, destination text, travel_date date, return_date date,
      trip_type text, cabin text
    )
    where candidate.origin is null or candidate.origin !~ '^[A-Za-z]{3}$'
      or candidate.destination is null or candidate.destination !~ '^[A-Za-z]{3}$'
      or candidate.travel_date is null
      or candidate.trip_type is null or candidate.trip_type not in ('one_way', 'round_trip')
      or candidate.cabin is null or lower(replace(candidate.cabin, '_', '-')) not in ('economy', 'premium-economy', 'business', 'first')
      or (candidate.trip_type = 'one_way' and candidate.return_date is not null)
      or (candidate.trip_type = 'round_trip' and (candidate.return_date is null or candidate.return_date <= candidate.travel_date))
  ) then
    raise exception 'Kolejka zawiera nieprawidłową kombinację lotu';
  end if;
  perform pg_advisory_xact_lock(47012, hashtext(p_monitor_id::text));
  delete from public.monitor_scan_items current_item
  where current_item.monitor_id = p_monitor_id
    and not exists (
      select 1 from jsonb_to_recordset(p_items) as desired(
        origin text, destination text, travel_date date, return_date date,
        trip_type text, cabin text
      )
      where upper(trim(desired.origin)) = current_item.origin
        and upper(trim(desired.destination)) = current_item.destination
        and desired.travel_date = current_item.travel_date
        and desired.return_date is not distinct from current_item.return_date
        and desired.trip_type = current_item.trip_type
        and lower(replace(desired.cabin, '_', '-')) = current_item.cabin
    );
  insert into public.monitor_scan_items(
    monitor_id, origin, destination, travel_date, return_date, trip_type, cabin,
    queue_generation, last_scanned_at, next_scan_at
  )
  select p_monitor_id, upper(trim(desired.origin)), upper(trim(desired.destination)),
    desired.travel_date, desired.return_date, desired.trip_type,
    lower(replace(desired.cabin, '_', '-')), current_generation, null, now()
  from jsonb_to_recordset(p_items) as desired(
    origin text, destination text, travel_date date, return_date date,
    trip_type text, cabin text
  )
  on conflict do nothing;
  update public.monitor_scan_items
  set queue_generation = current_generation,
      last_scanned_at = null,
      next_scan_at = now()
  where monitor_id = p_monitor_id
    and queue_generation is distinct from current_generation;
  select count(*) into queue_count from public.monitor_scan_items where monitor_id = p_monitor_id;
  if queue_count <> desired_count then
    raise exception 'Niepełna kolejka monitora: oczekiwano %, zapisano %', desired_count, queue_count;
  end if;
  return jsonb_build_object('desired_count', desired_count, 'queue_count', queue_count, 'queue_generation', current_generation);
end;
$$;

revoke all on function public.sync_monitor_scan_items(uuid, jsonb) from public, anon, authenticated;
grant execute on function public.sync_monitor_scan_items(uuid, jsonb) to service_role;

create or replace function public.refresh_monitor_scan_status(p_monitor_id uuid)
returns jsonb language plpgsql security definer set search_path = public as $$
declare
  total_count integer;
  due_count integer;
  latest_scan timestamptz;
  earliest_next timestamptz;
begin
  select count(*)::integer,
         count(*) filter (where next_scan_at <= now())::integer,
         max(last_scanned_at),
         min(next_scan_at)
    into total_count, due_count, latest_scan, earliest_next
  from public.monitor_scan_items
  where monitor_id = p_monitor_id;

  update public.monitors
  set last_scanned_at = latest_scan,
      next_scan_at = case when due_count > 0 then now() else earliest_next end
  where id = p_monitor_id;

  return jsonb_build_object('total_count', total_count, 'due_count', due_count, 'last_scanned_at', latest_scan, 'next_scan_at', case when due_count > 0 then now() else earliest_next end);
end;
$$;

revoke all on function public.refresh_monitor_scan_status(uuid) from public, anon, authenticated;
grant execute on function public.refresh_monitor_scan_status(uuid) to service_role;

create or replace function public.get_monitor_scan_progress(p_monitor_id uuid)
returns jsonb language plpgsql security definer set search_path = public as $$
begin
  if not exists (select 1 from public.monitors where id = p_monitor_id and user_id = auth.uid() and public.is_active_user(user_id)) then
    return null;
  end if;
  return (
    select jsonb_build_object(
      'total_count', count(*)::integer,
      'due_count', count(*) filter (where next_scan_at <= now())::integer,
      'scanned_count', count(*) filter (where last_scanned_at is not null)::integer
    )
    from public.monitor_scan_items
    where monitor_id = p_monitor_id
  );
end;
$$;

revoke all on function public.get_monitor_scan_progress(uuid) from public, anon;
grant execute on function public.get_monitor_scan_progress(uuid) to authenticated;

create or replace function public.scan_queue_summary()
returns jsonb
language sql stable security definer set search_path = public as $$
  select jsonb_build_object(
    'due_item_count', count(*) filter (where items.next_scan_at is null or items.next_scan_at <= now())::integer,
    'total_queue_count', count(*)::integer
  )
  from public.monitor_scan_items items
  join public.monitors monitors on monitors.id = items.monitor_id
  join public.profiles owner on owner.id = monitors.user_id
  where monitors.status = 'active' and owner.status = 'active'
    and (monitors.expires_at is null or monitors.expires_at >= current_date)
    and items.queue_generation = monitors.queue_generation;
$$;

revoke all on function public.scan_queue_summary() from public, anon, authenticated;
grant execute on function public.scan_queue_summary() to service_role;
create index offers_route_date_idx on public.flight_offers(origin, destination, travel_date, cabin);
create index offers_round_trip_date_idx on public.flight_offers(origin, destination, travel_date, return_date, cabin);
create index flight_offers_travel_date_idx on public.flight_offers(travel_date);
create index offer_price_history_offer_idx on public.offer_price_history(offer_id, observed_at desc);
create index offer_mutes_user_idx on public.offer_mutes(user_id, kind, value);
create index matches_user_idx on public.user_matches(user_id, updated_at desc);
create index scan_runs_started_idx on public.scan_runs(started_at desc);
create index telegram_auth_attempts_lookup_idx on public.telegram_auth_attempts(telegram_user_id, attempted_at desc);
create index user_preference_signals_user_idx on public.user_preference_signals(user_id, updated_at desc);
create index telegram_outbox_delivery_idx on public.telegram_outbox(status, available_at, created_at);
create index telegram_outbox_user_idx on public.telegram_outbox(user_id, created_at desc);

create or replace function public.is_admin()
returns boolean language sql stable security definer set search_path = public as $$
  select exists (
    select 1 from public.profiles
    where id = auth.uid() and role = 'admin' and status = 'active'
  );
$$;

create or replace function public.is_active_user(user_id uuid default auth.uid())
returns boolean language sql stable security definer set search_path = public as $$
  select exists (
    select 1 from public.profiles
    where id = user_id
      and status = 'active'
      and user_id = auth.uid()
  );
$$;

create or replace function public.match_within_monitor_budget(p_match_id uuid)
returns boolean language sql stable security definer set search_path = public as $$
  select exists (
    select 1
    from public.user_matches m
    join public.monitors monitor on monitor.id = m.monitor_id
    join public.flight_offers offer on offer.id = m.offer_id
    where m.id = p_match_id
      and m.visible
      and public.is_active_user(m.user_id)
      and m.user_id = auth.uid()
      and offer.price_pln is not null
      and offer.price_pln <= coalesce((monitor.filters ->> 'budget_pln')::numeric, 0)
  );
$$;

create or replace function public.offer_price_history_for_user(p_offer_ids uuid[])
returns table(offer_id uuid, price_pln integer, observed_at timestamptz)
language sql stable security definer set search_path = public as $$
  select ranked.offer_id, ranked.price_pln, ranked.observed_at
  from (
    select history.offer_id, history.price_pln, history.observed_at,
           row_number() over (
             partition by history.offer_id
             order by history.observed_at desc, history.id desc
           ) as row_number
    from public.offer_price_history history
    where history.offer_id = any(coalesce(p_offer_ids, '{}'::uuid[]))
      and exists (
        select 1 from public.user_matches match
        where match.offer_id = history.offer_id
          and match.user_id = auth.uid()
          and match.visible
          and public.is_active_user(match.user_id)
          and public.match_within_monitor_budget(match.id)
      )
  ) ranked
  where ranked.row_number <= 30
  order by ranked.observed_at desc;
$$;

create or replace function public.can_read_flight_offer(p_offer_id uuid)
returns boolean language sql stable security definer set search_path = public as $$
  select exists (
    select 1
    from public.user_matches m
    where m.offer_id = p_offer_id
      and m.visible
      and public.is_active_user(m.user_id)
      and m.user_id = auth.uid()
      and public.match_within_monitor_budget(m.id)
  );
$$;

create or replace function public.handle_new_user()
returns trigger language plpgsql security definer set search_path = public as $$
declare
  telegram_id text;
begin
  telegram_id := coalesce(new.raw_user_meta_data->>'id', new.raw_user_meta_data->>'sub');
  insert into public.profiles(id, email, display_name)
  values (new.id, coalesce(new.email, ''), coalesce(new.raw_user_meta_data->>'name', new.raw_user_meta_data->>'full_name', ''))
  on conflict (id) do nothing;
  update public.profiles
  set telegram_user_id = coalesce(telegram_user_id, telegram_id),
      display_name = case when display_name = '' then coalesce(new.raw_user_meta_data->>'name', new.raw_user_meta_data->>'full_name', '') else display_name end
  where id = new.id;
  return new;
end;
$$;

create or replace function public.prevent_self_privilege_change()
returns trigger language plpgsql security definer set search_path = public as $$
begin
  if old.id = auth.uid() and (
    new.role is distinct from old.role
    or new.status is distinct from old.status
    or (
      new.telegram_user_id is distinct from old.telegram_user_id
      and new.telegram_user_id is distinct from coalesce(auth.jwt() -> 'user_metadata' ->> 'id', auth.jwt() -> 'user_metadata' ->> 'sub')
    )
  ) then
    raise exception 'Nie można samodzielnie zmienić roli ani statusu konta';
  end if;
  return new;
end;
$$;

create or replace function public.enforce_monitor_limit()
returns trigger language plpgsql security definer set search_path = public as $$
declare
  monitor_count integer;
begin
  if new.status <> 'expired' then
    -- Blokada na poziomie użytkownika zapobiega przekroczeniu limitu przy
    -- dwóch równoczesnych żądaniach INSERT/UPDATE.
    perform pg_advisory_xact_lock(47011, hashtext(new.user_id::text));
    select count(*) into monitor_count
    from public.monitors
    where user_id = new.user_id
      and status <> 'expired'
      and id <> coalesce(new.id, '00000000-0000-0000-0000-000000000000'::uuid);
    if monitor_count >= 2 then
      raise exception 'Limit dwóch monitorów na użytkownika został osiągnięty';
    end if;
  end if;
  return new;
end;
$$;

create or replace function public.touch_updated_at()
returns trigger language plpgsql set search_path = public as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

create or replace function public.mark_monitor_filters_changed()
returns trigger language plpgsql set search_path = public as $$
begin
  if new.filters is distinct from old.filters then
    new.filters_changed_at = now();
    new.queue_generation = coalesce(old.queue_generation, 0) + 1;
  end if;
  return new;
end;
$$;

create or replace function public.offer_matches_monitor_filters(
  p_offer_id uuid,
  p_filters jsonb
)
returns boolean
language sql
stable
security definer
set search_path = public
as $$
  select exists (
    select 1
    from public.flight_offers offer
    cross join lateral (select coalesce(offer.raw ->> 'outbound_duration_h',
                                         case when offer.duration_minutes is not null
                                              then (offer.duration_minutes::numeric / 60)::text end) as outbound_duration,
                               coalesce(offer.raw ->> 'return_duration_h', '') as return_duration,
                               coalesce(offer.raw ->> 'outbound_stops', offer.stops::text) as outbound_stops,
                               coalesce(offer.raw ->> 'return_stops', '') as return_stops) legs
    where offer.id = p_offer_id
      and offer.origin in (
        select value from jsonb_array_elements_text(coalesce(p_filters -> 'origins', '[]'::jsonb)) as origins(value)
      )
      and offer.destination in (
        select value from jsonb_array_elements_text(coalesce(p_filters -> 'destinations', '[]'::jsonb)) as destinations(value)
      )
      and offer.travel_date >= nullif(p_filters ->> 'from', '')::date
      and offer.travel_date <= nullif(p_filters ->> 'to', '')::date
      and offer.trip_type = coalesce(nullif(p_filters ->> 'trip_type', ''), 'one_way')
      and (
        offer.trip_type = 'one_way'
        or (
          offer.return_date is not null
          and offer.return_date >= nullif(p_filters ->> 'return_from', '')::date
          and offer.return_date <= nullif(p_filters ->> 'return_to', '')::date
        )
      )
      and upper(offer.cabin) in (
        select upper(value)
        from jsonb_array_elements_text(
          case when jsonb_typeof(p_filters -> 'cabins') = 'array'
               then p_filters -> 'cabins'
               else jsonb_build_array(p_filters ->> 'cabin') end
        ) as cabins(value)
      )
      and offer.price_pln > 0
      and offer.price_pln <= coalesce((p_filters ->> 'budget_pln')::numeric, 0)
      and (nullif(trim(p_filters ->> 'max_duration_h'), '') is null
        or (legs.outbound_duration <> '' and legs.outbound_duration::numeric <= nullif(trim(p_filters ->> 'max_duration_h'), '')::numeric)
        and (offer.trip_type = 'one_way' or (legs.return_duration <> '' and legs.return_duration::numeric <= nullif(trim(p_filters ->> 'max_duration_h'), '')::numeric)))
      and (nullif(trim(p_filters ->> 'max_stops'), '') is null
        or (legs.outbound_stops <> '' and legs.outbound_stops::integer <= coalesce((p_filters ->> 'max_stops')::integer, 2))
        and (offer.trip_type = 'one_way' or (legs.return_stops <> '' and legs.return_stops::integer <= coalesce((p_filters ->> 'max_stops')::integer, 2))))
      and (coalesce((p_filters ->> 'direct_only')::boolean, false) is false
        or (legs.outbound_stops = '0' and (offer.trip_type = 'one_way' or legs.return_stops = '0')))
      and not exists (
        select 1
        from jsonb_array_elements_text(coalesce(p_filters -> 'excluded_airlines', '[]'::jsonb)) as excluded(value)
        where nullif(trim(excluded.value), '') is not null
          and (
            strpos(lower(coalesce(offer.airline_name, '')),lower(trim(excluded.value))) > 0
            or lower(coalesce(offer.airline, '')) = lower(trim(excluded.value))
            or exists (
              select from jsonb_array_elements_text(
                case when jsonb_typeof(offer.raw->'carrier_codes')='array'
                     then offer.raw->'carrier_codes' else '[]'::jsonb end
              ) as segment(code)
              where lower(trim(segment.code)) = lower(trim(excluded.value))
            )
          )
      )
  );
$$;

create or replace function public.hide_monitor_matches_on_filter_change()
returns trigger language plpgsql security definer set search_path = public as $$
begin
  if new.filters is distinct from old.filters then
    update public.user_matches matches
    set visible = decision.still_matches,
        telegram_eligible = case
          when decision.still_matches
            then matches.telegram_eligible
          else false
        end,
        updated_at = now()
    from (
      select existing.id,
             public.offer_matches_monitor_filters(existing.offer_id, new.filters) as still_matches
      from public.user_matches existing
      where existing.monitor_id = new.id
    ) decision
    where matches.id = decision.id
      and matches.visible is distinct from decision.still_matches;
  end if;
  return new;
end;
$$;

drop trigger if exists touch_monitors_updated_at on public.monitors;
create trigger touch_monitors_updated_at
  before update on public.monitors
  for each row execute procedure public.touch_updated_at();

drop trigger if exists mark_monitor_filters_changed on public.monitors;
create trigger mark_monitor_filters_changed
  before update of filters on public.monitors
  for each row execute procedure public.mark_monitor_filters_changed();

drop trigger if exists touch_matches_updated_at on public.user_matches;
create trigger touch_matches_updated_at
  before update on public.user_matches
  for each row execute procedure public.touch_updated_at();

drop trigger if exists hide_monitor_matches_on_filter_change on public.monitors;
create trigger hide_monitor_matches_on_filter_change
  after update of filters on public.monitors
  for each row execute procedure public.hide_monitor_matches_on_filter_change();

create or replace function public.valid_round_trip_pair_count(
  p_from date,
  p_to date,
  p_return_from date,
  p_return_to date
)
returns bigint
language plpgsql
immutable
set search_path = public
as $$
declare
  departure date;
  first_valid_return date;
  pair_count bigint := 0;
begin
  if p_from is null or p_to is null or p_return_from is null or p_return_to is null
     or p_to < p_from or p_return_to < p_return_from then
    return 0;
  end if;
  departure := p_from;
  while departure <= p_to loop
    first_valid_return := greatest(p_return_from, departure + 1);
    if first_valid_return <= p_return_to then
      pair_count := pair_count + (p_return_to - first_valid_return + 1);
    end if;
    departure := departure + 1;
  end loop;
  return pair_count;
end;
$$;

create or replace function public.validate_monitor_filters()
returns trigger language plpgsql set search_path = public as $$
declare
  from_date date;
  to_date date;
  return_from_date date;
  return_to_date date;
  trip text;
  origin_count integer;
  destination_count integer;
  budget numeric;
  duration numeric;
  duration_raw text;
  stops integer;
  min_stars integer;
  drop_percent numeric;
  cabin_count integer;
  combination_count bigint;
begin
  if length(trim(coalesce(new.name, ''))) < 1 or length(new.name) > 120 then
    raise exception 'Nazwa monitora musi mieć od 1 do 120 znaków';
  end if;
  if jsonb_typeof(coalesce(new.filters -> 'origins', 'null'::jsonb)) <> 'array'
     or jsonb_typeof(coalesce(new.filters -> 'destinations', 'null'::jsonb)) <> 'array' then
    raise exception 'Lotniska muszą być zapisane jako listy';
  end if;
  from_date := nullif(new.filters ->> 'from', '')::date;
  to_date := (new.filters ->> 'to')::date;
  return_from_date := nullif(new.filters ->> 'return_from', '')::date;
  return_to_date := nullif(new.filters ->> 'return_to', '')::date;
  trip := coalesce(nullif(new.filters ->> 'trip_type', ''), 'one_way');
  origin_count := jsonb_array_length(coalesce(new.filters -> 'origins', '[]'::jsonb));
  destination_count := jsonb_array_length(coalesce(new.filters -> 'destinations', '[]'::jsonb));
  budget := coalesce((new.filters ->> 'budget_pln')::numeric, 0);
  duration_raw := nullif(trim(new.filters ->> 'max_duration_h'), '');
  duration := case when duration_raw is null then null else duration_raw::numeric end;
  stops := coalesce((new.filters ->> 'max_stops')::integer, 2);
  if origin_count < 1 or origin_count > 5 or destination_count < 1 or destination_count > 5 then
    raise exception 'Monitor może zawierać maksymalnie 5 lotnisk wylotu i 5 celów';
  end if;
  if exists (
    select 1 from jsonb_array_elements_text(new.filters -> 'origins') as x(value)
    where x.value !~ '^[A-Z]{3}$'
  ) or exists (
    select 1 from jsonb_array_elements_text(new.filters -> 'destinations') as x(value)
    where x.value !~ '^[A-Z]{3}$'
  ) then
    raise exception 'Kod lotniska musi mieć dokładnie trzy wielkie litery';
  end if;
  if from_date is null or to_date is null or to_date < from_date or to_date - from_date > 31 then
    raise exception 'Zakres dat monitora może mieć maksymalnie 32 dni';
  end if;
  if trip not in ('one_way', 'round_trip') then
    raise exception 'Nieprawidłowy typ podróży';
  end if;
  if trip = 'round_trip' and (return_from_date is null or return_to_date is null or return_to_date < return_from_date or return_to_date - return_from_date > 31) then
    raise exception 'Zakres dat powrotu może mieć maksymalnie 32 dni';
  end if;
  if trip = 'round_trip' and return_to_date <= from_date then
    raise exception 'Zakres dat powrotu nie tworzy żadnej prawidłowej pary z wylotem';
  end if;
  cabin_count := case when new.filters ? 'cabins' then jsonb_array_length(new.filters -> 'cabins') else 1 end;
  combination_count := origin_count * destination_count * (to_date - from_date + 1) * cabin_count;
  if trip = 'round_trip' then
    combination_count := origin_count * destination_count * cabin_count
      * public.valid_round_trip_pair_count(from_date, to_date, return_from_date, return_to_date);
  end if;
  if combination_count > 200 then
    raise exception 'Monitor ma % kombinacji (maksymalnie 200). Zawęź daty, lotniska lub klasy.', combination_count;
  end if;
  if budget <= 0 or budget > 1000000 or (duration is not null and duration <= 0) or stops < 0 or stops > 9 then
    raise exception 'Nieprawidłowy limit czasu lub przesiadek';
  end if;
  if new.filters ? 'cabins' then
    if jsonb_typeof(new.filters -> 'cabins') <> 'array'
       or jsonb_array_length(new.filters -> 'cabins') < 1
       or jsonb_array_length(new.filters -> 'cabins') > 4
       or exists (
         select 1 from jsonb_array_elements_text(new.filters -> 'cabins') as x(value)
         where x.value not in ('BUSINESS', 'FIRST', 'PREMIUM_ECONOMY', 'ECONOMY')
       ) then
      raise exception 'Monitor musi mieć od 1 do 4 prawidłowych klas lotu';
    end if;
  elsif coalesce(new.filters ->> 'cabin', '') not in ('BUSINESS', 'FIRST', 'PREMIUM_ECONOMY', 'ECONOMY') then
    raise exception 'Nieprawidłowa klasa lotu';
  end if;
  min_stars := coalesce((new.telegram_rules ->> 'min_stars')::integer, 4);
  drop_percent := coalesce((new.telegram_rules ->> 'drop_percent')::numeric, 10);
  if min_stars < 3 or min_stars > 5 or drop_percent < 1 or drop_percent > 50 then
    raise exception 'Nieprawidłowe zasady alertów Telegram';
  end if;
  return new;
end;
$$;

-- Use the database clock. A later error, skipped job or manual retry must
-- neither hide a block nor extend it. Invoker RLS limits visibility to admins.
create or replace function public.google_scan_pause_until()
returns timestamptz language sql stable security invoker set search_path = public as $$
  select max(finished_at) + interval '6 hours'
  from public.scan_runs
  where (status = 'blocked' or blocked)
    and finished_at > now() - interval '6 hours'
$$;
revoke all on function public.google_scan_pause_until() from public, anon;
grant execute on function public.google_scan_pause_until() to authenticated, service_role;

create or replace function public.reserve_scan_slot()
returns uuid language plpgsql security definer set search_path = public as $$
declare
  reserved_id uuid;
begin
  perform pg_advisory_xact_lock(47011);
  if public.google_scan_pause_until() is not null then
    return null;
  end if;
  if exists (
    select 1
    from public.scan_runs
    where status in ('queued', 'running')
      and started_at >= now() - interval '30 minutes'
  ) then
    return null;
  end if;
  if exists (select 1 from public.scan_runs where started_at >= now() - interval '10 minutes') then
    return null;
  end if;
  insert into public.scan_runs(status, blocked, query_count)
  values ('queued', false, 0)
  returning id into reserved_id;
  return reserved_id;
end;
$$;
revoke all on function public.reserve_scan_slot() from public, anon, authenticated;
grant execute on function public.reserve_scan_slot() to service_role;

create or replace function public.force_reserve_scan_slot()
returns uuid
language plpgsql
security definer
set search_path = public
as $$
declare
  reserved_id uuid;
begin
  perform pg_advisory_xact_lock(47011);
  if public.google_scan_pause_until() is not null then
    return null;
  end if;

  update public.scan_runs
  set status = 'error',
      finished_at = now(),
      error = coalesce(error, 'Slot odzyskany po anulowanym skanie administratora')
  where status in ('queued', 'running')
    and started_at < now() - interval '10 minutes';

  insert into public.scan_runs(status, blocked, query_count)
  values ('queued', false, 0)
  returning id into reserved_id;
  return reserved_id;
end;
$$;

revoke all on function public.force_reserve_scan_slot() from public, anon, authenticated;
grant execute on function public.force_reserve_scan_slot() to service_role;
notify pgrst, 'reload schema';

create or replace function public.claim_telegram_outbox(p_limit integer default 50)
returns setof public.telegram_outbox
language plpgsql security definer set search_path = public as $$
begin
  return query
  with candidates as (
    select id
    from public.telegram_outbox
    where (
        status in ('pending', 'retry') and available_at <= now()
      ) or (
        status = 'sending' and updated_at <= now() - interval '15 minutes'
      )
    order by available_at asc, created_at asc, id asc
    limit greatest(1, least(coalesce(p_limit, 50), 200))
    for update skip locked
  )
  update public.telegram_outbox outbox
  set status = 'sending',
      attempts = outbox.attempts + 1,
      updated_at = now()
  from candidates
  where outbox.id = candidates.id
  returning outbox.*;
end;
$$;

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

create or replace function public.cleanup_retention()
returns jsonb language plpgsql security definer set search_path = public as $$
declare
  history_deleted bigint := 0;
  matches_deleted bigint := 0;
  monitors_deleted bigint := 0;
  offers_deleted bigint := 0;
  runs_deleted bigint := 0;
  auth_attempts_deleted bigint := 0;
  invites_deleted bigint := 0;
begin
  delete from public.offer_price_history
  where id in (
    select id from (
      select id, observed_at,
             row_number() over (partition by offer_id order by observed_at desc, id desc) as row_number
      from public.offer_price_history
    ) ranked
    where row_number > 30 or observed_at < now() - interval '30 days'
  );
  get diagnostics history_deleted = row_count;
  delete from public.user_matches match
  using public.flight_offers offer
  where match.offer_id = offer.id
    and offer.travel_date < current_date - 7;
  get diagnostics matches_deleted = row_count;
  delete from public.monitors where status = 'expired' and updated_at < now() - interval '30 days';
  get diagnostics monitors_deleted = row_count;
  delete from public.flight_offers offer
  where (offer.last_seen_at < now() - interval '45 days'
         or offer.travel_date < current_date - 7)
    and not exists (select 1 from public.user_matches match where match.offer_id = offer.id);
  get diagnostics offers_deleted = row_count;
  delete from public.scan_runs where started_at < now() - interval '30 days';
  get diagnostics runs_deleted = row_count;
  delete from public.telegram_auth_attempts where attempted_at < now() - interval '2 days';
  get diagnostics auth_attempts_deleted = row_count;
  delete from public.invites where expires_at < now() - interval '30 days';
  get diagnostics invites_deleted = row_count;
  return jsonb_build_object(
    'history_deleted', history_deleted,
    'matches_deleted', matches_deleted,
    'monitors_deleted', monitors_deleted,
    'offers_deleted', offers_deleted,
    'runs_deleted', runs_deleted,
    'auth_attempts_deleted', auth_attempts_deleted,
    'invites_deleted', invites_deleted
  );
end;
$$;

create or replace function public.preference_verdict_delta(verdict_value text, dimension_value text)
returns integer language sql immutable parallel safe as $$
  select case
    when verdict_value = 'buy' then 1
    when verdict_value = 'badairline' and dimension_value = 'airline' then -3
    when verdict_value = 'toolong' and dimension_value = 'duration' then -3
    when verdict_value = 'expensive' and dimension_value = 'price' then -3
    when verdict_value = 'skip' and dimension_value in ('route', 'destination') then -2
    else 0
  end;
$$;

create or replace function public.preference_signal_score(
  dimension_value text, positive_value integer, negative_value integer
)
returns integer language sql immutable parallel safe as $$
  select greatest(-20, least(20,
    greatest(0, coalesce(positive_value, 0)) -
    greatest(0, coalesce(negative_value, 0)) *
      case when dimension_value in ('airline', 'duration', 'price') then 3 else 2 end
  ))::integer;
$$;

create or replace function public.capture_feedback_preference()
returns trigger language plpgsql security definer set search_path = public as $$
declare
  context_row record;
  signal_row record;
  old_delta integer;
  new_delta integer;
  score_delta integer;
  positive_delta integer;
  negative_delta integer;
begin
  select match.user_id,
         offer.route,
         upper(offer.destination) as destination,
         upper(replace(offer.cabin, '-', '_')) as cabin,
         case
           when nullif(trim(offer.airline), '') is not null then upper(trim(offer.airline))
           else lower(regexp_replace(trim(offer.airline_name), '\s+', ' ', 'g'))
         end as airline,
         case when greatest(
                    coalesce(offer.duration_minutes, 0),
                    coalesce((offer.raw ->> 'return_duration_h')::numeric * 60, 0)
                  ) > 0
              then (ceil(greatest(
                     coalesce(offer.duration_minutes, 0),
                     coalesce((offer.raw ->> 'return_duration_h')::numeric * 60, 0)
                   ) / 120) * 2)::integer end as duration_bucket,
         case when offer.price_pln > 0 and nullif((monitor.filters ->> 'budget_pln')::numeric, 0) is not null
              then greatest(10, least(200,
                   (ceil((offer.price_pln::numeric / (monitor.filters ->> 'budget_pln')::numeric) * 10) * 10)::integer))
              end as price_bucket
  into context_row
  from public.user_matches match
  join public.flight_offers offer on offer.id = match.offer_id
  join public.monitors monitor on monitor.id = match.monitor_id
  where match.id = new.match_id;

  if context_row.user_id is null or context_row.user_id <> new.user_id then
    raise exception 'Feedback does not belong to this user';
  end if;

  for signal_row in
    select dimension, value
    from (values
      ('airline'::text, context_row.airline::text),
      ('route'::text, context_row.route::text),
      ('destination'::text, context_row.destination::text),
      ('duration'::text, context_row.duration_bucket::text),
      ('price'::text, context_row.price_bucket::text)
    ) as signals(dimension, value)
    where nullif(value, '') is not null
  loop
    new_delta := public.preference_verdict_delta(new.verdict, signal_row.dimension);
    old_delta := case when tg_op = 'UPDATE'
                      then public.preference_verdict_delta(old.verdict, signal_row.dimension)
                      else 0 end;
    score_delta := new_delta - old_delta;
    positive_delta := (case when new_delta > 0 then 1 else 0 end)
                    - (case when old_delta > 0 then 1 else 0 end);
    negative_delta := (case when new_delta < 0 then 1 else 0 end)
                    - (case when old_delta < 0 then 1 else 0 end);

    if score_delta <> 0 or positive_delta <> 0 or negative_delta <> 0 then
      insert into public.user_preference_signals(
        user_id, dimension, value, cabin, score, positive_count, negative_count, updated_at
      ) values (
        new.user_id, signal_row.dimension, signal_row.value, context_row.cabin,
        public.preference_signal_score(
          signal_row.dimension, greatest(0, positive_delta), greatest(0, negative_delta)
        ),
        greatest(0, positive_delta), greatest(0, negative_delta), now()
      )
      on conflict (user_id, dimension, value, cabin) do update set
        score = public.preference_signal_score(
          signal_row.dimension,
          greatest(0, public.user_preference_signals.positive_count + positive_delta),
          greatest(0, public.user_preference_signals.negative_count + negative_delta)
        ),
        positive_count = greatest(0, public.user_preference_signals.positive_count + positive_delta),
        negative_count = greatest(0, public.user_preference_signals.negative_count + negative_delta),
        updated_at = now();
    end if;
  end loop;
  return new;
end;
$$;

revoke all on function public.reserve_scan_slot() from public, anon, authenticated;
grant execute on function public.reserve_scan_slot() to service_role;
revoke all on function public.cleanup_retention() from public, anon, authenticated;
grant execute on function public.cleanup_retention() to service_role;
revoke all on function public.claim_telegram_outbox(integer) from public, anon, authenticated;
grant execute on function public.claim_telegram_outbox(integer) to service_role;
revoke all on function public.admin_delivery_summary() from public, anon;
grant execute on function public.admin_delivery_summary() to authenticated;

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
revoke all on function public.preference_verdict_delta(text, text) from public, anon, authenticated;
revoke all on function public.preference_signal_score(text, integer, integer) from public, anon, authenticated;
revoke all on function public.capture_feedback_preference() from public, anon, authenticated;
revoke all on function public.hide_monitor_matches_on_filter_change() from public, anon, authenticated;
revoke all on function public.offer_matches_monitor_filters(uuid, jsonb) from public, anon, authenticated;

-- Telegram alert level is kept only for backwards compatibility with old rows.
-- Every offer that passes the monitor filters is eligible for Telegram.
create or replace function public.normalize_telegram_rules()
returns trigger language plpgsql set search_path = public as $$
begin
  new.telegram_rules := jsonb_set(
    coalesce(new.telegram_rules, '{}'::jsonb),
    '{min_stars}',
    '3'::jsonb,
    true
  );
  new.telegram_rules := jsonb_set(
    new.telegram_rules,
    '{immediate_new_low}',
    'true'::jsonb,
    true
  );
  return new;
end;
$$;

revoke all on function public.normalize_telegram_rules() from public, anon, authenticated;

drop trigger if exists normalize_telegram_rules on public.monitors;
create trigger normalize_telegram_rules
  before insert or update of telegram_rules on public.monitors
  for each row execute procedure public.normalize_telegram_rules();

drop trigger if exists validate_monitor_filters on public.monitors;
create trigger validate_monitor_filters
  before insert or update of name, filters, telegram_rules on public.monitors
  for each row execute procedure public.validate_monitor_filters();

drop trigger if exists validate_monitor_resume on public.monitors;
create trigger validate_monitor_resume
  before update of status on public.monitors
  for each row when (new.status = 'active' and old.status is distinct from new.status)
  execute procedure public.validate_monitor_filters();

create or replace function public.validate_monitor_date_windows()
returns trigger language plpgsql set search_path = public as $$
declare
  from_date date;
  to_date date;
  return_from_date date;
  return_to_date date;
  trip text;
begin
  from_date := nullif(new.filters ->> 'from', '')::date;
  to_date := nullif(new.filters ->> 'to', '')::date;
  return_from_date := nullif(new.filters ->> 'return_from', '')::date;
  return_to_date := nullif(new.filters ->> 'return_to', '')::date;
  trip := coalesce(nullif(new.filters ->> 'trip_type', ''), 'one_way');
  if from_date is null or to_date is null or to_date < from_date or to_date - from_date > 13 then
    raise exception 'Zakres dat wylotu może mieć maksymalnie 14 dni';
  end if;
  if trip = 'round_trip' and (return_from_date is null or return_to_date is null or return_to_date < return_from_date or return_to_date - return_from_date > 13) then
    raise exception 'Zakres dat powrotu może mieć maksymalnie 14 dni';
  end if;
  return new;
end;
$$;

revoke execute on function public.validate_monitor_date_windows() from public, anon, authenticated;
drop trigger if exists validate_monitor_date_windows on public.monitors;
create trigger validate_monitor_date_windows
  before insert or update of filters on public.monitors
  for each row execute procedure public.validate_monitor_date_windows();

drop trigger if exists capture_feedback_preference on public.feedback;
create trigger capture_feedback_preference
  after insert or update of verdict on public.feedback
  for each row execute procedure public.capture_feedback_preference();

drop trigger if exists enforce_monitor_limit on public.monitors;
create trigger enforce_monitor_limit
  before insert or update of user_id, status on public.monitors
  for each row execute procedure public.enforce_monitor_limit();

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
  after insert on auth.users
  for each row execute procedure public.handle_new_user();

drop trigger if exists protect_profile_privileges on public.profiles;
create trigger protect_profile_privileges
  before update on public.profiles
  for each row execute procedure public.prevent_self_privilege_change();

create or replace function public.claim_invite(invite_token text)
returns boolean language plpgsql security definer set search_path = public as $$
declare
  invite_row public.invites;
  active_count integer;
begin
  if auth.uid() is null then return false; end if;
  -- Jednoznaczny limit dziesięciu aktywnych miejsc także przy dwóch
  -- jednoczesnych kliknięciach w linki zaproszeń.
  perform pg_advisory_xact_lock(47010);
  select * into invite_row from public.invites
  where token_hash = encode(digest(invite_token, 'sha256'), 'hex')
    and claimed_at is null and revoked_at is null and expires_at > now()
    and (email is null or lower(email) = lower((select email from auth.users where id = auth.uid())))
  for update;
  if not found then return false; end if;
  if not exists (select 1 from public.profiles where id = auth.uid() and status = 'pending') then return false; end if;
  select count(*) into active_count from public.profiles where status = 'active';
  if active_count >= 10 then return false; end if;
  update public.profiles set status = 'active' where id = auth.uid();
  update public.invites set claimed_at = now() where id = invite_row.id;
  return true;
end;
$$;

create or replace function public.create_invite(p_token_hash text, p_email text default null)
returns boolean language plpgsql security definer set search_path = public as $$
declare
  active_count integer;
begin
  if not public.is_admin() then raise exception 'Brak uprawnień administratora'; end if;
  perform pg_advisory_xact_lock(47010);
  select count(*) into active_count from public.profiles where status = 'active';
  if active_count >= 10 then raise exception 'Limit dziesięciu aktywnych miejsc został osiągnięty'; end if;
  insert into public.invites(token_hash, email, created_by)
  values (p_token_hash, nullif(p_email, ''), auth.uid());
  return true;
end;
$$;
grant execute on function public.create_invite(text, text) to authenticated;

create or replace function public.set_profile_status(target_id uuid, next_status public.profile_status)
returns boolean language plpgsql security definer set search_path = public as $$
declare
  active_count integer;
begin
  if not public.is_admin() or target_id = auth.uid() then return false; end if;
  if next_status = 'active' then
    perform pg_advisory_xact_lock(47010);
    select count(*) into active_count from public.profiles where status = 'active';
    if active_count >= 10 then raise exception 'Limit dziesięciu aktywnych miejsc został osiągnięty'; end if;
  end if;
  update public.profiles set status = next_status where id = target_id;
  return found;
end;
$$;
grant execute on function public.set_profile_status(uuid, public.profile_status) to authenticated;

create or replace function public.admin_delete_profile(target_id uuid)
returns boolean language plpgsql security definer set search_path = public, auth as $$
begin
  if not public.is_admin() or target_id = auth.uid() then return false; end if;
  delete from auth.users where id = target_id;
  return found;
end;
$$;
grant execute on function public.admin_delete_profile(uuid) to authenticated;

create or replace function public.sync_telegram_connection(telegram_chat_id text, telegram_username text default '')
returns boolean language plpgsql security definer set search_path = public as $$
declare
  expected_id text;
begin
  if auth.uid() is null or not public.is_active_user() then return false; end if;
  select telegram_user_id into expected_id from public.profiles where id = auth.uid();
  expected_id := coalesce(expected_id, auth.jwt() -> 'user_metadata' ->> 'id', auth.jwt() -> 'user_metadata' ->> 'sub');
  if expected_id is null or expected_id <> telegram_chat_id then return false; end if;
  insert into public.telegram_connections(user_id, chat_id, username)
  values (auth.uid(), telegram_chat_id, nullif(telegram_username, ''))
  on conflict (user_id) do update set chat_id = excluded.chat_id, username = excluded.username;
  update public.profiles set telegram_user_id = telegram_chat_id where id = auth.uid();
  return true;
exception when unique_violation then
  return false;
end;
$$;
grant execute on function public.sync_telegram_connection(text, text) to authenticated;

revoke execute on function public.handle_new_user() from public, anon, authenticated;
revoke execute on function public.prevent_self_privilege_change() from public, anon, authenticated;
revoke execute on function public.enforce_monitor_limit() from public, anon, authenticated;
revoke execute on function public.touch_updated_at() from public, anon, authenticated;
revoke execute on function public.validate_monitor_filters() from public, anon, authenticated;
revoke execute on function public.valid_round_trip_pair_count(date, date, date, date) from public, anon;
grant execute on function public.valid_round_trip_pair_count(date, date, date, date) to authenticated;

revoke execute on function public.is_admin() from public;
revoke execute on function public.is_active_user(uuid) from public;
revoke execute on function public.match_within_monitor_budget(uuid) from public;
revoke execute on function public.can_read_flight_offer(uuid) from public;
revoke execute on function public.claim_invite(text) from public;
revoke execute on function public.create_invite(text, text) from public;
revoke execute on function public.set_profile_status(uuid, public.profile_status) from public;
revoke execute on function public.admin_delete_profile(uuid) from public;
revoke execute on function public.sync_telegram_connection(text, text) from public;
revoke execute on function public.is_admin() from anon;
revoke execute on function public.is_active_user(uuid) from anon;
revoke execute on function public.match_within_monitor_budget(uuid) from anon;
revoke execute on function public.can_read_flight_offer(uuid) from anon;
revoke execute on function public.claim_invite(text) from anon;
revoke execute on function public.create_invite(text, text) from anon;
revoke execute on function public.set_profile_status(uuid, public.profile_status) from anon;
revoke execute on function public.admin_delete_profile(uuid) from anon;
revoke execute on function public.sync_telegram_connection(text, text) from anon;
grant execute on function public.is_admin() to authenticated;
grant execute on function public.is_active_user(uuid) to authenticated;
grant execute on function public.match_within_monitor_budget(uuid) to authenticated;
grant execute on function public.offer_price_history_for_user(uuid[]) to authenticated;
grant execute on function public.can_read_flight_offer(uuid) to authenticated;
grant execute on function public.claim_invite(text) to authenticated;
grant execute on function public.create_invite(text, text) to authenticated;
grant execute on function public.set_profile_status(uuid, public.profile_status) to authenticated;
grant execute on function public.admin_delete_profile(uuid) to authenticated;
grant execute on function public.sync_telegram_connection(text, text) to authenticated;

alter table public.profiles enable row level security;
alter table public.invites enable row level security;
alter table public.monitors enable row level security;
alter table public.monitor_scan_items enable row level security;
alter table public.flight_offers enable row level security;
alter table public.offer_price_history enable row level security;
alter table public.offer_mutes enable row level security;
alter table public.user_matches enable row level security;
alter table public.telegram_connections enable row level security;
alter table public.telegram_outbox enable row level security;
alter table public.telegram_state enable row level security;
alter table public.telegram_auth_attempts enable row level security;
revoke all on table public.telegram_auth_attempts from public, anon, authenticated;
alter table public.scan_runs enable row level security;
alter table public.feedback enable row level security;
alter table public.user_preference_signals enable row level security;

create policy profiles_self_or_admin on public.profiles for select to authenticated using (id = auth.uid() or public.is_admin());
create policy profiles_self_update on public.profiles for update to authenticated using (id = auth.uid()) with check (id = auth.uid());
create policy profiles_admin_delete on public.profiles for delete to authenticated using (public.is_admin() and id <> auth.uid());

create policy invites_admin_all on public.invites for all to authenticated using (public.is_admin()) with check (public.is_admin());
create policy monitors_owner_all on public.monitors for all to authenticated using (public.is_active_user(user_id) and user_id = auth.uid()) with check (public.is_active_user(user_id) and user_id = auth.uid());
create policy offers_matched_owner_read on public.flight_offers for select to authenticated using (public.can_read_flight_offer(id));
create policy offer_price_history_owner_read on public.offer_price_history for select to authenticated using (public.can_read_flight_offer(offer_id));
create policy offer_mutes_owner_all on public.offer_mutes for all to authenticated using (public.is_active_user(user_id) and user_id = auth.uid()) with check (public.is_active_user(user_id) and user_id = auth.uid());
create policy matches_owner_read on public.user_matches for select to authenticated using (public.is_active_user(user_id) and user_id = auth.uid() and public.match_within_monitor_budget(id));
create policy matches_owner_update on public.user_matches for update to authenticated using (public.is_active_user(user_id) and user_id = auth.uid() and public.match_within_monitor_budget(id)) with check (public.is_active_user(user_id) and user_id = auth.uid() and public.match_within_monitor_budget(id));
create policy connections_self_read on public.telegram_connections for select to authenticated using (public.is_active_user(user_id) and user_id = auth.uid());
create policy connections_self_delete on public.telegram_connections for delete to authenticated using (public.is_active_user(user_id) and user_id = auth.uid());
create policy telegram_outbox_admin_read on public.telegram_outbox for select to authenticated using (public.is_admin());
create policy telegram_state_admin_read on public.telegram_state for select to authenticated using (public.is_admin());
create policy scan_runs_admin_read on public.scan_runs for select to authenticated using (public.is_admin());
create policy feedback_owner_all on public.feedback for all to authenticated using (public.is_active_user(user_id) and user_id = auth.uid()) with check (
  public.is_active_user(user_id) and user_id = auth.uid()
  and exists (select 1 from public.user_matches m where m.id = match_id and m.user_id = auth.uid())
);
create policy preference_signals_owner_read on public.user_preference_signals for select to authenticated using (
  public.is_active_user(user_id) and user_id = auth.uid()
);

-- Keep only the latest public board and one private batch per monitor.
create table if not exists public.charter_catalog (
  id smallint primary key check (id = 1),
  checked_at timestamptz not null,
  destinations jsonb not null check (jsonb_typeof(destinations) = 'array')
);
alter table public.charter_catalog add column if not exists arrivals jsonb
  not null default '[]'::jsonb check (jsonb_typeof(arrivals) = 'array');
create table if not exists public.monitor_charters (
  monitor_id uuid primary key references public.monitors(id) on delete cascade,
  generation bigint not null,
  checked_at timestamptz not null,
  partial boolean not null,
  items jsonb not null check (jsonb_typeof(items) = 'array')
);
alter table public.charter_catalog enable row level security;
alter table public.monitor_charters enable row level security;
revoke all on public.charter_catalog, public.monitor_charters from public, anon, authenticated;
grant select on public.charter_catalog, public.monitor_charters to authenticated;
grant select, insert, update on public.charter_catalog, public.monitor_charters to service_role;
drop policy if exists charter_catalog_active_read on public.charter_catalog;
create policy charter_catalog_active_read on public.charter_catalog for select to authenticated using (
  public.is_active_user((select auth.uid())) and checked_at > now() - interval '12 hours');
drop policy if exists monitor_charters_owner_read on public.monitor_charters;
create policy monitor_charters_owner_read on public.monitor_charters for select to authenticated using (
       checked_at > now() - interval '12 hours' and public.is_active_user((select auth.uid()))
       and exists (select 1 from public.monitors m where m.id = monitor_id
                   and m.user_id = (select auth.uid()) and m.status = 'active'
                   and m.queue_generation = generation));

-- Task outcomes are overwritten in place. No per-scan history of rejected fares.
alter table public.monitor_scan_items add column if not exists last_report jsonb;
-- Owner-scoped queue inspection and single-combination priority requests.
alter table public.monitor_scan_items add column if not exists recheck_at timestamptz;
alter table public.monitor_scan_items add column if not exists requested_at timestamptz;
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
  set last_report = case when p_failed then jsonb_build_object(
        'failed',1,'streak',least(coalesce((q.last_report->>'streak')::int,0)+1,4))
      else t.report end,
      last_scanned_at = case when p_failed then q.last_scanned_at else p_at end,
      next_scan_at = p_at + case
        when p_failed then case coalesce((q.last_report->>'streak')::int,0)
          when 0 then interval '1 hour' when 1 then interval '3 hours'
          when 2 then interval '6 hours' else interval '12 hours' end
        when t.report->>'deal'='1' and t.report ? 'matched' then interval '3 hours'
        when not (t.report ? 'matched')
          and q.travel_date > (p_at at time zone 'Europe/Warsaw')::date + 60 then interval '24 hours'
        when not (t.report ? 'matched')
          and q.travel_date > (p_at at time zone 'Europe/Warsaw')::date + 30 then interval '12 hours'
        else interval '6 hours' end
  from jsonb_to_recordset(p_items) as t(id uuid, generation bigint, report jsonb), public.monitors m
  where q.id=t.id and m.id=q.monitor_id and m.status='active'
    and q.queue_generation=t.generation and m.queue_generation=t.generation;
  get diagnostics n = row_count;
  return n;
end $$;
revoke all on function public.finish_radar_task(jsonb,boolean,timestamptz) from public, anon, authenticated;
grant execute on function public.finish_radar_task(jsonb,boolean,timestamptz) to service_role;

-- Check for a concurrent block while saving progress, without another HTTP call.
create or replace function public.finish_radar_task_and_check_pause(p_items jsonb, p_failed boolean, p_at timestamptz)
returns timestamptz language plpgsql security invoker set search_path = public as $$
begin
  perform public.finish_radar_task(p_items,p_failed,p_at);
  return public.google_scan_pause_until();
end $$;
revoke all on function public.finish_radar_task_and_check_pause(jsonb,boolean,timestamptz) from public,anon,authenticated;
grant execute on function public.finish_radar_task_and_check_pause(jsonb,boolean,timestamptz) to service_role;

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

-- Validate the recipient, current filter generation and current price again at delivery.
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

alter table public.scan_runs add column if not exists sources jsonb;
create schema if not exists radar_private;
revoke all on schema radar_private from public,anon,authenticated;
create table if not exists radar_private.timer (
  singleton boolean primary key default true check(singleton),
  ticket uuid, tick timestamptz, dispatched timestamptz, delivery timestamptz, outcome text
);
insert into radar_private.timer(singleton) values(true) on conflict do nothing;
alter table radar_private.timer add column if not exists request_id bigint;
alter table radar_private.timer add column if not exists last_http int;
alter table radar_private.timer add column if not exists last_attempt timestamptz;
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
    -- Count unique requests, not monitor owners or UI rows.
    'due_unique',(select count(*) from (
        select distinct q.origin,q.destination,q.travel_date,q.return_date,q.cabin,q.trip_type
        from public.monitor_scan_items q join public.monitors m on m.id=q.monitor_id
        join public.profiles p on p.id=m.user_id
        where m.status='active' and p.status='active' and q.queue_generation=m.queue_generation
          and (q.next_scan_at is null or q.next_scan_at<=now()) and (m.expires_at is null or m.expires_at>=current_date)
    ) due_keys),
    'completed_24h',(select coalesce(sum(greatest(0,due_count-deferred_count)),0)
        from public.scan_runs where finished_at>now()-interval '24 hours'
        and status in ('ok','partial','blocked') and query_count>0),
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
          and q.queue_generation=m.queue_generation and (q.next_scan_at is null or q.next_scan_at<=now())) as due,
        (select count(*) from public.monitor_scan_items q where q.monitor_id=m.id
          and q.queue_generation=m.queue_generation and q.last_scanned_at is null) as unchecked,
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
        and (m.expires_at is null or m.expires_at>=current_date)
      order by m.user_id,m.name
    ) rowdata)
  );
end $$;
revoke all on function public.radar_admin() from public,anon;
grant execute on function public.radar_admin() to authenticated;

-- An edit trigger can attach a shared offer before the scanner sees it.
-- Return still-eligible first notifications until the durable outbox owns them.
create or replace function public.reconcile_monitor_offers(p_monitor_id uuid)
returns jsonb language sql security definer set search_path = public as $$
  with candidates as materialized (
    select f.id as offer_id, m.id as monitor_id, m.user_id, m.queue_generation,
           f.price_pln, f.last_seen_at, f.verification_status, f.travel_date,
           x.id as match_id, x.visible, x.telegram_eligible, x.notified_at
    from public.monitors m
    join public.flight_offers f on f.verification_status <> 'stale'
       and f.last_seen_at >= now() - interval '7 days'
       and public.offer_matches_monitor_filters(f.id,m.filters)
    left join public.user_matches x on x.monitor_id=m.id and x.user_id=m.user_id and x.offer_id=f.id
    where m.id=p_monitor_id and m.status='active'
  ), changed as (
    insert into public.user_matches as existing
      (user_id,monitor_id,offer_id,stars,visible,telegram_eligible,new_airline)
    select c.user_id,c.monitor_id,c.offer_id,3,true,true,false from candidates c
    where c.visible is distinct from true
    on conflict (user_id,monitor_id,offer_id) do update
      set visible=true,telegram_eligible=true,updated_at=now()
      where existing.visible is distinct from true
    returning offer_id
  )
  select jsonb_build_object(
    'matched_count',count(*),
    'new_offer_ids',coalesce(jsonb_agg(c.offer_id) filter (
      where d.offer_id is not null and c.match_id is null),'[]'::jsonb),
    'reactivated_offer_ids',coalesce(jsonb_agg(c.offer_id) filter (
      where d.offer_id is not null and c.match_id is not null),'[]'::jsonb),
    'pending_offer_ids',coalesce(jsonb_agg(c.offer_id) filter (
      where c.visible and c.telegram_eligible and c.notified_at is null
        and c.verification_status='verified' and c.last_seen_at>now()-interval '24 hours'
        and c.travel_date>=current_date and c.price_pln>0
        and exists(select from public.telegram_connections t where t.user_id=c.user_id)
        and not exists(select from public.telegram_outbox o where
          o.dedupe_key=c.match_id::text||':'||c.price_pln::text||':'||c.queue_generation::text)
    ),'[]'::jsonb)
  ) from candidates c left join changed d using(offer_id)
$$;
revoke all on function public.reconcile_monitor_offers(uuid) from public,anon,authenticated;
grant execute on function public.reconcile_monitor_offers(uuid) to service_role;
notify pgrst,'reload schema';

-- Provider hints never count as queue completions or as verified fares.
create table if not exists public.radar_signals (
  monitor_id uuid not null references public.monitors(id) on delete cascade,
  generation bigint not null,
  provider text not null check (provider in ('rss','aviasales','calendar')),
  checked_at timestamptz not null default now(),
  items jsonb not null check (jsonb_typeof(items)='array' and jsonb_array_length(items)<=40),
  primary key (monitor_id,provider)
);
create table if not exists public.radar_pilot (
  id integer primary key check (id=1),
  started_at timestamptz not null default now(),
  final_report jsonb
);
create table if not exists public.radar_batches (
  slot bigint primary key,
  started_at timestamptz not null default now(),
  stats jsonb
);
create table if not exists public.radar_search_budget (
  id uuid primary key default gen_random_uuid(),
  taken_at timestamptz not null default now()
);
alter table public.radar_signals enable row level security;
alter table public.radar_pilot enable row level security;
alter table public.radar_batches enable row level security;
alter table public.radar_search_budget enable row level security;
revoke all on public.radar_signals,public.radar_batches,public.radar_pilot,public.radar_search_budget
  from public,anon,authenticated;
grant select,insert,update,delete on public.radar_signals,public.radar_batches to service_role;
grant select on public.radar_pilot to service_role;
grant select on public.radar_signals to authenticated;
drop policy if exists own_signals on public.radar_signals;
create policy own_signals on public.radar_signals for select to authenticated using (
  checked_at > now()-interval '12 hours' and exists (
    select from public.monitors m where m.id=monitor_id and m.user_id=auth.uid()
    and public.is_active_user(m.user_id) and m.status='active' and m.queue_generation=generation
  )
);

-- A slot is shared by automatic and manually restarted jobs. Neither resets the pilot.
create or replace function public.start_radar_batch()
returns bigint language plpgsql security definer set search_path=public as $$
declare s bigint := floor(extract(epoch from now())/21600); claimed bigint;
begin
  insert into public.radar_pilot(id) values(1) on conflict do nothing;
  insert into public.radar_batches(slot) values(s) on conflict do nothing returning slot into claimed;
  delete from public.radar_signals where checked_at<=now()-interval '12 hours';
  delete from public.radar_batches where started_at<now()-interval '35 days';
  delete from public.radar_search_budget where taken_at<now()-interval '32 days';
  return claimed;
end $$;

-- Charge before every external search, even if it times out. All callers share
-- this rolling budget, across calendar months, restarts and key changes.
create or replace function public.take_radar_search()
returns boolean language plpgsql security definer set search_path=public as $$
begin
  perform 1 from public.radar_pilot where id=1 for update;
  if not found or public.google_scan_pause_until() is not null then return false; end if;
  if (select count(*) from public.radar_search_budget where taken_at>=now()-interval '24 hours')>=8
     or (select count(*) from public.radar_search_budget where taken_at>=now()-interval '31 days')>=240
    then return false; end if;
  insert into public.radar_search_budget default values;
  return true;
end $$;

-- Freeze after exactly 168 hours, not seven calendar days or seven launches.
create or replace function public.radar_pilot_stats()
returns jsonb language plpgsql stable security definer set search_path=public as $$
declare a timestamptz; b timestamptz; frozen jsonb; summary jsonb;
begin
  select started_at,final_report into a,frozen from public.radar_pilot where id=1;
  if a is null then return null; end if;
  b:=a+interval '168 hours';
  if frozen is null then
    select jsonb_build_object(
      'batches',count(stats),'incomplete',count(*)-count(stats),
      'rss_ok',count(*) filter(where (stats->>'feeds')::int>0),
      'avia_ok',count(*) filter(where stats->>'aviasales' in ('ok','partial')),
      'avia_missing',count(*) filter(where stats->>'aviasales'='missing'),
      'serp_missing',count(*) filter(where stats->>'serpapi'='missing'),
      'calendar_ok',count(*) filter(where (stats->>'calendars')::int>0),
      'calendar_dates',coalesce(sum((stats->>'dates')::int),0),
      'requests',coalesce(sum((stats->>'requests')::int),0),
      'signals',coalesce(sum((stats->>'signals')::int),0),
      'verified',coalesce(sum((stats->>'verified')::int),0)
    ) into summary from public.radar_batches where started_at>=a and started_at<b;
    summary:=summary || (select jsonb_build_object(
      'scans',count(*),
      'google_ok',count(*) filter(where sources->>'google'='ok'),
      'google_bad',count(*) filter(where status in ('blocked','error') or sources->>'google'='unavailable'),
      'checked',coalesce(sum((sources->>'first_checks')::integer),0)+coalesce(sum((sources->>'refreshes')::integer),0))
      from public.scan_runs where finished_at>=a and finished_at<b)
      || jsonb_build_object(
        'alerts',(select count(*) from public.telegram_outbox where sent_at>=a and sent_at<b),
        'charters',(select count(*) from public.radar_receipts where notice_key like 'charter:%' and sent_at>=a and sent_at<b),
        'rainbow',(select count(*) from public.radar_batches where started_at>=a and started_at<b and stats->>'rainbow'='fresh'));
  end if;
  return jsonb_build_object('start',a,'end',b,'complete',now()>=b,'report',coalesce(frozen,summary),
    'last',(select stats||jsonb_build_object('at',started_at) from public.radar_batches where stats is not null order by slot desc limit 1));
end $$;
create or replace function public.radar_pilot_admin()
returns jsonb language sql stable security definer set search_path=public as $$
  select case when public.is_admin() then public.radar_pilot_stats() end
$$;
create or replace function public.finish_radar_pilot()
returns jsonb language plpgsql security definer set search_path=public as $$
declare result jsonb;
begin
  update public.radar_pilot set final_report=public.radar_pilot_stats()->'report'
    where id=1 and final_report is null and started_at+interval '168 hours'<=now();
  select jsonb_build_object('start',started_at,'report',final_report) into result from public.radar_pilot
    where id=1 and final_report is not null and started_at>now()-interval '14 days'
    and exists(select from public.profiles p join public.telegram_connections c on c.user_id=p.id
      where p.status='active' and p.role='admin' and not exists(
        select from public.radar_receipts r where r.user_id=p.id and r.notice_key='pilot:free:v1' and r.sent_at is not null));
  return result;
end $$;
revoke all on function public.start_radar_batch(), public.take_radar_search(), public.radar_pilot_stats(),
  public.radar_pilot_admin(), public.finish_radar_pilot() from public,anon,authenticated;
grant execute on function public.start_radar_batch(), public.take_radar_search(), public.finish_radar_pilot() to service_role;
grant execute on function public.radar_pilot_admin() to authenticated;

-- Optional personal relay. Never store mail, message headers, addresses, OAuth
-- grants or bot tokens. A pairing can only ring its owner's bell.
create table if not exists public.radar_mail_relay(
  user_id uuid primary key references public.profiles(id) on delete cascade,
  key_hash bytea unique not null,
  last_event text,
  pending_at timestamptz,
  next_try timestamptz not null default now()
);
alter table public.radar_mail_relay enable row level security;
revoke all on public.radar_mail_relay from public,anon,authenticated;
grant update(pending_at),select(user_id,last_event) on public.radar_mail_relay to service_role;
create or replace function public.radar_pair_mail(p_enable boolean)
returns text language plpgsql security definer set search_path=public as $$
declare u uuid:=auth.uid(); secret text;
begin
  if u is null or not public.is_active_user(u) then return null; end if;
  delete from public.radar_mail_relay where user_id=u;
  if p_enable is not true then return 'off'; end if;
  secret:=gen_random_uuid()::text||gen_random_uuid()::text;
  insert into public.radar_mail_relay(user_id,key_hash) values(u,sha256(convert_to(secret,'UTF8')));
  return secret;
end $$;
create or replace function public.radar_mail_ping(p_secret text,p_event text)
returns boolean language plpgsql security definer set search_path=public as $$
begin
  if length(p_secret)<>72 or p_event is null or p_event !~ '^[a-f0-9]{64}$' then return false; end if;
  update public.radar_mail_relay set last_event=p_event,pending_at=now()
    where key_hash=sha256(convert_to(p_secret,'UTF8')) and last_event is distinct from p_event
    and exists(select from public.profiles p where p.id=user_id and p.status='active');
  return found;
end $$;
create or replace function public.claim_radar_mail()
returns table(owner_id uuid,event_id text,chat text)
language sql security definer set search_path=public as $$
  update public.radar_mail_relay r set next_try=now()+interval '15 minutes'
  from public.telegram_connections c join public.profiles p on p.id=c.user_id
  where c.user_id=r.user_id and p.status='active' and r.next_try<=now()
    and r.pending_at>now()-interval '24 hours'
  returning r.user_id,r.last_event,c.chat_id::text
$$;
revoke all on function public.radar_pair_mail(boolean), public.radar_mail_ping(text,text),public.claim_radar_mail()
  from public,anon,authenticated;
grant execute on function public.radar_pair_mail(boolean) to authenticated;
grant execute on function public.radar_mail_ping(text,text) to anon;
grant execute on function public.claim_radar_mail() to service_role;
notify pgrst,'reload schema';

-- Internal priorities contain no user identity or notification endpoints.
create or replace function public.radar_priority_context()
returns table(monitor_id uuid,wait_hours integer,failed_keys jsonb)
language sql stable security definer set search_path=public as $$
  select m.id, greatest(0,floor(extract(epoch from now()-coalesce((
    select max(f.last_seen_at) from public.user_matches x join public.flight_offers f on f.id=x.offer_id
    where x.monitor_id=m.id and x.user_id=m.user_id and x.visible and f.verification_status='verified'
      and f.price_pln>0 and f.travel_date>=(now() at time zone 'Europe/Warsaw')::date
      and public.offer_matches_monitor_filters(f.id,m.filters)
  ),m.created_at))/3600))::int,
  coalesce((select jsonb_agg(jsonb_build_array(t.origin,t.destination,t.travel_date,
             coalesce(t.return_date::text,''),lower(replace(t.cabin,'_','-')))) from (
    select q.* from public.monitor_scan_items q
    where q.monitor_id=m.id and q.queue_generation=m.queue_generation and q.last_report ? 'failed'
      and q.travel_date >= (now() at time zone 'Europe/Warsaw')::date
    order by q.next_scan_at,q.id limit 24
  ) t),'[]'::jsonb)
  from public.monitors m join public.profiles p on p.id=m.user_id
  where m.status='active' and p.status='active' and (m.expires_at is null or m.expires_at>=current_date)
$$;
revoke all on function public.radar_priority_context() from public,anon,authenticated;
grant execute on function public.radar_priority_context() to service_role;

-- Coverage is per query. Rejection counts describe individual offers from
-- the latest successful reads in the last day, never a lifetime total.
create or replace function public.get_monitor_scan_progress(p_monitor_id uuid)
returns jsonb language sql stable security definer set search_path = public as $$
  with scope as (
    select m.id mid, q.id,q.next_scan_at,q.last_scanned_at,q.last_report,
           case when q.last_scanned_at>now()-interval '24 hours' and not (q.last_report ? 'failed')
                then q.last_report end r
    from public.monitors m left join public.monitor_scan_items q
      on q.monitor_id=m.id and q.queue_generation=m.queue_generation
        and q.travel_date >= (now() at time zone 'Europe/Warsaw')::date
    where m.id=p_monitor_id and m.user_id=auth.uid() and public.is_active_user(m.user_id)
  )
  select jsonb_build_object(
    'total_count',count(id),'due_count',count(id) filter(where next_scan_at<=now() or next_scan_at is null),
    'scanned_count',count(last_scanned_at),'recent_count',count(id) filter(where last_scanned_at>now()-interval '24 hours'),
    'failed',count(id) filter(where last_report ? 'failed'),'no_flights',count(id) filter(where r='{}'::jsonb),
    'lowest',min((r->>'lowest')::int),'hours',24,
    'budget',coalesce(sum((r->>'budget')::int),0),'duration',coalesce(sum((r->>'duration')::int),0),
    'stops',coalesce(sum((r->>'stops')::int),0),'airline',coalesce(sum((r->>'airline')::int),0),
    'unconfirmed',coalesce(sum((r->>'unconfirmed')::int),0),'matched',coalesce(sum((r->>'matched')::int),0))
  from scope group by mid
$$;
revoke all on function public.get_monitor_scan_progress(uuid) from public,anon;
grant execute on function public.get_monitor_scan_progress(uuid) to authenticated;

-- Only aggregate diagnostics are exposed here. Never expose per-account secrets,
-- raw provider responses, search terms or internal prioritization keys.
create or replace function public.radar_source_metrics()
returns jsonb language sql stable security definer set search_path=public as $$
  with batches as (
    select stats s,started_at from public.radar_batches where started_at>now()-interval '7 days' and stats is not null
  )
  select case when public.is_admin() and public.is_active_user(auth.uid()) then jsonb_build_object(
    'reserved_day',(select count(*) from public.radar_search_budget where taken_at>=now()-interval '24 hours'),
    'reserved_month',(select count(*) from public.radar_search_budget where taken_at>=now()-interval '31 days'),
    'account',(select s->'account' from batches where s ? 'account' order by started_at desc limit 1),
    'latest',(select jsonb_build_object('at',started_at,'serpapi',s->>'serpapi','aviasales',s->>'aviasales',
        'feeds',s->'feeds','reconciled',s->'reconciled','errors',s->'reconcile_errors',
        'strategy',s->>'strategy') from batches order by started_at desc limit 1),
    'google',(select jsonb_build_object('scans',count(*),
       'read',count(*) filter(where sources->>'google' in ('ok','partial')),
       'checked',coalesce(sum((sources->>'first_checks')::int),0)+coalesce(sum((sources->>'refreshes')::int),0),
       'saved',coalesce(sum((sources->>'shared_savings')::int),0),
       'matches',coalesce(sum((sources->>'matches')::int),0))
       from public.scan_runs where finished_at>now()-interval '7 days' and query_count>0),
    'charters',(select count(*) from public.radar_receipts where notice_key like 'charter:%' and sent_at>now()-interval '7 days'),
    'totals',(select jsonb_build_object('batches',count(*),
       'avia_calls',coalesce(sum((s->>'avia_calls')::int),0),'avia_prices',coalesce(sum((s->>'avia_prices')::int),0),
       'avia_signals',coalesce(sum((s->>'aviasales_signals')::int),0),
       'rss_articles',coalesce(sum((s->>'articles')::int),0),'rss_signals',coalesce(sum((s->>'rss_signals')::int),0),
       'serp_requests',coalesce(sum((s->>'requests')::int),0),'calendar_signals',coalesce(sum((s->>'calendar_signals')::int),0),
       'verified',coalesce(sum((s->>'verified')::int),0),'reconciled',coalesce(sum((s->>'reconciled')::int),0),
       'errors',coalesce(sum((s->>'reconcile_errors')::int),0)) from batches)
  ) end
$$;
revoke all on function public.radar_source_metrics() from public,anon;
grant execute on function public.radar_source_metrics() to authenticated;
notify pgrst,'reload schema';

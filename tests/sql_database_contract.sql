\set ON_ERROR_STOP on

create extension if not exists pgcrypto;
create schema if not exists auth;

do $$ begin
  if not exists (select 1 from pg_roles where rolname = 'anon') then create role anon; end if;
  if not exists (select 1 from pg_roles where rolname = 'authenticated') then create role authenticated; end if;
  if not exists (select 1 from pg_roles where rolname = 'service_role') then create role service_role; end if;
end $$;

create function auth.uid() returns uuid language sql stable as $$ select null::uuid $$;

create table public.profiles (
  id uuid primary key,
  status text not null default 'active'
);
create function public.is_active_user(user_id uuid) returns boolean language sql stable as $$
  select exists (select 1 from public.profiles where id = user_id and status = 'active' and user_id=auth.uid())
$$;

create table public.invites (
  id uuid primary key default gen_random_uuid(),
  expires_at timestamptz not null
);
create table public.monitors (
  id uuid primary key,
  user_id uuid not null references public.profiles(id) on delete cascade,
  status text not null default 'active',
  queue_generation bigint not null default 0,
  filters jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now()
);
create table public.flight_offers (
  id uuid primary key,
  route text not null,
  origin text not null,
  destination text not null,
  travel_date date not null,
  cabin text not null,
  airline text not null default '',
  airline_name text not null default '',
  price_pln integer,
  duration_minutes integer,
  raw jsonb not null default '{}'::jsonb,
  last_seen_at timestamptz not null default now()
);
create table public.offer_price_history (
  id bigint generated always as identity primary key,
  offer_id uuid not null references public.flight_offers(id) on delete cascade,
  price_pln integer not null,
  observed_at timestamptz not null default now()
);
create table public.user_matches (
  id uuid primary key,
  user_id uuid not null references public.profiles(id) on delete cascade,
  monitor_id uuid not null references public.monitors(id) on delete cascade,
  offer_id uuid not null references public.flight_offers(id) on delete cascade,
  feedback text
);
create table public.feedback (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.profiles(id) on delete cascade,
  match_id uuid not null references public.user_matches(id) on delete cascade,
  verdict text not null,
  unique (user_id, match_id)
);
create table public.scan_runs (
  id uuid primary key default gen_random_uuid(),
  started_at timestamptz not null default now()
);
create table public.telegram_auth_attempts (
  id bigint generated always as identity primary key,
  attempted_at timestamptz not null default now()
);

alter table public.flight_offers
  add column verification_status text not null default 'verified',
  add column verification_note text not null default '',
  add column fingerprint text,
  add column source text,
  add column return_date date,
  add column trip_type text not null default 'one_way',
  add column stops integer,
  add column aircraft text,
  add column link text,
  add column tags jsonb not null default '{}'::jsonb;
alter table public.user_matches
  add column stars integer not null default 3,
  add column notified_at timestamptz,
  add column updated_at timestamptz not null default now(),
  add column visible boolean not null default true;
create or replace function public.offer_matches_monitor_filters(p_offer_id uuid, p_filters jsonb)
returns boolean language sql stable as $$ select true $$;

create table public.monitor_scan_items (
  id uuid primary key default gen_random_uuid(),
  monitor_id uuid not null references public.monitors(id) on delete cascade,
  origin text not null,
  destination text not null,
  travel_date date not null,
  return_date date,
  trip_type text not null default 'one_way',
  cabin text not null,
  last_scanned_at timestamptz,
  next_scan_at timestamptz not null default now(),
  created_at timestamptz not null default now()
);
create unique index monitor_scan_items_one_way_key
  on public.monitor_scan_items(monitor_id, origin, destination, travel_date, cabin)
  where return_date is null and trip_type = 'one_way';
create unique index monitor_scan_items_round_trip_key
  on public.monitor_scan_items(monitor_id, origin, destination, travel_date, return_date, cabin)
  where return_date is not null and trip_type = 'round_trip';

\ir ../supabase/migrations/20260802000500_round_trip_retention_telegram.sql
\ir ../supabase/migrations/20260802000600_durable_preferences.sql
\ir ../supabase/migrations/20260802000700_preference_integrity.sql
\ir ../supabase/migrations/20260802000800_atomic_scan_queue.sql
\ir ../supabase/migrations/20260803000100_final_audit_hardening.sql
\ir ../supabase/migrations/20260810000100_offer_city_code_search.sql
\ir ../supabase/migrations/20261212000100_charter_boards.sql
\ir ../supabase/migrations/20261212000200_charter_arrivals.sql
alter table public.monitors add column telegram_rules jsonb default '{}';
alter table public.monitor_scan_items add column queue_generation bigint not null default 0;
alter table public.profiles add column role text default 'user';
create table public.telegram_connections(user_id uuid primary key, chat_id text);
create table public.telegram_outbox(id uuid primary key default gen_random_uuid(), user_id uuid,
  dedupe_key text unique default gen_random_uuid()::text,
  monitor_id uuid, match_id uuid, chat_id text, generation bigint, price_pln integer, attempts integer default 0,
  available_at timestamptz default now(), status text default 'pending', updated_at timestamptz default now(),
  created_at timestamptz default now(), last_error text);
\ir ../supabase/migrations/20261212000300_radar_reliability.sql
alter table public.monitors add column name text default 'Test', add column created_at timestamptz default now(), add column expires_at date, add column next_scan_at timestamptz;
alter table public.scan_runs add column status text, add column finished_at timestamptz;
alter table public.telegram_outbox add column sent_at timestamptz;
create function public.is_admin() returns boolean language sql stable as $$ select exists(select from public.profiles where id=auth.uid() and role='admin') $$;
\ir ../supabase/migrations/20261212000400_radar_dashboard.sql
\ir ../supabase/migrations/20261212000500_scope_radar_timer.sql
alter table public.user_matches add column if not exists last_notified_price integer,
  add column if not exists notified_generation bigint;
\ir ../supabase/migrations/20261212000600_radar_feedback.sql
alter table public.flight_offers add column departure text, alter column id set default gen_random_uuid();
create unique index flight_offer_test_identity on public.flight_offers(fingerprint);
\ir ../supabase/migrations/20261213000100_batch_fares.sql
alter table public.scan_runs add column blocked boolean default false,
  add column query_count integer default 0, add column error text;
\ir ../supabase/migrations/20261213000200_google_scan_pause.sql
alter table public.scan_runs add column due_count integer default 0,
  add column deferred_count integer default 0;
\ir ../supabase/migrations/20261214000100_queue_recovery.sql
\ir ../supabase/migrations/20261216000100_reduce_empty_refreshes.sql
alter table public.user_matches alter column id set default gen_random_uuid(),
  add column if not exists telegram_eligible boolean default false,
  add column if not exists new_airline boolean default false,
  add unique(user_id,monitor_id,offer_id);
\ir ../supabase/migrations/20261219000100_recover_pending_alerts.sql
\ir ../supabase/migrations/20261219000200_free_radar.sql
\ir ../supabase/migrations/20261219000300_source_insights.sql
-- Use the real filter function instead of the permissive stub for this
-- cross-monitor scenario. Restore the rest of the fixtures on rollback.
begin;
\ir ../supabase/migrations/20261219000400_shared_offer_carriers.sql
do $$
declare u uuid; m uuid; f uuid:=gen_random_uuid(); prefs jsonb; result jsonb;
begin
 insert into public.flight_offers(id,route,origin,destination,travel_date,return_date,trip_type,
     cabin,price_pln,stops,duration_minutes,raw)
   values(f,'GDN → KIX','GDN','KIX',current_date+10,current_date+24,'round_trip',
     'ECONOMY',4500,1,1040,'{"return_duration_h":19,"return_stops":1,"round_trip_verified":true,"carrier_codes":["LO","AY"]}');
 for i in 1..6 loop
   u:=gen_random_uuid(); m:=gen_random_uuid();
   insert into public.profiles(id) values(u);
   insert into public.telegram_connections values(u,'local-test');
   prefs:=jsonb_build_object('trip_type','round_trip','origins',array['GDN'],'destinations',array['KIX'],
     'from',current_date+9,'to',current_date+11,'return_from',current_date+20,'return_to',current_date+26,
     'cabins',array['ECONOMY'],'max_stops',1,'budget_pln',case when i=3 then 4000 else 5000 end,
     'max_duration_h',case when i=4 then 18 else 20 end);
   if i=6 then prefs:=prefs||'{"excluded_airlines":[" ay "]}'::jsonb; end if;
   insert into public.monitors(id,user_id,filters,status,created_at)
     values(m,u,prefs,case when i=5 then 'paused' else 'active' end,now()-interval '50 hours');
   result:=public.reconcile_monitor_offers(m);
   if jsonb_array_length(result->'new_offer_ids') is distinct from (case when i<=2 then 1 else 0 end)
      then raise exception 'wrong shared assignment %',i; end if;
   if public.reconcile_monitor_offers(m)->'new_offer_ids'<>'[]'::jsonb then raise exception 'replayed match'; end if;
   if i<=2 and not exists(select from public.radar_priority_context() where monitor_id=m and wait_hours=0)
      then raise exception 'offer did not reset priority'; end if;
   if i in (3,4) and not exists(select from public.radar_priority_context() where monitor_id=m and wait_hours=50)
      then raise exception 'starved filter missing'; end if;
 end loop;
 if (select count(distinct user_id) from public.user_matches where offer_id=f)<>2
    then raise exception 'shared offer lost or leaked'; end if;
 update public.flight_offers set price_pln=0 where id=f;
 if public.offer_matches_monitor_filters(f,prefs-'excluded_airlines') then raise exception 'zero price'; end if;
end $$;
rollback;
begin;
do $$
declare u uuid:=gen_random_uuid(); i integer;
begin
 if public.start_radar_batch() is null or public.start_radar_batch() is not null then
    raise exception 'duplicate pilot slot'; end if;
 if public.finish_radar_pilot() is not null then raise exception 'early report'; end if;
 for i in 1..8 loop
    if not public.take_radar_search() then raise exception 'expected free search'; end if;
 end loop;
 if public.take_radar_search() then raise exception 'over daily limit'; end if;
 update public.radar_search_budget set taken_at=now()-interval '2 days';
 insert into public.radar_search_budget(taken_at) select now()-interval '4 days' from generate_series(1,232);
 if public.take_radar_search() then raise exception 'over monthly limit'; end if;
 insert into public.profiles(id,role) values(u,'admin');
 insert into public.telegram_connections values(u,'test');
 update public.radar_pilot set started_at=now()-interval '168 hours';
 if public.finish_radar_pilot()->'report' is null then raise exception 'missing report'; end if;
 if has_function_privilege('authenticated','public.take_radar_search()','execute')
    or has_function_privilege('anon','public.radar_pair_mail(boolean)','execute')
    or has_table_privilege('authenticated','public.radar_batches','select')
    or has_table_privilege('anon','public.radar_signals','select') then raise exception 'pilot access'; end if;
end $$;
rollback;
begin;
do $$
declare u uuid:=gen_random_uuid(); m uuid:=gen_random_uuid(); f uuid:=gen_random_uuid();
        x uuid; result jsonb;
begin
  insert into public.profiles(id) values(u);
  insert into public.monitors(id,user_id,queue_generation) values(m,u,3);
  insert into public.telegram_connections values(u,'test');
  insert into public.flight_offers(id,route,origin,destination,travel_date,cabin,price_pln)
    values(f,'WAW → BKK','WAW','BKK',current_date+10,'ECONOMY',1300);
  result := public.reconcile_monitor_offers(m);
  if result->'new_offer_ids' <> jsonb_build_array(f) then raise exception 'shared offer missing'; end if;
  select id into x from public.user_matches where monitor_id=m and offer_id=f;
  update public.user_matches set updated_at=now()-interval '1 hour' where id=x;
  result := public.reconcile_monitor_offers(m);
  if result->'new_offer_ids' <> '[]'::jsonb or result->'pending_offer_ids' <> jsonb_build_array(f)
     or exists(select from public.user_matches where id=x and updated_at=now())
    then raise exception 'lost alert after edit or needless rewrite'; end if;
  insert into public.telegram_outbox(user_id,monitor_id,match_id,dedupe_key,price_pln,generation)
    values(u,m,x,x::text||':1300:3',1300,3);
  if public.reconcile_monitor_offers(m)->'pending_offer_ids' <> '[]'::jsonb
    then raise exception 'duplicated queued alert'; end if;
  update public.flight_offers set price_pln=1190,last_seen_at=now()-interval '25 hours' where id=f;
  if public.reconcile_monitor_offers(m)->'pending_offer_ids' <> '[]'::jsonb
    then raise exception 'stale alert'; end if;
  update public.flight_offers set last_seen_at=now() where id=f;
  update public.user_matches set notified_at=now() where id=x;
  if public.reconcile_monitor_offers(m)->'pending_offer_ids' <> '[]'::jsonb
    then raise exception 'already delivered first notification'; end if;
end $$;
rollback;
begin;
do $$
begin
  insert into public.scan_runs(started_at,finished_at,status,blocked) values
    (now()-interval '6 hours',now()-interval '5 hours 59 minutes 59 seconds','blocked',true),
    (now()-interval '2 hours',now()-interval '2 hours','error',false);
  if public.google_scan_pause_until() is distinct from now()+interval '1 second'
    then raise exception 'newer error hid a block'; end if;
  if public.finish_radar_task_and_check_pause('[]',false,now()) is distinct from now()+interval '1 second'
    then raise exception 'active job missed a concurrent block'; end if;
  if public.reserve_scan_slot() is not null or public.force_reserve_scan_slot() is not null
    then raise exception 'reservation during pause'; end if;
  if exists(select from public.scan_runs where status='queued')
    then raise exception 'unexpected queue entry'; end if;
  update public.scan_runs set finished_at=now()-interval '6 hours' where blocked;
  if public.google_scan_pause_until() is not null or public.reserve_scan_slot() is null
    then raise exception 'six hour boundary'; end if;
end $$;
rollback;
begin;
do $$
declare
  f jsonb := '{"fingerprint":"f1","route":"WAW → BKK","origin":"WAW","destination":"BKK",
    "travel_date":"2027-01-05","cabin":"ECONOMY","airline":"LO","airline_name":"LOT",
    "price_pln":1400,"raw":{},"tags":[],"last_seen_at":"2026-12-13T10:00:00Z",
    "trip_type":"one_way","source":"Google Flights","verification_status":"verified","verification_note":""}';
  batch jsonb := jsonb_build_array(f,f||'{"fingerprint":"f2"}'::jsonb);
begin
  if has_function_privilege('authenticated','public.save_radar_fares(jsonb)','execute')
    or has_function_privilege('anon','public.save_radar_fares(jsonb)','execute')
    then raise exception 'public fare write'; end if;
  if (select count(*) from public.save_radar_fares(batch))<>2 then raise exception 'lost card'; end if;
  perform public.save_radar_fares(batch);
  perform public.save_radar_fares(jsonb_build_array(f||'{"price_pln":1200}'::jsonb));
  if (select count(*) from public.offer_price_history)<>3 or
     (select price_pln from public.flight_offers where fingerprint='f1')<>1200
    then raise exception 'incorrect price history'; end if;
end $$;
rollback;

-- Exercise real clock SQL against an offline transport. No outgoing requests.
begin;
create schema net;
create table net._http_response(id bigint,status_code int);
create function net.http_post(url text,headers jsonb,body jsonb,timeout_milliseconds int)
returns bigint language sql as $$ select 321::bigint $$;
create schema cron;
create table cron.job(jobid bigint generated always as identity, jobname text unique,
  schedule text, command text, active boolean default true);
create function cron.schedule(text,text,text) returns bigint language sql as $$
  insert into cron.job(jobname,schedule,command) values($1,$2,$3)
  on conflict(jobname) do update set schedule=excluded.schedule, command=excluded.command
  returning jobid
$$;
select cron.schedule('flight-radar-heartbeat','8,23,38,53 * * * *','select radar_private.wake_radar()');
\set clock_sql `sed '/^create extension/d' ../supabase/radar_timer.sql`
:clock_sql
do $$ begin
 if (select count(*) from cron.job)<>1 or not exists(
   select from cron.job where jobname='flight-radar-heartbeat' and active
     and schedule='11,26,41,56 * * * *' and command='select radar_private.wake_radar()'
 ) then raise exception 'server clock was not rescheduled in place'; end if;
 update radar_private.timer set outcome='scan', dispatched=now(),request_id=123 where singleton;
 insert into net._http_response values (123,502);
 perform radar_private.wake_radar();
 if not exists(select from radar_private.timer where dispatched is null and last_http=502 and request_id=321)
 then raise exception 'failed dispatch did not release'; end if;
 update radar_private.timer set outcome='scan', dispatched=now() where singleton;
 insert into net._http_response values (321,204);
 perform radar_private.wake_radar();
 if exists(select from radar_private.timer where dispatched is not null)
 then raise exception 'accepted but not started'; end if;
 update radar_private.timer set outcome='scan', dispatched=now() where singleton;
 insert into public.scan_runs(started_at,sources) values(now(),'{"watchdog":true}');
 perform radar_private.wake_radar();
 if exists(select from radar_private.timer where dispatched is null)
 then raise exception 'started scanner must not be replayed'; end if;
end $$;
rollback;

-- A due monitor resumes on the server, without a browser or local scheduler.
begin;
do $$
declare
  owner_id uuid := gen_random_uuid();
  ticket_id uuid;
begin
  insert into public.profiles(id,status) values(owner_id,'active');
  insert into public.monitors(id,user_id,filters,status,next_scan_at)
    values(gen_random_uuid(),owner_id,'{}','active',now()-interval '1 hour');
  insert into public.scan_runs(started_at,finished_at,status,blocked)
    values(now()-interval '6 hours',now()-interval '5 hours 59 minutes','blocked',true);
  update radar_private.timer set ticket=gen_random_uuid(),tick=now() where singleton returning ticket into ticket_id;
  if public.consume_radar_tick(ticket_id) is distinct from 'idle' then raise exception 'early start'; end if;
  update public.scan_runs set finished_at=now()-interval '6 hours 2 minutes',
    started_at=now()-interval '6 hours 3 minutes' where blocked;
  update radar_private.timer set ticket=gen_random_uuid(),tick=now() where singleton returning ticket into ticket_id;
  if public.consume_radar_tick(ticket_id) is distinct from 'scan' then raise exception 'missing restart'; end if;
  if public.reserve_scan_slot() is null then raise exception 'missing server lease'; end if;
  update public.scan_runs set started_at=now()-interval '6 minutes', status='partial',
    finished_at=now()-interval '5 minutes' where status='queued';
  if public.reserve_scan_slot() is not null then raise exception 'second scheduler duplicated the scan'; end if;
end $$;
rollback;

insert into public.profiles(id) values ('00000000-0000-0000-0000-000000000001');
insert into public.monitors(id, user_id, filters) values (
  '10000000-0000-0000-0000-000000000001',
  '00000000-0000-0000-0000-000000000001',
  '{"budget_pln": 5000}'
);

-- Verify charter reads with authenticated privileges, not as the table owner.
begin;
create or replace function auth.uid() returns uuid language sql stable as $$
  select current_setting('test.charter_uid')::uuid
$$;
grant usage on schema auth to authenticated;
grant select on public.monitors, public.profiles to authenticated;
insert into public.radar_signals(monitor_id,generation,provider,items) values
 ('10000000-0000-0000-0000-000000000001',0,'rss','[]');
insert into public.monitor_charters values
 ('10000000-0000-0000-0000-000000000001',0,now(),false,'[]');
insert into public.charter_catalog(id,checked_at,destinations) values (1,now(),'[]');
do $$ begin
  if (select arrivals from public.charter_catalog where id=1) <> '[]'::jsonb
  then raise exception 'old catalog write incompatible with arrivals'; end if;
  begin
    update public.charter_catalog set arrivals='{}';
    raise exception 'malformed arrivals accepted';
  exception when check_violation then null; end;
end $$;
set local role authenticated;
set local test.charter_uid = '00000000-0000-0000-0000-000000000001';
do $$ begin
  if (select count(*) from public.monitor_charters) <> 1 or (select count(*) from public.charter_catalog) <> 1
  then raise exception 'current charter batch hidden from its owner'; end if;
  if (select count(*) from public.radar_signals)<>1 then raise exception 'missing signals'; end if;
  if public.radar_pilot_admin() is not null then raise exception 'private pilot'; end if;
  if has_table_privilege('authenticated','public.monitor_charters','INSERT') or
     has_table_privilege('anon','public.charter_catalog','SELECT')
  then raise exception 'unexpected charter table privileges'; end if;
end $$;
reset role;
do $$
declare k text:=public.radar_pair_mail(true);
begin
  if length(k) is distinct from 72 then raise exception 'pairing'; end if;
  if not public.radar_mail_ping(k,repeat('c',64)) or public.radar_mail_ping(k,repeat('c',64))
     or public.radar_mail_ping(repeat('x',72),repeat('c',64)) then raise exception 'mail duplicate'; end if;
  insert into public.telegram_connections values (auth.uid(),'123');
  if (select count(*) from public.claim_radar_mail())<>1 then raise exception 'no bell'; end if;
  if exists(select from public.claim_radar_mail()) then raise exception 'repeated bell'; end if;
  perform public.radar_pair_mail(false);
  if public.radar_mail_ping(k,repeat('d',64)) then raise exception 'revoked bell'; end if;
end $$;
insert into public.profiles(id) values ('00000000-0000-0000-0000-000000000002');
set local role authenticated;
set local test.charter_uid = '00000000-0000-0000-0000-000000000002';
do $$ begin
  if exists(select from public.monitor_charters) then raise exception 'foreign monitor visible'; end if;
  if exists(select from public.radar_signals) then raise exception 'foreign signals'; end if;
end $$;
reset role;
update public.monitors set queue_generation=1;
update public.charter_catalog set checked_at=now()-interval '13 hours';
set local role authenticated;
set local test.charter_uid = '00000000-0000-0000-0000-000000000001';
do $$ begin
  if exists(select from public.monitor_charters) or exists(select from public.charter_catalog)
  then raise exception 'stale catalog or old monitor settings visible'; end if;
  if exists(select from public.radar_signals) then raise exception 'prior generation signals'; end if;
end $$;
rollback;

-- Queue reconciliation can be repeated and replaces stale combinations
-- without unique-key conflicts.
begin;
do $$
declare
  q uuid := gen_random_uuid();
  m uuid := '10000000-0000-0000-0000-000000000001';
  stamp timestamptz := '2027-01-01 10:00:00+00';
  batch jsonb;
  delay integer;
begin
  insert into public.monitor_scan_items(id,monitor_id,origin,destination,cabin,travel_date)
    values(q,m,'WAW','NRT','economy','2027-06-01');
  batch := jsonb_build_array(jsonb_build_object('id',q,'generation',0,'report','{}'::jsonb));
  perform public.finish_radar_task(batch,false,stamp);
  if (select next_scan_at from public.monitor_scan_items where id=q)<>stamp+interval '24 hours'
    then raise exception 'distant empty search'; end if;
  update public.monitor_scan_items set travel_date='2027-03-02' where id=q;
  perform public.finish_radar_task(batch,false,stamp);
  if (select next_scan_at from public.monitor_scan_items where id=q)<>stamp+interval '12 hours'
    then raise exception '60 days before departure'; end if;
  update public.monitor_scan_items set travel_date='2027-01-31' where id=q;
  perform public.finish_radar_task(batch,false,stamp);
  if (select next_scan_at from public.monitor_scan_items where id=q)<>stamp+interval '6 hours'
    then raise exception '30 days before departure'; end if;
  update public.monitor_scan_items set travel_date='2027-06-01' where id=q;
  foreach delay in array array[1,3,6,12,12] loop
    perform public.finish_radar_task(batch,true,stamp);
    if not exists(select from public.monitor_scan_items where id=q and last_report ? 'failed'
       and next_scan_at=stamp+make_interval(hours=>delay))
      then raise exception 'wrong delay %',delay; end if;
  end loop;
  perform public.finish_radar_task(jsonb_set(batch,'{0,report}','{"matched":2,"deal":1}'),false,stamp);
  if not exists(select from public.monitor_scan_items where id=q and not last_report ? 'streak'
     and next_scan_at=stamp+interval '3 hours') then raise exception 'deal should reset retry'; end if;
  perform public.finish_radar_task(jsonb_set(batch,'{0,report}','{"matched":1}'),false,stamp);
  if (select next_scan_at from public.monitor_scan_items where id=q)<>stamp+interval '6 hours'
    then raise exception 'ordinary fare'; end if;
  perform public.finish_radar_task(batch,true,stamp);
  if (select next_scan_at from public.monitor_scan_items where id=q)<>stamp+interval '1 hour'
    then raise exception 'backoff not reset'; end if;
end $$;
rollback;
select public.sync_monitor_scan_items(
  '10000000-0000-0000-0000-000000000001',
  jsonb_build_array(jsonb_build_object('origin','WAW','destination','NRT','travel_date',current_date+10,
                                      'return_date',null,'trip_type','one_way','cabin','economy'))
);
select public.sync_monitor_scan_items(
  '10000000-0000-0000-0000-000000000001',
  jsonb_build_array(jsonb_build_object('origin','WAW','destination','NRT','travel_date',current_date+10,
                                      'return_date',null,'trip_type','one_way','cabin','economy'))
);
do $$ begin
  if (select count(*) from public.monitor_scan_items
      where monitor_id = '10000000-0000-0000-0000-000000000001') <> 1 then
    raise exception 'atomic scan queue is not idempotent';
  end if;
end $$;

-- An old unrated result is disposable.
begin;
create or replace function auth.uid() returns uuid language sql stable as $$
  select '00000000-0000-0000-0000-000000000001'::uuid
$$;
do $$
declare u uuid := auth.uid(); m uuid := '10000000-0000-0000-0000-000000000001';
  f uuid := gen_random_uuid(); x uuid := gen_random_uuid(); r jsonb; q uuid;
begin
 select id into strict q from public.monitor_scan_items where monitor_id=m;
 if public.finish_radar_task(jsonb_build_array(jsonb_build_object('id',q,'generation',1,'report','{}'::jsonb)),false,now())<>0
 then raise exception 'old task overwrote edited monitor'; end if;
 perform public.finish_radar_task_and_check_pause(jsonb_build_array(jsonb_build_object('id',q,'generation',0,'report','{"budget":4,"lowest":2300}'::jsonb)),false,now());
 if (public.get_monitor_scan_progress(m)->>'budget')::int is distinct from 4
 then raise exception 'missing report'; end if;
 if (public.get_monitor_scan_progress(m)->>'lowest')::int is distinct from 2300
    or public.get_monitor_scan_progress(gen_random_uuid()) is not null
    or public.radar_source_metrics() is not null
    or has_function_privilege('authenticated','public.radar_priority_context()','execute')
    then raise exception 'incorrect diagnostics or privilege leak'; end if;
 update public.monitor_scan_items set last_scanned_at=now()-interval '25 hours' where id=q;
 if public.get_monitor_scan_progress(m)->>'lowest' is not null
    or (public.get_monitor_scan_progress(m)->>'budget')::int<>0 then raise exception 'stale diagnostics'; end if;
 update public.monitor_scan_items set last_report='{"failed":1}'::jsonb where id=q;
 if not exists(select from public.radar_priority_context() where monitor_id=m and jsonb_array_length(failed_keys)=1)
 then raise exception 'missing recovery key'; end if;
 update public.monitor_scan_items set queue_generation=1 where id=q;
 if exists(select from public.monitor_scan_items where id=q and last_report is not null)
 then raise exception 'old diagnostics after monitor edit'; end if;
 update public.monitor_scan_items set queue_generation=0 where id=q;
 insert into public.telegram_connections values (u,'test');
 insert into public.flight_offers(id,route,origin,destination,travel_date,cabin,price_pln)
 values (f,'WAW → AGA','WAW','AGA',current_date+10,'ECONOMY',1200);
 insert into public.user_matches(id,user_id,monitor_id,offer_id) values(x,u,m,f);
 if not public.radar_bookmark(x,true) then raise exception 'bookmark'; end if;
 if not exists(select from public.radar_offers(p_saved=>true,p_monitor=>m,p_day=>current_date+10) where bookmarked)
 or exists(select from public.radar_offers(p_monitor=>gen_random_uuid())) then raise exception 'filtered paging'; end if;
 if not exists(select from public.radar_overview() where cheapest=1200 and offers=1) then raise exception 'overview'; end if;
 update public.monitor_scan_items set destination='AGA',travel_date=current_date+10 where id=q;
 if public.radar_recheck(gen_random_uuid()) is distinct from 'missing' then raise exception 'missing match'; end if;
 if public.radar_recheck(x) is distinct from 'queued' then raise exception 'recheck not queued'; end if;
 if not exists(select from public.radar_route(m,'WAW','AGA',current_date+10) where priority)
 then raise exception 'targeted recheck'; end if;
 perform public.finish_radar_task(jsonb_build_array(jsonb_build_object('id',q,'generation',0,'report','{}'::jsonb)),false,now()+interval '1 second');
 if public.radar_recheck(x) is distinct from 'cooldown' then raise exception 'recheck cooldown'; end if;
 update public.flight_offers set duration_minutes=1200 where id=f;
 insert into public.flight_offers(id,route,origin,destination,travel_date,cabin,price_pln,duration_minutes)
 values(u,'WAW → AGA','WAW','AGA',current_date+11,'ECONOMY',1300,600);
 insert into public.user_matches(id,user_id,monitor_id,offer_id) values(u,u,m,u);
 if (select offer_id from public.radar_offers(p_limit=>1,p_sort=>'price')) is distinct from f
 or (select offer_id from public.radar_offers(p_limit=>1,p_sort=>'fastest')) is distinct from u
 or (select offer_id from public.radar_offers(p_limit=>1,p_sort=>'value')) is distinct from u
 then raise exception 'sort before pagination'; end if;
 delete from public.user_matches where id=u;
 delete from public.flight_offers where id=u;
 update public.monitors set next_scan_at=now() where id=m;
 if public.consume_radar_tick(gen_random_uuid()) is not null then raise exception 'invalid timer'; end if;
 update radar_private.timer set ticket=u,tick=now()-interval '4 minutes' where singleton;
 if public.consume_radar_tick(u) is not null then raise exception 'expired timer accepted'; end if;
 update radar_private.timer set ticket=u,tick=now() where singleton;
 if public.consume_radar_tick(u) is distinct from 'scan' or public.consume_radar_tick(u) is not null then raise exception 'timer replay'; end if;
 update public.profiles set role='admin' where id=u;
 if public.radar_admin()->'rows' is null then raise exception 'admin'; end if;
 insert into public.radar_search_budget(taken_at) values(now()),(now()-interval '5 days');
 insert into public.radar_batches(slot,stats) values(1,'{"aviasales_signals":2,"requests":1,"verified":1}');
 r:=public.radar_source_metrics();
 if (r->>'reserved_day')::int is distinct from 1 or (r->>'reserved_month')::int is distinct from 2
    or (r#>>'{totals,avia_signals}')::int is distinct from 2 then raise exception 'wrong source metrics'; end if;
 update public.profiles set role='user' where id=u;
 insert into public.telegram_outbox(user_id,monitor_id,match_id,chat_id,generation,price_pln)
 values(u,m,x,'test',0,1200),(u,m,x,'test',1,1200),(u,m,x,'test',0,900);
 update public.telegram_outbox set available_at=now()-interval '16 minutes' where match_id=x;
 update radar_private.timer set ticket=u,tick=now() where singleton;
 if public.consume_radar_tick(u) is distinct from 'delivery' then raise exception 'missed delivery'; end if;
 update radar_private.timer set ticket=u,tick=now() where singleton;
 if public.consume_radar_tick(u) is distinct from 'idle' then raise exception 'timer ignored cooldown'; end if;
 execute 'create or replace function auth.uid() returns uuid language sql stable as $uid$ select null::uuid $uid$';
 if (select count(*) from public.claim_telegram_outbox())<>1 then raise exception 'invalid service delivery gate'; end if;
 update public.telegram_outbox set sent_at=now(),updated_at=now()-interval '16 minutes' where status='sending';
 if exists(select from public.claim_telegram_outbox()) then raise exception 'sent alert replayed'; end if;
 execute format('create or replace function auth.uid() returns uuid language sql stable as $uid$ select %L::uuid $uid$',u);
 if (select count(*) from public.telegram_outbox where dedupe_key like 'obsolete:%')<>2
 then raise exception 'obsolete notices still block fresh alerts'; end if;
 if not exists(select from public.radar_delivery(array[x]) where state='sent' and price=1200)
 then raise exception 'missing receipt'; end if;
 update public.flight_offers set last_seen_at=now()-interval '25 hours' where id=f;
 if exists(select from public.get_my_offer_matches()) or not exists(select from public.get_my_offer_matches(p_freshness=>'stale'))
 then raise exception 'stale price classification failed'; end if;
 r=jsonb_build_object('kind','direct','price',200,'leg',jsonb_build_object('depart_at',now()+interval '1 day'));
 insert into public.monitor_charters values(m,0,now(),false,jsonb_build_array(r));
 if public.claim_radar_notice(u,'admin',null,null,null) is not null or
    public.claim_radar_notice(u,'charter',m,1,r) is not null then raise exception 'notice leakage'; end if;
 if public.claim_radar_notice(u,'charter',m,0,r) is null then raise exception 'missing notice'; end if;
 if public.claim_radar_notice(u,'charter',m,0,r) is not null then raise exception 'duplicate notice'; end if;
 if has_table_privilege('authenticated','public.radar_receipts','select') then raise exception 'public receipts'; end if;
end $$;
rollback;

-- An old unrated result is disposable.
insert into public.flight_offers(id, route, origin, destination, travel_date, cabin, airline, price_pln, duration_minutes, last_seen_at)
values ('20000000-0000-0000-0000-000000000001', 'WAW → NRT', 'WAW', 'NRT', current_date - 20, 'ECONOMY', 'CA', 4500, 1140, now() - interval '50 days');
insert into public.user_matches(id, user_id, monitor_id, offer_id)
values ('30000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000001', '10000000-0000-0000-0000-000000000001', '20000000-0000-0000-0000-000000000001');

-- A reaction creates a profile signal and protects the detailed old match.
insert into public.flight_offers(id, route, origin, destination, travel_date, cabin, airline, price_pln, duration_minutes, last_seen_at)
values ('20000000-0000-0000-0000-000000000002', 'WAW → NRT', 'WAW', 'NRT', current_date - 20, 'ECONOMY', 'CA', 4500, 1140, now() - interval '50 days');
insert into public.user_matches(id, user_id, monitor_id, offer_id)
values ('30000000-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000001', '10000000-0000-0000-0000-000000000001', '20000000-0000-0000-0000-000000000002');
insert into public.feedback(user_id, match_id, verdict)
values ('00000000-0000-0000-0000-000000000001', '30000000-0000-0000-0000-000000000002', 'badairline');

-- Changing a verdict reverses the old contribution instead of double-counting it.
do $$ begin
  if (select score from public.user_preference_signals
      where user_id = '00000000-0000-0000-0000-000000000001'
        and dimension = 'airline' and value = 'CA' and cabin = 'ECONOMY') <> -3 then
    raise exception 'bad-airline reaction was not aggregated';
  end if;
end $$;

-- Simulate six older negative reactions whose detailed rows were already
-- cleaned. Replacing the seventh reaction with "buy" must leave -17, not -16.
update public.user_preference_signals
set positive_count = 0, negative_count = 7, score = -20
where user_id = '00000000-0000-0000-0000-000000000001'
  and dimension = 'airline' and value = 'CA' and cabin = 'ECONOMY';

update public.feedback set verdict = 'buy'
where user_id = '00000000-0000-0000-0000-000000000001'
  and match_id = '30000000-0000-0000-0000-000000000002';

do $$ begin
  if (select score from public.user_preference_signals
      where user_id = '00000000-0000-0000-0000-000000000001'
        and dimension = 'airline' and value = 'CA' and cabin = 'ECONOMY') <> -17 then
    raise exception 'verdict replacement drifted after score saturation';
  end if;
end $$;

-- Retention removes all old details, including source feedback, but not learning.
select public.cleanup_retention();

do $$ begin
  if exists (select 1 from public.user_matches where id in (
      '30000000-0000-0000-0000-000000000001',
      '30000000-0000-0000-0000-000000000002'
  )) then
    raise exception 'old detailed matches were not removed';
  end if;
  if exists (select 1 from public.flight_offers where id in (
      '20000000-0000-0000-0000-000000000001',
      '20000000-0000-0000-0000-000000000002'
  )) then
    raise exception 'orphaned old offers were not removed';
  end if;
  if exists (select 1 from public.feedback where match_id = '30000000-0000-0000-0000-000000000002') then
    raise exception 'old source feedback was not removed';
  end if;
  if not exists (select 1 from public.user_preference_signals
                 where user_id = '00000000-0000-0000-0000-000000000001'
                   and dimension = 'airline' and value = 'CA' and score = -17) then
    raise exception 'learning was lost during retention cleanup';
  end if;
end $$;

-- Removing the monitor cannot remove a profile-level preference.
delete from public.monitors where id = '10000000-0000-0000-0000-000000000001';

do $$ begin
  if not exists (select 1 from public.user_preference_signals
                 where user_id = '00000000-0000-0000-0000-000000000001'
                   and dimension = 'airline' and value = 'CA' and score = -17) then
    raise exception 'learned preference was lost with the monitor';
  end if;
end $$;

\ir ../supabase/migrations/20261220000200_active_queue_metrics.sql

-- Only current active monitors contribute to live and snapshot statistics.
-- Two people sharing a search need one query, but two queue records.
begin;
update public.monitors set status='paused';
create or replace function auth.uid() returns uuid language sql stable as $$
  select 'd1000000-0000-0000-0000-000000000001'::uuid
$$;
insert into public.profiles(id,status,role) values(auth.uid(),'active','admin');
do $$
declare u uuid; m uuid; stats jsonb; summary jsonb;
begin
  for i in 1..5 loop
    u:=gen_random_uuid(); m:=gen_random_uuid();
    insert into public.profiles(id,status) values(u,case when i=3 then 'suspended' else 'active' end);
    insert into public.monitors(id,user_id,status,expires_at,queue_generation) values(
      m,u,case when i=4 then 'paused' else 'active' end,
      case when i=5 then current_date-1 else current_date+3 end,1);
    insert into public.monitor_scan_items(monitor_id,origin,destination,travel_date,cabin,queue_generation,next_scan_at)
      values(m,'WAW','BKK',current_date+1,'economy',1,now()),
            (m,'WAW','HKT',current_date+1,'economy',0,now()),
            (m,'WAW','BKK',current_date+2,'economy',1,now()+interval '1 hour');
  end loop;
  stats:=public.radar_admin(); summary:=public.scan_queue_summary();
  if jsonb_array_length(stats->'rows') is distinct from 2 or (stats->>'due_unique')::int is distinct from 1
    or (select sum((j->>'due')::int) from jsonb_array_elements(stats->'rows') j) is distinct from 2
    or summary is distinct from '{"due_item_count":2,"total_queue_count":4}'::jsonb then
    raise exception 'admin count mismatch: % / %',stats,summary;
  end if;
end $$;
rollback;

-- A suspended account may still own an active monitor. Upgrading must not
-- erase its filters or let a subsequent status-only change bypass the cap.
\ir ../supabase/migrations/20260803000300_valid_round_trip_pair_limit.sql
\ir ../supabase/migrations/20260806000200_allow_round_trip_validator_trigger.sql
insert into public.profiles(id,status) values ('b1000000-0000-0000-0000-000000000001','suspended');
insert into public.monitors(id,user_id,filters) values (
  'b2000000-0000-0000-0000-000000000001','b1000000-0000-0000-0000-000000000001',
  '{"origins":["WAW","KTW","ORY","CDG"],"destinations":["FDF"],"trip_type":"round_trip",
    "from":"2030-03-01","to":"2030-03-14","return_from":"2030-04-01","return_to":"2030-04-14",
    "cabins":["ECONOMY","PREMIUM_ECONOMY","FIRST"],"budget_pln":4000}');
\ir ../supabase/migrations/20261220000100_monitor_combination_limit.sql
do $$
declare
  mid uuid := 'b2000000-0000-0000-0000-000000000001';
  prefs jsonb;
begin
  select filters into strict prefs from public.monitors where id=mid and status='paused';
  if jsonb_array_length(prefs->'origins') <> 4 then raise exception 'filters changed'; end if;
  update public.profiles set status='active' where id='b1000000-0000-0000-0000-000000000001';
  begin
    update public.monitors set status='active' where id=mid;
    raise exception 'oversized monitor resumed';
  exception when raise_exception then
    if sqlerrm not like 'Monitor ma 2352 kombinacji%' then raise; end if;
  end;
  -- 14 x 14 = 196, then 10 x 10 x 2 = 200.
  prefs := prefs || '{"origins":["WAW"],"cabins":["ECONOMY"]}'::jsonb;
  update public.monitors set filters=prefs where id=mid;
  update public.monitors set status='active' where id=mid;
  update public.monitors set filters=prefs ||
    '{"to":"2030-03-10","return_to":"2030-04-10","cabins":["ECONOMY","FIRST"]}'::jsonb where id=mid;
  -- 7 x 10 minus three invalid pairs, across three cabins = 201.
  begin
    update public.monitors set filters=prefs ||
      '{"to":"2030-03-07","return_from":"2030-03-06","return_to":"2030-03-15",
        "cabins":["ECONOMY","FIRST","BUSINESS"]}'::jsonb where id=mid;
    raise exception 'oversized edit accepted';
  exception when raise_exception then
    if sqlerrm not like 'Monitor ma 201 kombinacji%' then raise; end if;
  end;
  begin
    perform public.sync_monitor_scan_items(mid,(select jsonb_agg(i) from generate_series(1,201) i));
    raise exception 'oversized queue accepted';
  exception when raise_exception then
    if sqlerrm not like 'Kolejka monitora przekracza limit 200%' then raise; end if;
  end;
end $$;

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

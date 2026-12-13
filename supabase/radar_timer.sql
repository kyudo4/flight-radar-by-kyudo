-- Installed by the deployment job with the local project reference.
create extension if not exists pg_cron;
create extension if not exists pg_net with schema extensions;
create or replace function radar_private.wake_radar()
returns void language plpgsql security definer set search_path=pg_catalog as $$
declare
  nonce uuid := gen_random_uuid();
  previous radar_private.timer;
  response_code int;
  next_request bigint;
begin
  select * into previous from radar_private.timer where singleton for update;
  if previous.request_id is not null then
    select status_code into response_code from net._http_response where id=previous.request_id;
    -- HTTP acceptance does not prove that the queued workflow actually started.
    -- Release a failed reservation at the next tick, not after 90 minutes.
    if previous.outcome='scan' and not exists (
      select from public.scan_runs where started_at>=previous.dispatched
      and sources->>'watchdog'='true'
    ) then
      update radar_private.timer set dispatched=null where singleton;
    elsif previous.outcome='delivery' and response_code is distinct from 204 then
      update radar_private.timer set delivery=null where singleton;
    end if;
  end if;
  update public.monitors set status='expired'
    where status in ('active','paused') and expires_at<(now() at time zone 'Europe/Warsaw')::date;
  next_request := net.http_post(
    url:='https://__PROJECT_REF__.supabase.co/functions/v1/radar-clock',
    headers:='{"Content-Type":"application/json"}'::jsonb,
    body:=jsonb_build_object('ticket',nonce),timeout_milliseconds:=25000);
  update radar_private.timer set ticket=nonce,tick=now(),outcome='waiting',request_id=next_request,
    last_http=case when previous.outcome='scan' then response_code else last_http end
    where singleton;
end $$;
revoke all on function radar_private.wake_radar() from public,anon,authenticated;
-- Reuse the same named job. At :11 and :41 the database can dispatch
-- before the :17 and :47 GitHub triggers, within the shared 10-minute lease.
do $$
declare
  cadence constant text := '11,26,41,56 * * * *';
  action_sql constant text := 'select radar_private.wake_radar()';
  heartbeat_id bigint;
begin
  heartbeat_id := cron.schedule('flight-radar-heartbeat',cadence,action_sql);
  if not exists (
    select from cron.job where jobid=heartbeat_id and active
      and schedule=cadence and command=action_sql
  ) then
    raise exception 'Flight Radar server heartbeat not active';
  end if;
end $$;

-- Installed by the deployment job with the local project reference.
create extension if not exists pg_cron;
create extension if not exists pg_net with schema extensions;
create or replace function radar_private.wake_radar()
returns void language plpgsql security definer set search_path=pg_catalog as $$
declare nonce uuid := gen_random_uuid();
begin
  update public.monitors set status='expired'
    where status in ('active','paused') and expires_at<(now() at time zone 'Europe/Warsaw')::date;
  update radar_private.timer set ticket=nonce,tick=now() where singleton;
  perform net.http_post(
    url:='https://__PROJECT_REF__.supabase.co/functions/v1/radar-clock',
    headers:='{"Content-Type":"application/json"}'::jsonb,
    body:=jsonb_build_object('ticket',nonce),timeout_milliseconds:=25000);
end $$;
revoke all on function radar_private.wake_radar() from public,anon,authenticated;
select cron.schedule('flight-radar-heartbeat','8,23,38,53 * * * *','select radar_private.wake_radar()');

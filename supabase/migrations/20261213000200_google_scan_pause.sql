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
-- Check for a concurrent block while saving progress, without another HTTP call.
create or replace function public.finish_radar_task_and_check_pause(p_items jsonb, p_failed boolean, p_at timestamptz)
returns timestamptz language plpgsql security invoker set search_path = public as $$
begin
  perform public.finish_radar_task(p_items,p_failed,p_at);
  return public.google_scan_pause_until();
end $$;
revoke all on function public.finish_radar_task_and_check_pause(jsonb,boolean,timestamptz) from public,anon,authenticated;
grant execute on function public.finish_radar_task_and_check_pause(jsonb,boolean,timestamptz) to service_role;
notify pgrst, 'reload schema';

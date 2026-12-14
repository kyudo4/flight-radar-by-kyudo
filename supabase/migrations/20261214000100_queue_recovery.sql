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
          and q.travel_date > (p_at at time zone 'Europe/Warsaw')::date + 60 then interval '12 hours'
        else interval '6 hours' end
  from jsonb_to_recordset(p_items) as t(id uuid, generation bigint, report jsonb), public.monitors m
  where q.id=t.id and m.id=q.monitor_id and m.status='active'
    and q.queue_generation=t.generation and m.queue_generation=t.generation;
  get diagnostics n = row_count;
  return n;
end $$;
revoke all on function public.finish_radar_task(jsonb,boolean,timestamptz) from public, anon, authenticated;
grant execute on function public.finish_radar_task(jsonb,boolean,timestamptz) to service_role;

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
          and q.next_scan_at<=now() and (m.expires_at is null or m.expires_at>=current_date)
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
          and q.queue_generation=m.queue_generation and q.next_scan_at<=now()) as due,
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
      order by m.user_id,m.name
    ) rowdata)
  );
end $$;
revoke all on function public.radar_admin() from public,anon;
grant execute on function public.radar_admin() to authenticated;
notify pgrst, 'reload schema';

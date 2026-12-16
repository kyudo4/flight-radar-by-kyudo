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

-- Supabase enforces safe updates for API calls, including SECURITY DEFINER RPCs.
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
    update radar_private.timer set dispatched=now(),outcome='scan' where singleton;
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

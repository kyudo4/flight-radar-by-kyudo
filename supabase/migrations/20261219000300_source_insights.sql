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

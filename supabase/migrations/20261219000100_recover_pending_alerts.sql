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

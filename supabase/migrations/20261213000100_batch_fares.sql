-- Write a bounded set of filtered Google results for ONE source query.
-- No user-specific matches, notifications or ratings are shared.
create or replace function public.save_radar_fares(p_fares jsonb)
returns setof public.flight_offers
language plpgsql security invoker set search_path=public as $$
begin
  if jsonb_typeof(p_fares) is distinct from 'array' or jsonb_array_length(p_fares) not between 1 and 50 then
    raise exception 'Expected 1 to 50 fares';
  end if;
  return query
  with saved as (
    insert into public.flight_offers(
      fingerprint,source,route,origin,destination,travel_date,return_date,trip_type,
      cabin,airline,airline_name,price_pln,duration_minutes,stops,departure,aircraft,
      tags,verification_status,verification_note,link,last_seen_at,raw
    )
    select f.fingerprint,f.source,f.route,f.origin,f.destination,f.travel_date,f.return_date,f.trip_type,
      f.cabin,f.airline,f.airline_name,f.price_pln,f.duration_minutes,f.stops,f.departure,f.aircraft,
      f.tags,f.verification_status,f.verification_note,f.link,f.last_seen_at,f.raw
    from jsonb_populate_recordset(null::public.flight_offers,p_fares) f
    order by f.fingerprint
    on conflict(fingerprint) do update set
      source=excluded.source,route=excluded.route,origin=excluded.origin,destination=excluded.destination,
      travel_date=excluded.travel_date,return_date=excluded.return_date,trip_type=excluded.trip_type,
      cabin=excluded.cabin,airline=excluded.airline,airline_name=excluded.airline_name,
      price_pln=excluded.price_pln,duration_minutes=excluded.duration_minutes,stops=excluded.stops,
      departure=excluded.departure,aircraft=excluded.aircraft,tags=excluded.tags,
      verification_status=excluded.verification_status,verification_note=excluded.verification_note,
      link=excluded.link,last_seen_at=excluded.last_seen_at,raw=excluded.raw
    returning *
  ), history as (
    insert into public.offer_price_history(offer_id,price_pln)
    select s.id,s.price_pln from saved s
    where s.price_pln>0 and s.price_pln is distinct from (
      select h.price_pln from public.offer_price_history h where h.offer_id=s.id
      order by h.observed_at desc,h.id desc limit 1
    )
  )
  select * from saved;
end $$;
revoke all on function public.save_radar_fares(jsonb) from public,anon,authenticated;
grant execute on function public.save_radar_fares(jsonb) to service_role;
notify pgrst,'reload schema';

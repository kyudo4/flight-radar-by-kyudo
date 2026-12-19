-- Apply the same exclusions to shared fares and Telegram as to the initial scan.
create or replace function public.offer_matches_monitor_filters(
  p_offer_id uuid,
  p_filters jsonb
)
returns boolean
language sql
stable
security definer
set search_path = public
as $$
  select exists (
    select 1
    from public.flight_offers offer
    cross join lateral (select coalesce(offer.raw ->> 'outbound_duration_h',
                                         case when offer.duration_minutes is not null
                                              then (offer.duration_minutes::numeric / 60)::text end) as outbound_duration,
                               coalesce(offer.raw ->> 'return_duration_h', '') as return_duration,
                               coalesce(offer.raw ->> 'outbound_stops', offer.stops::text) as outbound_stops,
                               coalesce(offer.raw ->> 'return_stops', '') as return_stops) legs
    where offer.id = p_offer_id
      and offer.origin in (
        select value from jsonb_array_elements_text(coalesce(p_filters -> 'origins', '[]'::jsonb)) as origins(value)
      )
      and offer.destination in (
        select value from jsonb_array_elements_text(coalesce(p_filters -> 'destinations', '[]'::jsonb)) as destinations(value)
      )
      and offer.travel_date >= nullif(p_filters ->> 'from', '')::date
      and offer.travel_date <= nullif(p_filters ->> 'to', '')::date
      and offer.trip_type = coalesce(nullif(p_filters ->> 'trip_type', ''), 'one_way')
      and (
        offer.trip_type = 'one_way'
        or (
          offer.return_date is not null
          and offer.return_date >= nullif(p_filters ->> 'return_from', '')::date
          and offer.return_date <= nullif(p_filters ->> 'return_to', '')::date
        )
      )
      and upper(offer.cabin) in (
        select upper(value)
        from jsonb_array_elements_text(
          case when jsonb_typeof(p_filters -> 'cabins') = 'array'
               then p_filters -> 'cabins'
               else jsonb_build_array(p_filters ->> 'cabin') end
        ) as cabins(value)
      )
      and offer.price_pln > 0
      and offer.price_pln <= coalesce((p_filters ->> 'budget_pln')::numeric, 0)
      and (nullif(trim(p_filters ->> 'max_duration_h'), '') is null
        or (legs.outbound_duration <> '' and legs.outbound_duration::numeric <= nullif(trim(p_filters ->> 'max_duration_h'), '')::numeric)
        and (offer.trip_type = 'one_way' or (legs.return_duration <> '' and legs.return_duration::numeric <= nullif(trim(p_filters ->> 'max_duration_h'), '')::numeric)))
      and (nullif(trim(p_filters ->> 'max_stops'), '') is null
        or (legs.outbound_stops <> '' and legs.outbound_stops::integer <= coalesce((p_filters ->> 'max_stops')::integer, 2))
        and (offer.trip_type = 'one_way' or (legs.return_stops <> '' and legs.return_stops::integer <= coalesce((p_filters ->> 'max_stops')::integer, 2))))
      and (coalesce((p_filters ->> 'direct_only')::boolean, false) is false
        or (legs.outbound_stops = '0' and (offer.trip_type = 'one_way' or legs.return_stops = '0')))
      and not exists (
        select 1
        from jsonb_array_elements_text(coalesce(p_filters -> 'excluded_airlines', '[]'::jsonb)) as excluded(value)
        where nullif(trim(excluded.value), '') is not null
          and (
            strpos(lower(coalesce(offer.airline_name, '')),lower(trim(excluded.value))) > 0
            or lower(coalesce(offer.airline, '')) = lower(trim(excluded.value))
            or exists (
              select from jsonb_array_elements_text(
                case when jsonb_typeof(offer.raw->'carrier_codes')='array'
                     then offer.raw->'carrier_codes' else '[]'::jsonb end
              ) as segment(code)
              where lower(trim(segment.code)) = lower(trim(excluded.value))
            )
          )
      )
  );
$$;
revoke all on function public.offer_matches_monitor_filters(uuid,jsonb) from public,anon,authenticated;
notify pgrst,'reload schema';

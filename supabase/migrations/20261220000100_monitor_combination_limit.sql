-- Apply the same per-monitor cap on edits, reactivation and queue sync.
begin;
lock table public.monitors in share row exclusive mode;

create or replace function public.validate_monitor_filters()
returns trigger language plpgsql set search_path = public as $$
declare
  from_date date;
  to_date date;
  return_from_date date;
  return_to_date date;
  trip text;
  origin_count integer;
  destination_count integer;
  budget numeric;
  duration numeric;
  duration_raw text;
  stops integer;
  min_stars integer;
  drop_percent numeric;
  cabin_count integer;
  combination_count bigint;
begin
  if length(trim(coalesce(new.name, ''))) < 1 or length(new.name) > 120 then
    raise exception 'Nazwa monitora musi mieć od 1 do 120 znaków';
  end if;
  if jsonb_typeof(coalesce(new.filters -> 'origins', 'null'::jsonb)) <> 'array'
     or jsonb_typeof(coalesce(new.filters -> 'destinations', 'null'::jsonb)) <> 'array' then
    raise exception 'Lotniska muszą być zapisane jako listy';
  end if;
  from_date := nullif(new.filters ->> 'from', '')::date;
  to_date := (new.filters ->> 'to')::date;
  return_from_date := nullif(new.filters ->> 'return_from', '')::date;
  return_to_date := nullif(new.filters ->> 'return_to', '')::date;
  trip := coalesce(nullif(new.filters ->> 'trip_type', ''), 'one_way');
  origin_count := jsonb_array_length(coalesce(new.filters -> 'origins', '[]'::jsonb));
  destination_count := jsonb_array_length(coalesce(new.filters -> 'destinations', '[]'::jsonb));
  budget := coalesce((new.filters ->> 'budget_pln')::numeric, 0);
  duration_raw := nullif(trim(new.filters ->> 'max_duration_h'), '');
  duration := case when duration_raw is null then null else duration_raw::numeric end;
  stops := coalesce((new.filters ->> 'max_stops')::integer, 2);
  if origin_count < 1 or origin_count > 5 or destination_count < 1 or destination_count > 5 then
    raise exception 'Monitor może zawierać maksymalnie 5 lotnisk wylotu i 5 celów';
  end if;
  if exists (
    select 1 from jsonb_array_elements_text(new.filters -> 'origins') as x(value)
    where x.value !~ '^[A-Z]{3}$'
  ) or exists (
    select 1 from jsonb_array_elements_text(new.filters -> 'destinations') as x(value)
    where x.value !~ '^[A-Z]{3}$'
  ) then
    raise exception 'Kod lotniska musi mieć dokładnie trzy wielkie litery';
  end if;
  if from_date is null or to_date is null or to_date < from_date or to_date - from_date > 31 then
    raise exception 'Zakres dat monitora może mieć maksymalnie 32 dni';
  end if;
  if trip not in ('one_way', 'round_trip') then
    raise exception 'Nieprawidłowy typ podróży';
  end if;
  if trip = 'round_trip' and (return_from_date is null or return_to_date is null or return_to_date < return_from_date or return_to_date - return_from_date > 31) then
    raise exception 'Zakres dat powrotu może mieć maksymalnie 32 dni';
  end if;
  if trip = 'round_trip' and return_to_date <= from_date then
    raise exception 'Zakres dat powrotu nie tworzy żadnej prawidłowej pary z wylotem';
  end if;
  cabin_count := case when new.filters ? 'cabins' then jsonb_array_length(new.filters -> 'cabins') else 1 end;
  combination_count := origin_count * destination_count * (to_date - from_date + 1) * cabin_count;
  if trip = 'round_trip' then
    combination_count := origin_count * destination_count * cabin_count
      * public.valid_round_trip_pair_count(from_date, to_date, return_from_date, return_to_date);
  end if;
  if combination_count > 200 then
    raise exception 'Monitor ma % kombinacji (maksymalnie 200). Zawęź daty, lotniska lub klasy.', combination_count;
  end if;
  if budget <= 0 or budget > 1000000 or (duration is not null and duration <= 0) or stops < 0 or stops > 9 then
    raise exception 'Nieprawidłowy limit czasu lub przesiadek';
  end if;
  if new.filters ? 'cabins' then
    if jsonb_typeof(new.filters -> 'cabins') <> 'array'
       or jsonb_array_length(new.filters -> 'cabins') < 1
       or jsonb_array_length(new.filters -> 'cabins') > 4
       or exists (
         select 1 from jsonb_array_elements_text(new.filters -> 'cabins') as x(value)
         where x.value not in ('BUSINESS', 'FIRST', 'PREMIUM_ECONOMY', 'ECONOMY')
       ) then
      raise exception 'Monitor musi mieć od 1 do 4 prawidłowych klas lotu';
    end if;
  elsif coalesce(new.filters ->> 'cabin', '') not in ('BUSINESS', 'FIRST', 'PREMIUM_ECONOMY', 'ECONOMY') then
    raise exception 'Nieprawidłowa klasa lotu';
  end if;
  min_stars := coalesce((new.telegram_rules ->> 'min_stars')::integer, 4);
  drop_percent := coalesce((new.telegram_rules ->> 'drop_percent')::numeric, 10);
  if min_stars < 3 or min_stars > 5 or drop_percent < 1 or drop_percent > 50 then
    raise exception 'Nieprawidłowe zasady alertów Telegram';
  end if;
  return new;
end;
$$;

drop trigger if exists validate_monitor_filters on public.monitors;
create trigger validate_monitor_filters
  before insert or update of name, filters, telegram_rules on public.monitors
  for each row execute procedure public.validate_monitor_filters();

drop trigger if exists validate_monitor_resume on public.monitors;
create trigger validate_monitor_resume
  before update of status on public.monitors
  for each row when (new.status = 'active' and old.status is distinct from new.status)
  execute procedure public.validate_monitor_filters();

create or replace function public.sync_monitor_scan_items(
  p_monitor_id uuid,
  p_items jsonb
)
returns jsonb language plpgsql security definer set search_path = public as $$
declare
  desired_count integer;
  queue_count integer;
  current_generation bigint;
begin
  if jsonb_typeof(coalesce(p_items, 'null'::jsonb)) <> 'array' then
    raise exception 'Pozycje kolejki muszą być tablicą JSON';
  end if;
  desired_count := jsonb_array_length(p_items);
  if desired_count > 200 then
    raise exception 'Kolejka monitora przekracza limit 200 kombinacji';
  end if;
  select queue_generation into current_generation
  from public.monitors
  where id = p_monitor_id;
  if not found then
    raise exception 'Monitor nie istnieje';
  end if;
  if exists (
    select 1
    from jsonb_to_recordset(p_items) as candidate(
      origin text, destination text, travel_date date, return_date date,
      trip_type text, cabin text
    )
    where candidate.origin is null or candidate.origin !~ '^[A-Za-z]{3}$'
      or candidate.destination is null or candidate.destination !~ '^[A-Za-z]{3}$'
      or candidate.travel_date is null
      or candidate.trip_type is null or candidate.trip_type not in ('one_way', 'round_trip')
      or candidate.cabin is null or lower(replace(candidate.cabin, '_', '-')) not in ('economy', 'premium-economy', 'business', 'first')
      or (candidate.trip_type = 'one_way' and candidate.return_date is not null)
      or (candidate.trip_type = 'round_trip' and (candidate.return_date is null or candidate.return_date <= candidate.travel_date))
  ) then
    raise exception 'Kolejka zawiera nieprawidłową kombinację lotu';
  end if;
  perform pg_advisory_xact_lock(47012, hashtext(p_monitor_id::text));
  delete from public.monitor_scan_items current_item
  where current_item.monitor_id = p_monitor_id
    and not exists (
      select 1 from jsonb_to_recordset(p_items) as desired(
        origin text, destination text, travel_date date, return_date date,
        trip_type text, cabin text
      )
      where upper(trim(desired.origin)) = current_item.origin
        and upper(trim(desired.destination)) = current_item.destination
        and desired.travel_date = current_item.travel_date
        and desired.return_date is not distinct from current_item.return_date
        and desired.trip_type = current_item.trip_type
        and lower(replace(desired.cabin, '_', '-')) = current_item.cabin
    );
  insert into public.monitor_scan_items(
    monitor_id, origin, destination, travel_date, return_date, trip_type, cabin,
    queue_generation, last_scanned_at, next_scan_at
  )
  select p_monitor_id, upper(trim(desired.origin)), upper(trim(desired.destination)),
    desired.travel_date, desired.return_date, desired.trip_type,
    lower(replace(desired.cabin, '_', '-')), current_generation, null, now()
  from jsonb_to_recordset(p_items) as desired(
    origin text, destination text, travel_date date, return_date date,
    trip_type text, cabin text
  )
  on conflict do nothing;
  update public.monitor_scan_items
  set queue_generation = current_generation,
      last_scanned_at = null,
      next_scan_at = now()
  where monitor_id = p_monitor_id
    and queue_generation is distinct from current_generation;
  select count(*) into queue_count from public.monitor_scan_items where monitor_id = p_monitor_id;
  if queue_count <> desired_count then
    raise exception 'Niepełna kolejka monitora: oczekiwano %, zapisano %', desired_count, queue_count;
  end if;
  return jsonb_build_object('desired_count', desired_count, 'queue_count', queue_count, 'queue_generation', current_generation);
end;
$$;

revoke all on function public.sync_monitor_scan_items(uuid, jsonb) from public, anon, authenticated;
grant execute on function public.sync_monitor_scan_items(uuid, jsonb) to service_role;

-- Include suspended owners. Preserve all criteria, generations, queue history
-- and matches. An edit within the limit followed by a resume is sufficient.
update public.monitors
set status = 'paused'
where status = 'active'
  and jsonb_array_length(filters->'origins') * jsonb_array_length(filters->'destinations')
      * coalesce(jsonb_array_length(filters->'cabins'), 1)
      * case when filters->>'trip_type' = 'round_trip'
        then public.valid_round_trip_pair_count(
          (filters->>'from')::date, (filters->>'to')::date,
          (filters->>'return_from')::date, (filters->>'return_to')::date)
        else (filters->>'to')::date - (filters->>'from')::date + 1
        end > 200;

commit;

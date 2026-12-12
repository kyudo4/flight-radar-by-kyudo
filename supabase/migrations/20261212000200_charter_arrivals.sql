-- Keep the existing outbound catalogue and its RLS. Arrivals have separate
-- per-airport timestamps: rotating the boards must not extend old prices.
alter table public.charter_catalog add column if not exists arrivals jsonb
  not null default '[]'::jsonb check (jsonb_typeof(arrivals) = 'array');

-- Keep only the latest public board and one private batch per monitor.
create table if not exists public.charter_catalog (
  id smallint primary key check (id = 1),
  checked_at timestamptz not null,
  destinations jsonb not null check (jsonb_typeof(destinations) = 'array')
);
create table if not exists public.monitor_charters (
  monitor_id uuid primary key references public.monitors(id) on delete cascade,
  generation bigint not null,
  checked_at timestamptz not null,
  partial boolean not null,
  items jsonb not null check (jsonb_typeof(items) = 'array')
);
alter table public.charter_catalog enable row level security;
alter table public.monitor_charters enable row level security;
revoke all on public.charter_catalog, public.monitor_charters from public, anon, authenticated;
grant select on public.charter_catalog, public.monitor_charters to authenticated;
grant select, insert, update on public.charter_catalog, public.monitor_charters to service_role;
drop policy if exists charter_catalog_active_read on public.charter_catalog;
create policy charter_catalog_active_read on public.charter_catalog for select to authenticated using (
  public.is_active_user((select auth.uid())) and checked_at > now() - interval '12 hours');
drop policy if exists monitor_charters_owner_read on public.monitor_charters;
create policy monitor_charters_owner_read on public.monitor_charters for select to authenticated using (
       checked_at > now() - interval '12 hours' and public.is_active_user((select auth.uid()))
       and exists (select 1 from public.monitors m where m.id = monitor_id
                   and m.user_id = (select auth.uid()) and m.status = 'active'
                   and m.queue_generation = generation));

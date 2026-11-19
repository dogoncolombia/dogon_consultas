-- Ejecutar en el SQL Editor del proyecto Supabase de Dogon.
-- Aplica solo la estructura de las consultas gratuitas en una base existente.

begin;
set local lock_timeout = '10s';

create table if not exists public.free_report_requests (
    id uuid primary key,
    browser_id uuid not null,
    full_name text not null check (char_length(full_name) between 2 and 120),
    document_number text not null check (document_number ~ '^[0-9]{5,20}$'),
    phone text not null check (phone ~ '^573[0-9]{9}$'),
    email text not null check (char_length(email) between 3 and 254),
    photo_front bytea check (octet_length(photo_front) between 1 and 2097152),
    photo_back bytea check (octet_length(photo_back) between 1 and 2097152),
    consent_version smallint not null,
    receipt_status text not null default 'sin_confirmar'
        check (receipt_status in ('sin_confirmar', 'aceptado', 'fallido', 'sin_configurar')),
    created_at timestamptz not null default now(),
    reviewed_at timestamptz,
    reviewed_by uuid references public.users(id) on delete set null,
    result text check (result in ('reportada', 'sin_reportes', 'identidad_no_verificada')),
    check (
        (reviewed_at is null and result is null and photo_front is not null and photo_back is not null)
        or
        (reviewed_at is not null and result is not null and photo_front is null and photo_back is null)
    )
);

create index if not exists idx_free_report_requests_phone_created
    on public.free_report_requests(phone, created_at desc);
create index if not exists idx_free_report_requests_browser_created
    on public.free_report_requests(browser_id, created_at desc);
create index if not exists idx_free_report_requests_pending
    on public.free_report_requests(created_at, id) where reviewed_at is null;
create index if not exists idx_free_report_requests_reviewed
    on public.free_report_requests(reviewed_at desc, id) where reviewed_at is not null;

create or replace function public.submit_free_report_request(
    p_id uuid, p_browser_id uuid, p_full_name text, p_document_number text,
    p_phone text, p_email text, p_photo_front text, p_photo_back text
) returns text
language plpgsql
set search_path = ''
as $$
begin
    -- Serialize replays and apply rate limits even with concurrent submissions.
    perform pg_catalog.pg_advisory_xact_lock(1, pg_catalog.hashtext(p_browser_id::text));
    perform pg_catalog.pg_advisory_xact_lock(2, pg_catalog.hashtext(p_phone));
    if exists (select 1 from public.free_report_requests where id = p_id and browser_id = p_browser_id) then
        return 'duplicate';
    end if;
    if exists (
        select 1 from public.free_report_requests
        where phone = p_phone and created_at > now() - interval '24 hours'
    ) or (
        select count(*) from public.free_report_requests
        where browser_id = p_browser_id and created_at > now() - interval '24 hours'
    ) >= 3 then
        return 'limited';
    end if;

    insert into public.free_report_requests(
        id, browser_id, full_name, document_number, phone, email, photo_front, photo_back, consent_version
    ) values (
        p_id, p_browser_id, p_full_name, p_document_number, p_phone, p_email,
        pg_catalog.decode(p_photo_front, 'hex'), pg_catalog.decode(p_photo_back, 'hex'), 1
    );
    return 'created';
end;
$$;

revoke all privileges on function public.submit_free_report_request(uuid, uuid, text, text, text, text, text, text)
from public, anon, authenticated;
grant execute on function public.submit_free_report_request(uuid, uuid, text, text, text, text, text, text)
to service_role;

alter table public.free_report_requests enable row level security;
revoke all privileges on table public.free_report_requests from public, anon, authenticated;
grant usage on schema public to service_role;
grant select, insert, update, delete on table public.free_report_requests to service_role;

notify pgrst, 'reload schema';
commit;

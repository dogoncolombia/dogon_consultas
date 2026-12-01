-- Ejecutar en el SQL Editor de Supabase para habilitar las guías en una base existente.
begin;
set local lock_timeout = '10s';

alter table public.negative_reports
    add column if not exists guide_file bytea,
    add column if not exists guide_extension text
        constraint negative_reports_guide_valid check (
            (guide_file is null and guide_extension is null)
            or (guide_file is not null and guide_extension is not null
                and guide_extension in ('pdf', 'jpg', 'png')
                and octet_length(guide_file) between 1 and 5242880)
        );

notify pgrst, 'reload schema';
commit;

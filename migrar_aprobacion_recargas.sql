-- Ejecutar en el SQL Editor de la base Supabase de Dogon.
begin;
set local lock_timeout = '10s';

create or replace function public.resolver_recarga_dogon(
    p_recarga_id bigint, p_admin_id uuid, p_decision text
) returns text
language plpgsql
set search_path = ''
as $$
declare
    solicitud public.recargas%rowtype;
begin
    if not exists (
        select 1 from public.users
        where id = p_admin_id and email = 'dogoncolombia@gmail.com'
          and rol = 'admin' and activo is true and estado_cuenta = 'activo'
    ) then
        return 'sin_permiso';
    end if;
    if p_decision is null or p_decision not in ('aprobar', 'rechazar') then
        return 'decision_invalida';
    end if;

    select * into solicitud from public.recargas
    where id = p_recarga_id for update;

    if not found then
        return 'no_encontrada';
    end if;
    if solicitud.estado is distinct from 'pendiente' then
        return 'ya_procesada';
    end if;

    if p_decision = 'aprobar' then
        if solicitud.valor <= 0 or solicitud.valor = 'NaN'::numeric then
            return 'valor_invalido';
        end if;

        update public.users
        set saldo = coalesce(saldo, balance, 0) + solicitud.valor,
            balance = coalesce(saldo, balance, 0) + solicitud.valor,
            activo = true, is_active = true, estado_cuenta = 'activo', updated_at = now()
        where id = solicitud.user_id;

        update public.recargas
        set estado = 'aprobado', approved_by = p_admin_id, approved_at = now(),
            observacion = 'Recarga aprobada. Valor abonado: ' || solicitud.valor::text
        where id = solicitud.id;

        insert into public.balance_transactions (user_id, amount, transaction_type, description, reference)
        values (solicitud.user_id, solicitud.valor, 'recharge_approved', 'Recarga aprobada', 'recarga_' || solicitud.id);

        return 'aprobada';
    end if;

    update public.recargas
    set estado = 'rechazado', approved_by = p_admin_id, rejected_at = now(),
        observacion = 'Recarga rechazada por admin'
    where id = solicitud.id;

    update public.users
    set activo = false, is_active = false, estado_cuenta = 'pendiente_pago', updated_at = now()
    where id = solicitud.user_id;

    return 'rechazada';
end;
$$;

revoke all privileges on function public.resolver_recarga_dogon(bigint, uuid, text)
from public, anon, authenticated;
grant execute on function public.resolver_recarga_dogon(bigint, uuid, text) to service_role;

notify pgrst, 'reload schema';
commit;

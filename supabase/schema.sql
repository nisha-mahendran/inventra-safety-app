create table if not exists public.incidents (
    id uuid primary key default gen_random_uuid(),
    created_at timestamptz not null,
    status text not null default 'queued',
    risk_assessment jsonb,
    risk_assessment_source text,
    cancel_deadline timestamptz
);

alter table public.incidents
    add column if not exists cancel_deadline timestamptz;
alter table public.incidents
    add column if not exists risk_assessment_source text;
alter table public.incidents
    add column if not exists closed_by text;
alter table public.incidents
    add column if not exists closed_at timestamptz;
alter table public.incidents
    add column if not exists check_in_timer_generation uuid;

create unique index if not exists incidents_check_in_timer_generation_idx
    on public.incidents (check_in_timer_generation)
    where check_in_timer_generation is not null;

update public.incidents
set status = 'accepted'
where status = 'delivered';

create index if not exists incidents_queued_cancel_deadline_idx
    on public.incidents (cancel_deadline)
    where status = 'queued' and cancel_deadline is not null;

create table if not exists public.events (
    id uuid primary key default gen_random_uuid(),
    incident_id uuid not null references public.incidents (id) on delete cascade,
    event_type text not null check (event_type in ('timer', 'location', 'button')),
    occurred_at timestamptz not null,
    data jsonb not null
);

create index if not exists events_incident_id_occurred_at_idx
    on public.events (incident_id, occurred_at);

insert into storage.buckets (
    id, name, public, file_size_limit, allowed_mime_types
)
values (
    'incident-evidence',
    'incident-evidence',
    false,
    26214400,
    array['audio/webm', 'audio/ogg', 'audio/mp4', 'audio/mpeg', 'audio/wav']
)
on conflict (id) do update
set public = false,
    file_size_limit = excluded.file_size_limit,
    allowed_mime_types = excluded.allowed_mime_types;

create table if not exists public.incident_evidence (
    incident_id uuid not null references public.incidents (id) on delete cascade,
    recording_id uuid not null default gen_random_uuid(),
    fingerprint text not null check (fingerprint ~ '^[0-9a-f]{64}$'),
    content_type text not null check (
        content_type in ('audio/webm', 'audio/ogg', 'audio/mp4', 'audio/mpeg', 'audio/wav')
    ),
    byte_size bigint not null check (byte_size > 0 and byte_size <= 26214400),
    storage_path text not null unique,
    status text not null check (status in ('pending', 'saved')),
    uploaded_at timestamptz,
    primary key (recording_id)
);

alter table public.incident_evidence
    add column if not exists recording_id uuid;
update public.incident_evidence
set recording_id = gen_random_uuid()
where recording_id is null;
alter table public.incident_evidence
    alter column recording_id set default gen_random_uuid();
alter table public.incident_evidence
    alter column recording_id set not null;

do $$
declare
    primary_key_name text;
    primary_key_definition text;
begin
    select conname, pg_get_constraintdef(oid)
    into primary_key_name, primary_key_definition
    from pg_constraint
    where conrelid = 'public.incident_evidence'::regclass
      and contype = 'p';

    if primary_key_definition is distinct from 'PRIMARY KEY (recording_id)' then
        if primary_key_name is not null then
            execute format(
                'alter table public.incident_evidence drop constraint %I',
                primary_key_name
            );
        end if;

        alter table public.incident_evidence
            add constraint incident_evidence_pkey primary key (recording_id);
    end if;
end;
$$;

create index if not exists incident_evidence_incident_uploaded_at_idx
    on public.incident_evidence (incident_id, uploaded_at desc);

alter table public.incident_evidence enable row level security;
grant select, insert, update on public.incident_evidence to service_role;

create table if not exists public.check_in_timers (
    id smallint primary key check (id = 1),
    status text not null check (status in ('idle', 'active', 'expired')),
    deadline timestamptz,
    last_heartbeat_at timestamptz,
    duration_minutes smallint,
    generation uuid,
    timer_events jsonb not null default '[]'::jsonb,
    incident_id uuid references public.incidents (id)
);

insert into public.check_in_timers (id, status)
values (1, 'idle')
on conflict (id) do nothing;

alter table public.check_in_timers enable row level security;

create or replace function public.start_check_in_timer(
    p_duration_minutes integer,
    p_now timestamptz
)
returns setof public.check_in_timers
language sql
security invoker
set search_path = public
as $$
    update public.check_in_timers
    set status = 'active',
        deadline = p_now + make_interval(mins => p_duration_minutes),
        last_heartbeat_at = p_now,
        duration_minutes = p_duration_minutes,
        generation = gen_random_uuid(),
        timer_events = jsonb_build_array(
            jsonb_build_object('event', 'started', 'occurred_at', p_now)
        ),
        incident_id = null
    where id = 1
      and status <> 'active'
      and p_duration_minutes between 1 and 1440
    returning *;
$$;

create or replace function public.confirm_check_in_timer(p_now timestamptz)
returns setof public.check_in_timers
language sql
security invoker
set search_path = public
as $$
    update public.check_in_timers
    set deadline = p_now + make_interval(mins => duration_minutes),
        last_heartbeat_at = p_now,
        timer_events = timer_events || jsonb_build_array(
            jsonb_build_object('event', 'check_in', 'occurred_at', p_now)
        )
    where id = 1
      and status = 'active'
      and deadline > p_now
    returning *;
$$;

create or replace function public.cancel_check_in_timer(p_now timestamptz)
returns setof public.check_in_timers
language sql
security invoker
set search_path = public
as $$
    update public.check_in_timers
    set status = 'idle',
        deadline = null,
        timer_events = timer_events || jsonb_build_array(
            jsonb_build_object('event', 'cancelled', 'occurred_at', p_now)
        )
    where id = 1 and status = 'active'
      and deadline > p_now
    returning *;
$$;

create or replace function public.process_due_check_in_timer(
    p_now timestamptz,
    p_unreachable_after_seconds integer
)
returns table (incident_id uuid)
language plpgsql
security invoker
set search_path = public
as $$
declare
    timer_row public.check_in_timers%rowtype;
    latest_location public.events%rowtype;
    v_incident_id uuid := gen_random_uuid();
    reachability text;
    timer_event jsonb;
begin
    select *
    into timer_row
    from public.check_in_timers
    where id = 1
      and status = 'active'
      and deadline <= p_now
    for update skip locked;

    if not found then
        return;
    end if;

    if timer_row.last_heartbeat_at
        <= p_now - make_interval(secs => p_unreachable_after_seconds)
    then
        reachability := 'unreachable';
    else
        reachability := 'reachable';
    end if;

    insert into public.incidents (
        id, created_at, status, cancel_deadline, check_in_timer_generation
    )
    values (
        v_incident_id, p_now, 'queued', p_now, timer_row.generation
    );

    for timer_event in
        select value from jsonb_array_elements(timer_row.timer_events)
    loop
        insert into public.events (incident_id, event_type, occurred_at, data)
        values (
            v_incident_id,
            'timer',
            (timer_event->>'occurred_at')::timestamptz,
            jsonb_build_object('event', timer_event->>'event')
        );
    end loop;

    insert into public.events (incident_id, event_type, occurred_at, data)
    values
        (
            v_incident_id,
            'timer',
            p_now,
            jsonb_build_object('event', 'missed', 'reachability', reachability)
        ),
        (
            v_incident_id,
            'timer',
            p_now,
            jsonb_build_object('event', 'expired')
        );

    select *
    into latest_location
    from public.events
    where event_type = 'location'
    order by occurred_at desc
    limit 1;

    if found then
        insert into public.events (
            incident_id, event_type, occurred_at, data
        )
        values (
            v_incident_id,
            'location',
            latest_location.occurred_at,
            latest_location.data
        );
    end if;

    update public.check_in_timers
    set status = 'expired', incident_id = v_incident_id
    where id = 1;

    return query select v_incident_id;
end;
$$;

grant select, insert, update on public.check_in_timers to service_role;
revoke all on function public.start_check_in_timer(integer, timestamptz)
    from public, anon, authenticated;
revoke all on function public.confirm_check_in_timer(timestamptz)
    from public, anon, authenticated;
revoke all on function public.cancel_check_in_timer(timestamptz)
    from public, anon, authenticated;
revoke all on function public.process_due_check_in_timer(timestamptz, integer)
    from public, anon, authenticated;
grant execute on function public.start_check_in_timer(integer, timestamptz)
    to service_role;
grant execute on function public.confirm_check_in_timer(timestamptz)
    to service_role;
grant execute on function public.cancel_check_in_timer(timestamptz)
    to service_role;
grant execute on function public.process_due_check_in_timer(timestamptz, integer)
    to service_role;

create table if not exists public.contacts (
    id uuid primary key default gen_random_uuid(),
    display_name text not null,
    relationship text not null,
    priority smallint not null check (priority > 0),
    telegram_chat_id text,
    enabled boolean not null default true
);

insert into public.contacts (id, display_name, relationship, priority)
values
    ('c8052490-d3db-4b44-85ce-a15050d80c24', 'Maya Patel', 'Sister', 1),
    ('0af1bf05-0eb0-474d-bba5-c4fa713e8545', 'Asha Rao', 'Friend', 2)
on conflict (id) do nothing;

create table if not exists public.incident_contact_links (
    token_hash text primary key,
    incident_id uuid not null references public.incidents (id) on delete cascade,
    contact_id uuid not null references public.contacts (id) on delete cascade,
    expires_at timestamptz not null
);

create index if not exists incident_contact_links_incident_contact_idx
    on public.incident_contact_links (incident_id, contact_id);

create table if not exists public.contact_link_tokens (
    token_hash text primary key,
    contact_id uuid not null references public.contacts (id) on delete cascade,
    expires_at timestamptz not null
);

create table if not exists public.incident_contact_attempts (
    incident_id uuid not null references public.incidents (id) on delete cascade,
    attempt_number smallint not null check (attempt_number > 0),
    round_number smallint not null check (round_number > 0),
    contact_id uuid not null references public.contacts (id),
    contact_name text not null,
    status text not null check (
        status in ('sending', 'accepted', 'responding', 'no_response', 'failed')
    ),
    attempted_at timestamptz not null,
    accepted_at timestamptz,
    responded_at timestamptz,
    response_deadline timestamptz,
    primary key (incident_id, attempt_number)
);

alter table public.incident_contact_attempts
    add column if not exists accepted_at timestamptz;
alter table public.incident_contact_attempts
    add column if not exists responded_at timestamptz;

create index if not exists incident_contact_attempts_due_idx
    on public.incident_contact_attempts (response_deadline)
    where status = 'accepted' and response_deadline is not null;

alter table public.incidents enable row level security;
alter table public.events enable row level security;
alter table public.contacts enable row level security;
alter table public.incident_contact_links enable row level security;
alter table public.contact_link_tokens enable row level security;
alter table public.incident_contact_attempts enable row level security;

grant usage on schema public to service_role;
grant select, insert, update on public.incidents to service_role;
grant select, insert on public.events to service_role;
grant select, update on public.contacts to service_role;
grant select, insert on public.incident_contact_links to service_role;
grant select, insert, delete on public.contact_link_tokens to service_role;
grant select, insert, update on public.incident_contact_attempts to service_role;

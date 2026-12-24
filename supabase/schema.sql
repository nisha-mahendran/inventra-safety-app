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

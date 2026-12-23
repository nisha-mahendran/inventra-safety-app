create table if not exists public.incidents (
    id uuid primary key default gen_random_uuid(),
    created_at timestamptz not null,
    status text not null default 'queued',
    risk_assessment jsonb
);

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

alter table public.incidents enable row level security;
alter table public.events enable row level security;
alter table public.contacts enable row level security;

-- ============================================================
-- QuizCloud AI - Supabase PostgreSQL Schema
-- Dán toàn bộ nội dung file này vào Supabase -> SQL Editor -> Run
-- ============================================================

create table if not exists qc_users (
    id text primary key,
    display_name text not null,
    recovery_code text not null unique,
    device_token text not null unique,
    last_ip text not null default '',
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create index if not exists idx_qc_users_last_ip on qc_users (last_ip);
create index if not exists idx_qc_users_recovery_code on qc_users (recovery_code);
create index if not exists idx_qc_users_device_token on qc_users (device_token);

create table if not exists qc_folders (
    id text primary key,
    user_id text not null references qc_users(id) on delete cascade,
    name text not null,
    color text not null default '#7C3AED',
    is_shared boolean not null default false,
    share_code text unique,
    share_password_hash text,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create index if not exists idx_qc_folders_user_id on qc_folders (user_id);
create index if not exists idx_qc_folders_share_code on qc_folders (share_code);

create table if not exists qc_blueprints (
    id text primary key,
    user_id text not null references qc_users(id) on delete cascade,
    folder_id text,
    source_files jsonb not null default '[]'::jsonb,
    document_title text not null,
    summary text not null default '',
    extracted_content text not null default '',
    reading_quality_note text not null default '',
    topics jsonb not null default '[]'::jsonb,
    question_bank jsonb not null default '[]'::jsonb,
    suggested_duration_minutes integer not null default 15,
    created_at timestamptz not null default now()
);

create index if not exists idx_qc_blueprints_user_id on qc_blueprints (user_id);

create table if not exists qc_quizzes (
    id text primary key,
    user_id text not null references qc_users(id) on delete cascade,
    folder_id text not null references qc_folders(id) on delete cascade,
    title text not null,
    description text not null default '',
    source_files jsonb not null default '[]'::jsonb,
    duration_minutes integer not null default 15,
    blueprint jsonb not null default '{}'::jsonb,
    questions jsonb not null default '[]'::jsonb,
    is_shared boolean not null default false,
    share_code text unique,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create index if not exists idx_qc_quizzes_user_id on qc_quizzes (user_id);
create index if not exists idx_qc_quizzes_folder_id on qc_quizzes (folder_id);
create index if not exists idx_qc_quizzes_share_code on qc_quizzes (share_code);

create table if not exists qc_attempts (
    id text primary key,
    quiz_id text not null references qc_quizzes(id) on delete cascade,
    user_id text not null references qc_users(id) on delete cascade,
    user_name text not null default '',
    mode text not null default 'exam', -- 'exam' | 'practice'
    status text not null default 'in_progress', -- 'in_progress' | 'submitted'
    question_order jsonb not null default '[]'::jsonb,
    option_orders jsonb not null default '{}'::jsonb,
    answers jsonb not null default '{}'::jsonb,
    flagged jsonb not null default '[]'::jsonb,
    duration_seconds integer not null default 900,
    started_at timestamptz not null default now(),
    submitted_at timestamptz,
    score_correct integer not null default 0,
    score_total integer not null default 0,
    score_percent double precision not null default 0,
    updated_at timestamptz not null default now()
);

create index if not exists idx_qc_attempts_quiz_user on qc_attempts (quiz_id, user_id);
create index if not exists idx_qc_attempts_user_status on qc_attempts (user_id, status);

-- Bật Row Level Security (chặn truy cập công khai từ anon key; backend dùng service_role vẫn đọc/ghi bình thường)
alter table qc_users enable row level security;
alter table qc_folders enable row level security;
alter table qc_blueprints enable row level security;
alter table qc_quizzes enable row level security;
alter table qc_attempts enable row level security;

-- Cấp quyền đọc/ghi cho backend service_role
grant usage on schema public to service_role;
grant all privileges on table public.qc_users, public.qc_folders, public.qc_blueprints, public.qc_quizzes, public.qc_attempts to service_role;

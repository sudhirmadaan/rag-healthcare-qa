-- Table and index used by ingest.py and ask.py.
-- Reconstructed from the project notes: compare with your live table before relying on it.

create extension if not exists vector;

create table if not exists documents (
    id          bigint generated always as identity primary key,
    source      text    not null,   -- PDF file name
    page        integer not null,
    chunk_index integer not null,
    content     text    not null,
    embedding   vector(384) not null  -- BAAI/bge-small-en-v1.5, normalized
);

create index if not exists documents_embedding_hnsw
    on documents using hnsw (embedding vector_cosine_ops);

-- Supabase: block access through the public API; the app connects directly with DATABASE_URL.
alter table documents enable row level security;

-- Read-only role for the deployed app (run once, then use this role in the host's DATABASE_URL).
-- Use a strong password with letters and numbers only. On Supabase's pooler the user name
-- in the connection string is rag_app_ro.<project-ref>. Row-level security is on, so the
-- role also needs a select policy. Supabase installs pgvector in the "extensions" schema,
-- so the role also needs access to that schema and it on its search path, or queries
-- using the <=> distance operator fail.
--
-- create role rag_app_ro login password 'CHANGE_ME_LETTERS_AND_NUMBERS_ONLY';
-- grant usage on schema public to rag_app_ro;
-- grant select on documents to rag_app_ro;
-- create policy rag_app_ro_select on documents for select to rag_app_ro using (true);
-- grant usage on schema extensions to rag_app_ro;
-- alter role rag_app_ro set search_path = public, extensions;

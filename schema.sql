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

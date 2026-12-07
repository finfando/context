-- ctxhub initial schema.
-- Repos hold an immutable, linear chain of commits. Each commit stores a full
-- snapshot of its tree (path -> entry); file contents are deduplicated blobs.

CREATE TABLE repos (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner           text NOT NULL,
    handle          text NOT NULL,
    repo_type       text NOT NULL CHECK (repo_type IN ('agent', 'skill')),
    description     text NOT NULL DEFAULT '',
    readme          text NOT NULL DEFAULT '',
    tags            text[] NOT NULL DEFAULT '{}',
    is_public       boolean NOT NULL DEFAULT false,
    is_archived     boolean NOT NULL DEFAULT false,
    head_commit_id  uuid NULL,
    num_commits     integer NOT NULL DEFAULT 0,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (owner, handle)
);

CREATE TABLE blobs (
    sha256      text PRIMARY KEY,
    content     text NOT NULL,
    size_bytes  integer NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE commits (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    repo_id        uuid NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    commit_hash    text NOT NULL,
    parent_id      uuid NULL REFERENCES commits(id) ON DELETE CASCADE,
    seq            integer NOT NULL,
    message        text NOT NULL DEFAULT '',
    created_by     text NOT NULL DEFAULT 'anonymous',
    created_at     timestamptz NOT NULL,
    files_changed  jsonb NOT NULL DEFAULT '[]'::jsonb,
    UNIQUE (repo_id, commit_hash),
    UNIQUE (repo_id, seq)
);
CREATE INDEX commits_hash_prefix_idx ON commits (repo_id, commit_hash text_pattern_ops);

ALTER TABLE repos
    ADD CONSTRAINT repos_head_commit_fk
    FOREIGN KEY (head_commit_id) REFERENCES commits(id) ON DELETE SET NULL;

CREATE TABLE tree_entries (
    commit_id         uuid NOT NULL REFERENCES commits(id) ON DELETE CASCADE,
    path              text NOT NULL,
    entry_type        text NOT NULL CHECK (entry_type IN ('file', 'agent', 'skill')),
    blob_sha256       text NULL REFERENCES blobs(sha256),
    link_owner        text NULL,
    link_handle       text NULL,
    link_commit_hash  text NULL,  -- NULL = unpinned link (follows target's latest)
    PRIMARY KEY (commit_id, path),
    CHECK ((entry_type = 'file') = (blob_sha256 IS NOT NULL))
);
CREATE INDEX tree_entries_link_idx ON tree_entries (link_owner, link_handle) WHERE entry_type <> 'file';

CREATE TABLE tags (
    repo_id         uuid NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    name            text NOT NULL,
    commit_id       uuid NOT NULL REFERENCES commits(id) ON DELETE CASCADE,
    is_environment  boolean NOT NULL DEFAULT false,
    updated_by      text NOT NULL DEFAULT 'anonymous',
    updated_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (repo_id, name)
);

CREATE TABLE tag_events (
    id              bigserial PRIMARY KEY,
    repo_id         uuid NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    name            text NOT NULL,
    from_commit_id  uuid NULL REFERENCES commits(id) ON DELETE SET NULL,
    to_commit_id    uuid NULL REFERENCES commits(id) ON DELETE SET NULL,
    actor           text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX tag_events_repo_idx ON tag_events (repo_id, id DESC);

CREATE TABLE webhooks (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    url          text NOT NULL,
    headers      jsonb NOT NULL DEFAULT '{}'::jsonb,
    secret       text NOT NULL,
    repo_filter  text NULL,  -- 'owner/handle' or NULL for every repo
    description  text NOT NULL DEFAULT '',
    is_active    boolean NOT NULL DEFAULT true,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);

-- Transactional outbox: rows are inserted in the same transaction as the commit.
CREATE TABLE webhook_deliveries (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    webhook_id        uuid NOT NULL REFERENCES webhooks(id) ON DELETE CASCADE,
    event_id          uuid NOT NULL,
    event_type        text NOT NULL,
    body              text NOT NULL,  -- exact bytes that are signed and sent
    status            text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'succeeded', 'failed')),
    attempts          integer NOT NULL DEFAULT 0,
    next_attempt_at   timestamptz NOT NULL DEFAULT now(),
    last_status_code  integer NULL,
    last_error        text NULL,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX webhook_deliveries_due_idx ON webhook_deliveries (next_attempt_at) WHERE status = 'pending';
CREATE INDEX webhook_deliveries_hook_idx ON webhook_deliveries (webhook_id, created_at DESC);

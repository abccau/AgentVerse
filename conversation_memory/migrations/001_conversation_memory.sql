-- AgentVerse Conversational Memory Schema (SQLite)
-- Migration: 001_conversation_memory.sql
--
-- Notes:
--   - Enable PRAGMA foreign_keys = ON per connection so deleting a conversation
--     cascades and removes all associated messages.
--   - Enable PRAGMA journal_mode = WAL for reliable concurrent reads/writes.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    summary_through_sequence INTEGER NOT NULL DEFAULT 0,
    next_sequence INTEGER NOT NULL DEFAULT 1,
    metadata TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_conversations_updated_at
    ON conversations (updated_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    sequence_number INTEGER NOT NULL CHECK (sequence_number >= 1),
    request_id TEXT,
    agent TEXT,
    status TEXT NOT NULL DEFAULT 'completed' CHECK (status IN ('pending', 'completed', 'failed')),
    created_at TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (conversation_id) REFERENCES conversations (id) ON DELETE CASCADE,
    UNIQUE (conversation_id, sequence_number)
);

-- Fast chronological / reverse-window lookup per session
CREATE INDEX IF NOT EXISTS idx_messages_conv_seq
    ON messages (conversation_id, sequence_number);

-- Fast filtering of completed history turns
CREATE INDEX IF NOT EXISTS idx_messages_conv_status_seq
    ON messages (conversation_id, status, sequence_number);

-- Prevent duplicate user or assistant rows on request retries
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_idempotency
    ON messages (conversation_id, request_id, role)
    WHERE request_id IS NOT NULL;

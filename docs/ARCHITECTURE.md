# Architecture & System Design

This document details the architectural design for `xmpp-chat-summary`, an
intelligent XMPP chat monitor and summarizer powered by a local or remote
OpenAI-compatible LLM (e.g. `llama.cpp` server).

______________________________________________________________________

## 1. System Overview

The system operates as an autonomous XMPP client that continuously or
periodically ingests messages, stores them into a local SQLite warehouse,
processes them through an intelligent LLM summarization pipeline, and delivers
structured reports.

```mermaid
flowchart TD
    subgraph XMPP["XMPP Network"]
        Server["XMPP Server\n(Prosody / ejabberd)"]
        Carbons["XEP-0280: Message Carbons\n(Live 1-to-1 Traffic)"]
        MAM["XEP-0313: MAM Archive\n(History & Group Chat Query)"]
        MUC["XEP-0045: MUC\n(Group Chat Multi-User Rooms)"]
        Server --> Carbons
        Server --> MAM
        Server --> MUC
    end

    subgraph Client["xmpp-chat-summary Client"]
        Ingest["XMPP Ingestion Engine\n(slixmpp async client)"]
        Filter["Filter & Deduplication\n(XEP-0359 Stanza IDs)"]
        Warehouse[("Local SQLite Warehouse\n(messages, rooms, metadata)")]

        Carbons --> Ingest
        MAM --> Ingest
        MUC --> Ingest
        Ingest --> Filter
        Filter --> Warehouse

        Pipeline["Summarization Engine"]
        TokenBudget["Token Budgeting &\nContext Window Chunker"]
        Warehouse --> Pipeline
        Pipeline --> TokenBudget
    end

    subgraph LLM["Local AI Backend"]
        LlamaServer["llama.cpp HTTP Server\n(http://localhost:8080/v1)"]
        OpenAICompat["OpenAI-Compatible Endpoint\nPOST /v1/chat/completions"]
        TokenBudget --> OpenAICompat
        OpenAICompat --> LlamaServer
    end

    subgraph Delivery["Delivery Targets"]
        CLI["Rich Terminal Output"]
        MarkdownFile["Archived Markdown Reports\n(~/.local/share/xmpp-summary/...)"]
        XMPPSelf["XMPP Direct Message\n(Sent back to User's primary JID)"]

        Pipeline --> CLI
        Pipeline --> MarkdownFile
        Pipeline --> XMPPSelf
    end
```

______________________________________________________________________

## 2. XMPP Ingestion Engine

The ingestion component connects directly to the user's XMPP server using a
dedicated resource identifier (e.g., `alice@example.com/summarizer`).

### 2.1 XEP Protocols Utilized

1. **[XEP-0280: Message Carbons](https://xmpp.org/extensions/xep-0280.html)**:

   - When the client connects, it negotiates
     `<enable xmlns='urn:xmpp:carbons:2'/>`.
   - The server forwards carbon copies of all incoming messages to
     `alice@example.com` and all outgoing messages sent from other devices
     (e.g., Alice's mobile phone).
   - This allows passive, zero-disruption live monitoring of 1-to-1
     conversations.

2. **[XEP-0313: Message Archive Management (MAM)](https://xmpp.org/extensions/xep-0313.html)**:

   - Queries the server archive via `<query xmlns='urn:xmpp:mam:2'>`.
   - Supports paginated synchronization using
     **[XEP-0059: Result Set Management](https://xmpp.org/extensions/xep-0059.html)**
     (`<rsm>`).
   - Used for:
     - Catching up on missed messages after daemon downtime.
     - Running on-demand CLI queries (e.g., `--since "yesterday"`).
     - Pulling historical messages from Multi-User Chat (MUC) channels.

3. **[XEP-0045: Multi-User Chat (MUC)](https://xmpp.org/extensions/xep-0045.html)**:

   - Enables the client to join monitored group chat rooms.
   - Listens to public room discussions in real time or queries room MAM
     archives.

4. **[XEP-0359: Unique and Stable Stanza IDs](https://xmpp.org/extensions/xep-0359.html)**:

   - Captures `stanza-id` or `origin-id` attributes to guarantee exact
     deduplication when messages are received via both live Carbons and MAM
     catch-up sync.

______________________________________________________________________

## 3. Local SQLite Message Warehouse

Messages are normalized and stored locally in a SQLite database (e.g.
`~/.local/share/xmpp-summary/warehouse.db`). Storing messages locally decouples
ingestion from LLM processing, enabling offline summarization and
re-summarization with different prompts without re-querying the XMPP server.

### Schema Design

```sql
CREATE TABLE IF NOT EXISTS rooms_and_contacts (
    jid TEXT PRIMARY KEY,
    name TEXT,
    chat_type TEXT NOT NULL CHECK (chat_type IN ('direct', 'muc')),
    is_monitored INTEGER NOT NULL DEFAULT 1,
    priority INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stanza_id TEXT UNIQUE,               -- XEP-0359 stanza-id or fallback hash
    chat_jid TEXT NOT NULL,              -- Contact JID or MUC room JID
    sender_jid TEXT NOT NULL,            -- Sender bare JID or MUC participant JID
    sender_nick TEXT,                    -- Display name or MUC nickname
    direction TEXT NOT NULL CHECK (direction IN ('incoming', 'outgoing')),
    timestamp TIMESTAMP NOT NULL,        -- Original message timestamp (UTC)
    body TEXT NOT NULL,
    raw_payload TEXT,                    -- Optional JSON metadata (mentions, subjects)
    is_processed INTEGER DEFAULT 0,      -- Flag for summary batching
    FOREIGN KEY(chat_jid) REFERENCES rooms_and_contacts(jid)
);

CREATE INDEX IF NOT EXISTS idx_messages_chat_time ON messages (chat_jid, timestamp);
CREATE INDEX IF NOT EXISTS idx_messages_stanza_id ON messages (stanza_id);
```

______________________________________________________________________

## 4. LLM Connector & Context Window Optimization

### 4.1 OpenAI Compatibility Standard

The summarization engine communicates with `llama.cpp` HTTP server
(`llama-server`) using the OpenAI `/v1/chat/completions` protocol:

- **Default Endpoint**: `http://localhost:8080/v1`
- **Authentication**: Optional Bearer token / dummy API key
  (`api_key: "llama"`).
- **Extensibility**: The same client can target any OpenAI-compatible provider
  (Ollama at `http://localhost:11434/v1`, vLLM, OpenRouter, Groq, or OpenAI).

### 4.2 Handling Context Window Limits (Local Models)

Local models typically run with constrained context sizes (e.g., 4,096 to 32,768
tokens). The pipeline handles token management through:

1. **Per-Channel Clustering**:
   - Instead of feeding all chats across all rooms into a single prompt,
     messages are clustered by room/contact.
2. **Token Estimation & Budgeting**:
   - The token count of each conversation cluster is estimated prior to
     submission.
3. **Hierarchical / Map-Reduce Summarization**:
   - If a room's history exceeds the safe context threshold:
     - **Map Step**: Messages are broken into chronological blocks (e.g.
       morning, afternoon, evening). Each block is summarized independently.
     - **Reduce Step**: The block summaries are combined and synthesized into a
       final room summary.
4. **Final Executive Synthesis**:
   - The individual channel summaries are aggregated into a single high-level
     daily briefing.

______________________________________________________________________

## 5. Delivery Subsystem

Summaries can be delivered across multiple channels simultaneously:

1. **Rich Terminal UI**:
   - Rendered using Python's `rich` library with formatted tables, color-coded
     urgency indicators, and clean markdown rendering.
2. **Persistent Markdown Archives**:
   - Saved to disk as structured documents (e.g.
     `summaries/2026-09-24-daily-digest.md`), suitable for indexing in Obsidian,
     Logseq, or local search.
3. **XMPP Self-Delivery**:
   - The client sends an XMPP message containing the summary directly to the
     user's primary JID, allowing the user to read their summary directly in
     their mobile or desktop XMPP client.

# Functional & Technical Specification

This document defines the functional requirements, CLI interface, configuration
schema, prompt structure, and data contracts for `xmpp-chat-summary`.

______________________________________________________________________

## 1. CLI Interface Specification

The tool is invoked via the `xmpp-summary` command (built with `typer` or
`click`).

### 1.1 Commands

#### `xmpp-summary sync`

Fetches historical messages from the XMPP server's MAM archive without
triggering summarization.

```bash
# Sync last 24 hours (default)
xmpp-summary sync

# Sync a custom time window
xmpp-summary sync --since "2026-09-23 00:00:00" --until "2026-09-24 00:00:00"

# Sync only specific rooms or JIDs
xmpp-summary sync --room "team-dev@conference.example.com"
```

#### `xmpp-summary summarize`

Queries stored messages from the local SQLite warehouse, generates the AI
summary via the `llama.cpp` server, and outputs the result.

```bash
# Summarize the last 24 hours of activity
xmpp-summary summarize

# Summarize for a specific time range
xmpp-summary summarize --since "12 hours ago"

# Output format options: terminal (default), markdown file, or json
xmpp-summary summarize --format markdown --output-dir ./summaries/

# Send summary as an XMPP message to the user's primary JID
xmpp-summary summarize --send-xmpp
```

#### `xmpp-summary daemon`

Runs continuously as a background process:

- Connects to the XMPP server with Message Carbons enabled (`XEP-0280`).
- Joins monitored MUC rooms (`XEP-0045`).
- Captures incoming and outgoing messages in real time into the local database.
- Runs scheduled summaries (e.g., daily at 08:00 AM) and sends them to the
  user's JID or writes to disk.

```bash
xmpp-summary daemon --config /path/to/config.yaml
```

#### `xmpp-summary test-llm`

Verifies connection to the local `llama.cpp` server, prints model details, and
validates prompt generation.

```bash
xmpp-summary test-llm
```

______________________________________________________________________

## 2. Configuration Specification (`config.yaml`)

Configuration is stored at `~/.config/xmpp-summary/config.yaml` or provided via
`--config`.

```yaml
xmpp:
  jid: alice@example.com/summarizer
  password: env:XMPP_PASSWORD         # Can read from environment variable
  server: xmpp.example.com            # Optional override if different from domain
  port: 5222
  use_ssl: false                      # Uses STARTTLS by default
  user_primary_jid: alice@example.com   # Where to send summaries if --send-xmpp is used

  # Monitored Multi-User Chats (MUCs)
  muc_rooms:
    - jid: dev-team@conference.example.com
      nickname: summarizer
    - jid: announcements@conference.example.com
      nickname: summarizer

  # Filtering rules
  ignore_jids:
    - git-bot@example.com
    - monitoring@example.com
  ignore_patterns:
    - ^!bot.*                         # Ignore bot commands
    - ^/me status.*

llm:
  backend: openai                     # OpenAI-compatible API
  base_url: http://localhost:8080/v1  # Target llama.cpp server
  api_key: llama                      # Optional dummy key for local server
  model: llama-3.2-3b-instruct        # Model identifier
  max_context_tokens: 8192            # Context window limit for chunking
  max_output_tokens: 1024
  temperature: 0.2                    # Lower temperature for factual summaries

storage:
  database_path: ~/.local/share/xmpp-summary/messages.db

schedule:
  daily_summary_time: 08:00           # Time for daemon to send daily briefing
  time_zone: UTC
  deliver_via_xmpp: true
  save_to_markdown: true
  markdown_dir: ~/.local/share/xmpp-summary/reports
```

______________________________________________________________________

## 3. Summarization Pipeline & Prompt Design

### 3.1 Input Formatting

Messages passed to the LLM are structured chronologically with speaker labels:

```text
[2026-09-24 09:15] <Bob>: Has anyone checked the deployment on staging?
[2026-09-24 09:17] <Alice>: Yes, the database migration completed with no errors.
[2026-09-24 09:20] <Charlie>: Great. Alice, can you please update the ticket status?
[2026-09-24 09:22] <Alice>: Doing that right now.
```

### 3.2 System Prompt Specification

```text
You are an intelligent executive assistant analyzing XMPP chat logs.
Your objective is to provide a concise, factual summary of conversations, highlighting:
1. Executive Summary: What happened in 2-3 sentences.
2. Action Items: Clear tasks assigned or agreed upon (specify who is responsible).
3. Questions & Mentions: Direct inquiries or requests addressed to {user_name}.
4. Decisions & Links: Important conclusions, agreements, or shared URLs.

Ignore casual chit-chat, automated bot notifications, and greetings.
Be neutral, objective, and do not hallucinate details not present in the logs.
```

### 3.3 Structured JSON Output Schema

When requesting structured output (`response_format: {"type": "json_object"}`),
the model returns:

```json
{
  "summary_period": {
    "start": "2026-09-24T00:00:00Z",
    "end": "2026-09-24T23:59:59Z"
  },
  "rooms": [
    {
      "room_jid": "dev-team@conference.example.com",
      "room_name": "Dev Team",
      "executive_summary": "The staging deployment was completed successfully. Alice confirmed database migrations passed.",
      "action_items": [
        {
          "assignee": "Alice",
          "task": "Update ticket status for the staging migration"
        }
      ],
      "mentions_and_questions": [
        "Charlie asked Alice to update the deployment ticket."
      ],
      "decisions": [
        "Staging migration verified as stable."
      ],
      "links": []
    }
  ]
}
```

______________________________________________________________________

## 4. Error Handling & Edge Cases

1. **XMPP Connection Drops**:
   - `slixmpp` auto-reconnect handles network hiccups.
   - Upon reconnection, the daemon executes a MAM catch-up query using the last
     recorded `timestamp` or `stanza_id` to retrieve any messages that arrived
     while disconnected.
2. **Local `llama.cpp` Server Unavailability**:
   - If the HTTP server at `http://localhost:8080/v1` is unreachable or busy
     during a scheduled summary:
     - The tool logs a warning and retries with exponential backoff (e.g., 30s,
       60s, 120s).
     - Messages remain saved in the local SQLite database, ensuring no data
       loss.
3. **Context Window Exceeded**:
   - If a conversation's estimated tokens exceed
     `max_context_tokens - max_output_tokens`, the conversation is automatically
     split into chronological time slices.
   - Each slice is summarized, and a reduction prompt synthesizes the slice
     summaries into the final result.

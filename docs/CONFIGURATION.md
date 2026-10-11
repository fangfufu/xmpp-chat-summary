# Step-by-Step Configuration Tutorial

This guide provides a complete, step-by-step tutorial for configuring and
validating `xmpp-chat-summary`. By following these steps, you will configure
your XMPP client connection, set up your local or remote LLM provider, establish
message storage, configure daily briefing schedules, and deploy the background
daemon as a system service.

The configuration subsystem is defined in
[`src/xmpp_chat_summary/config.py`](../src/xmpp_chat_summary/config.py) and
validated using Pydantic models: `Config`, `XmppConfig`, `LlmConfig`,
`StorageConfig`, and `ScheduleConfig`.

______________________________________________________________________

## Architecture Overview

```mermaid
flowchart LR
    subgraph ConfigFiles["Configuration & Secrets"]
        YAML["~/.config/xmpp-summary/config.yaml"]
        ENV["Environment Variables (env:VAR / XMPP_SUMMARY_*)"]
        Loader["Config Loader & Resolver"]
        YAML --> Loader
        ENV --> Loader
    end

    subgraph Core["xmpp-chat-summary Subsystems"]
        XMPP["XMPP Ingestor\n(Carbons, MAM, MUC)"]
        Storage["SQLite Warehouse\n(~/.local/share/xmpp-summary/messages.db)"]
        LLM["LLM Engine\n(llama.cpp / Ollama / OpenAI)"]
        Scheduler["Scheduler & Delivery\n(Terminal, Markdown, XMPP Digest)"]
        Loader --> XMPP
        Loader --> Storage
        Loader --> LLM
        Loader --> Scheduler
    end
```

______________________________________________________________________

## Default Paths & File Locations

`xmpp-chat-summary` follows XDG directory standards on Linux:

| Purpose                        | Default Path                              | Config Key                                |
| :----------------------------- | :---------------------------------------- | :---------------------------------------- |
| **Primary Configuration File** | `~/.config/xmpp-summary/config.yaml`      | N/A (loaded by default or via `--config`) |
| **SQLite Message Warehouse**   | `~/.local/share/xmpp-summary/messages.db` | `storage.database_path`                   |
| **Markdown Reports Directory** | `~/.local/share/xmpp-summary/reports/`    | `schedule.markdown_dir`                   |

## Quick Setup: Interactive Configuration Wizard

The fastest way to configure `xmpp-chat-summary` is to run the interactive
autoconfiguration wizard, which automates directory creation, credential setup,
LLM backend selection, connectivity testing, and optional systemd service
deployment:

```bash
# Launch via CLI
xmpp-summary init

# Or launch via standalone script
python scripts/autoconfig.py
```

The wizard guides you through all the steps detailed below and writes a
validated, properly secured (`chmod 600`) configuration file to
`~/.config/xmpp-summary/config.yaml`.

______________________________________________________________________

## Step 1: Create Directories and Base Configuration (Manual)

If you prefer to configure manually, first initialize the default configuration
and data directories, then copy the provided template
[`config.example.yaml`](../config.example.yaml).

```bash
# 1. Create config and storage directories
mkdir -p ~/.config/xmpp-summary
mkdir -p ~/.local/share/xmpp-summary/reports

# 2. Copy the example configuration template
cp config.example.yaml ~/.config/xmpp-summary/config.yaml

# 3. Secure file permissions (prevents unauthorized reading of credentials)
chmod 600 ~/.config/xmpp-summary/config.yaml
```

> [!NOTE]
> `xmpp-summary` automatically searches for `~/.config/xmpp-summary/config.yaml`
> if no `--config` or `-c` argument is supplied. You can specify a custom
> configuration location at any time using:
>
> ```bash
> xmpp-summary --config /path/to/custom-config.yaml <command>
> ```

______________________________________________________________________

## Step 2: Configure XMPP Credentials and Ingestion (`xmpp`)

Open `~/.config/xmpp-summary/config.yaml` in your preferred editor. The `xmpp`
block sets up the connection to your XMPP server (such as Prosody or ejabberd)
and manages message filters.

```yaml
xmpp:
  # JID with a dedicated resource name
  jid: alice@example.com/summarizer

  # Password reference or plaintext
  password: env:XMPP_PASSWORD

  # Server connection details
  server: xmpp.example.com    # Optional: omit if server matches JID domain
  port: 5222
  use_ssl: false              # false for STARTTLS (5222); true for Direct TLS (5223)

  # Where daily digest briefings should be delivered
  user_primary_jid: alice@example.com

  # Multi-User Chat (MUC) rooms to join and monitor
  muc_rooms:
    - jid: general@conference.example.com
      nickname: summarizer
    - jid: dev-team@conference.example.com
      nickname: summarizer

  # Noise and spam filtering
  ignore_jids:
    - git-bot@example.com
    - alerts@example.com
  ignore_patterns:
    - ^!.*            # Ignore bot command invocations
    - ^\[bot\].*      # Ignore messages starting with [bot]
    - ^/me status.*
```

### Key Field Guidelines

1. **Dedicated Resource (`jid: user@domain/resource`)**:
   - Always append a dedicated resource identifier like `/summarizer`.
   - **Why?** XEP-0280 (Message Carbons) broadcasts copies of all incoming and
     outgoing 1-to-1 messages to other connected resources of the same bare
     account. Using a unique resource prevents the summarizer from conflicting
     with or disconnecting your primary desktop or mobile client.
2. **Password Security**:
   - Recommended: Use `"env:XMPP_PASSWORD"` to read from the shell environment.
   - Alternatively: Set `XMPP_SUMMARY_XMPP_PASSWORD="secret"` in your
     environment.
   - Plaintext string is supported, but avoid committing it to version control.
3. **Port and TLS (`port` & `use_ssl`)**:
   - **STARTTLS (Standard)**: `port: 5222`, `use_ssl: false`. The connection
     begins over plain TCP on port 5222 and immediately upgrades to TLS.
   - **Direct TLS (Legacy SSL)**: `port: 5223`, `use_ssl: true`. The connection
     is established over TLS from the first byte.
4. **Primary JID (`user_primary_jid`)**:
   - Set to your personal bare JID (e.g. `alice@example.com`). This is the
     target address where automated digests are delivered.
5. **MUC Rooms (`muc_rooms`)**:
   - Add any group chat rooms you want monitored. The bot will join each room
     using the specified `nickname` and record discussions.
6. **Filtering (`ignore_jids` and `ignore_patterns`)**:
   - Messages matching any regular expression in `ignore_patterns` or matching
     any bare JID in `ignore_jids` are filtered out before reaching the
     warehouse.
   - A built-in flood control guard automatically drops messages if a chat
     exceeds 200 messages in a 60-second window.

______________________________________________________________________

## Step 3: Configure the LLM Backend (`llm`)

`xmpp-chat-summary` communicates with any backend compatible with OpenAI's
`/v1/chat/completions` REST endpoint.

### Option A: Local `llama.cpp` Server (Default & Recommended)

Using a local [`llama.cpp`](https://github.com/ggerganov/llama.cpp) server
ensures maximum privacy—no chat data ever leaves your computer.

1. Start your local `llama-server`:

   ```bash
   llama-server \
     -m /path/to/models/your-model.gguf \
     --host 127.0.0.1 \
     --port 8080 \
     -c 8192
   ```

2. Configure the `llm` block in `config.yaml`:

   ```yaml
   llm:
     backend: openai
     base_url: http://localhost:8080/v1
     api_key: llama           # llama-server accepts any dummy key
     model: default           # or your loaded model alias
     max_context_tokens: 8192 # Model context window
     max_output_tokens: 1024  # Max tokens for the summary response
     temperature: 0.2         # Low temperature ensures factual summaries
   ```

### Option B: Local Ollama

If you run Ollama locally:

1. Pull your preferred instruction-tuned model:

   ```bash
   ollama pull llama3.2
   ```

2. Configure `config.yaml`:

   ```yaml
   llm:
     backend: openai
     base_url: http://localhost:11434/v1
     api_key: ollama
     model: llama3.2
     max_context_tokens: 8192
     max_output_tokens: 1024
     temperature: 0.2
   ```

### Option C: Remote OpenAI API

If using the official OpenAI API or a compatible hosted provider:

```yaml
llm:
  backend: openai
  base_url: https://api.openai.com/v1
  api_key: env:OPENAI_API_KEY
  model: gpt-4o-mini
  max_context_tokens: 16384
  max_output_tokens: 1024
  temperature: 0.2
```

### Context Budgeting & Token Limits

- **`max_context_tokens`**: Must be $\\ge 256$ (default `8192`). The summarizer
  estimates token counts (approximately 4 characters per token). When
  conversations exceed the context window,
  [`xmpp_chat_summary.llm.chunking`](../src/xmpp_chat_summary/llm/chunking.py)
  splits the logs into chronological chunks and performs a Map-Reduce synthesis.
- **`max_output_tokens`**: Must be $\\ge 16$ (default `1024`). Allocates the
  token budget reserved for generating the summary report.
- **`temperature`**: Recommended between `0.1` and `0.3` to keep summaries
  factual and prevent hallucinations.

______________________________________________________________________

## Step 4: Configure Storage Warehouse (`storage`)

The storage section defines where the local SQLite database is stored:

```yaml
storage:
  database_path: ~/.local/share/xmpp-summary/messages.db
```

- **Path Expansion**: Supports standard tilde expansion (`~`). The parent
  directory is created automatically on startup.
- **Database Features**: The SQLite warehouse runs with Write-Ahead Logging
  (`PRAGMA journal_mode=WAL`), enforces stanza deduplication (`XEP-0359` stanza
  IDs and payload hashes), and maintains a full-text search index (`FTS5`).

______________________________________________________________________

## Step 5: Configure Scheduling and Delivery (`schedule`)

The `schedule` section governs daily briefing execution and reporting
destinations when running in daemon mode:

```yaml
schedule:
  # Daily scheduled summary time (24h format HH:MM)
  daily_summary_time: 08:00

  # Standard IANA timezone
  time_zone: UTC

  # Delivery targets
  deliver_via_xmpp: true
  save_to_markdown: true
  markdown_dir: ~/.local/share/xmpp-summary/reports

  # Daemon background reconciliation
  sync_interval_minutes: 60
  max_messages_per_run: 5000
```

| Field                   | Description                                                                                                      |
| :---------------------- | :--------------------------------------------------------------------------------------------------------------- |
| `daily_summary_time`    | Time of day to run the daily summary in `HH:MM` 24-hour format (e.g. `"08:00"`).                                 |
| `time_zone`             | Valid IANA timezone name (e.g., `"UTC"`, `"America/New_York"`, `"Europe/Berlin"`).                               |
| `deliver_via_xmpp`      | When `true`, sends the summary digest directly to `xmpp.user_primary_jid`.                                       |
| `save_to_markdown`      | When `true`, saves the summary report as a dated `.md` file in `markdown_dir`.                                   |
| `markdown_dir`          | Directory where markdown files (e.g., `2026-10-10.md`) are saved.                                                |
| `sync_interval_minutes` | Interval in minutes between periodic MAM catch-up checks to capture any messages missed during network dropouts. |

______________________________________________________________________

## Step 6: Environment Variables & Secret Precedence

`xmpp-chat-summary` provides two complementary ways to inject sensitive
credentials and override settings without modifying YAML files.

### 1. `env:` References Inside YAML

Any string value starting with `env:` is dynamically resolved from the
corresponding environment variable at runtime:

```yaml
xmpp:
  password: env:XMPP_PASSWORD
llm:
  api_key: env:LLM_API_KEY
```

```bash
export XMPP_PASSWORD="mySecretPassword123"
export LLM_API_KEY="sk-..."
```

### 2. Global Section Overrides (`XMPP_SUMMARY_<SECTION>_<FIELD>`)

You can override any configuration field by exporting an environment variable
with the prefix `XMPP_SUMMARY_`, followed by the uppercase section name and
uppercase field name:

```bash
# Override XMPP settings
export XMPP_SUMMARY_XMPP_PASSWORD="override-password"
export XMPP_SUMMARY_XMPP_PORT=5223
export XMPP_SUMMARY_XMPP_USE_SSL=true

# Override LLM settings
export XMPP_SUMMARY_LLM_BASE_URL="http://localhost:8080/v1"
export XMPP_SUMMARY_LLM_MODEL="llama-3.1-8b"

# Override Schedule settings
export XMPP_SUMMARY_SCHEDULE_DAILY_SUMMARY_TIME="09:30"
export XMPP_SUMMARY_SCHEDULE_TIME_ZONE="UTC"
```

### Precedence Order

When resolving configuration, values are evaluated in the following priority
(highest to lowest):

1. Environment overrides (`XMPP_SUMMARY_<SECTION>_<FIELD>`)
2. `env:` variable expansion in YAML (`env:VAR_NAME`)
3. Static values in `config.yaml`
4. Default Pydantic field values

______________________________________________________________________

## Step 7: Verifying and Testing the Configuration

Before starting background monitoring, test each subsystem using the CLI
commands provided by [`xmpp_chat_summary.cli`](../src/xmpp_chat_summary/cli.py).

### 7.1 Validate Configuration File Syntax

Run the `config validate` command to verify that your configuration parses
correctly and displays resolved settings:

```bash
xmpp-summary config validate
```

*Expected output:*

```text
Configuration valid: ~/.config/xmpp-summary/config.yaml
                             Resolved configuration
┌────────────────────────────────┬─────────────────────────────────────────────┐
│ xmpp.jid                       │ alice@example.com/summarizer                │
│ xmpp.password                  │ ***                                         │
│ xmpp.port                      │ 5222                                        │
│ xmpp.use_ssl                   │ False                                       │
│ xmpp.user_primary_jid          │ alice@example.com                           │
│ llm.backend                    │ openai                                      │
│ llm.base_url                   │ http://localhost:8080/v1                    │
│ llm.model                      │ default                                     │
│ storage.database_path          │ ~/.local/share/xmpp-summary/messages.db     │
│ schedule.daily_summary_time    │ 08:00                                       │
│ schedule.time_zone             │ UTC                                         │
└────────────────────────────────┴─────────────────────────────────────────────┘
```

> [!TIP]
> Notice that `xmpp.password` is automatically masked (`***`) for security.

### 7.2 Test LLM Server Connectivity

Run `test-llm` to send a test request to your configured LLM endpoint, verify
the model is accessible, and measure network latency:

```bash
xmpp-summary test-llm
```

*Expected output:*

```text
LLM server check
┌──────────────────┬──────────────────────────┐
│ Base URL         │ http://localhost:8080/v1 │
│ Configured model │ default                  │
│ Model available  │ yes                      │
│ Available models │ default, llama-3.1-8b    │
│ Latency          │ 82 ms                    │
│ Sample response  │ ok                       │
└──────────────────┴──────────────────────────┘
```

### 7.3 Test Historical XMPP Synchronization (MAM)

Verify XMPP server credentials and archive access by synchronizing messages from
the past 24 hours:

```bash
xmpp-summary sync --since "24 hours ago"
```

*Expected output:*

```text
MAM sync complete
┌────────────────────┬───────┐
│ Metric             │ Value │
├────────────────────┼───────┤
│ New messages       │ 42    │
│ Duplicates skipped │ 0     │
│ Total stored       │ 42    │
│ Flood-filtered     │ 0     │
└────────────────────┴───────┘
```

### 7.4 Inspect Database Warehouse Status

Check stored message counts and monitored chat rooms:

```bash
xmpp-summary status
```

### 7.5 Test Summarization Pipeline

Perform a dry run of the summarizer on recent messages and print the result
directly in your terminal:

```bash
xmpp-summary summarize --since "24 hours ago" --format terminal
```

To test saving to Markdown and sending an XMPP digest:

```bash
xmpp-summary summarize --since "24 hours ago" --format markdown --send-xmpp
```

______________________________________________________________________

## Step 8: Running in Production (Systemd Service)

Once validated, run the daemon continuously to capture live Message Carbons,
monitor MUCs, and deliver scheduled briefings.

### Running in Foreground

To test daemon execution interactively:

```bash
xmpp-summary daemon
```

While running, the daemon accepts interactive commands from your primary JID
(`user_primary_jid`):

- `/status` — View connection state, message counts, and flood statistics.
- `/summary` — Trigger an immediate on-demand summary of recent chats.
- `/catchup` — Trigger a MAM archive reconciliation.
- `/help` — List available commands.

### Setting up a Systemd User Service

To ensure the daemon runs automatically upon system startup, create a systemd
user unit:

1. Create the unit file:

   ```bash
   mkdir -p ~/.config/systemd/user
   cat << 'EOF' > ~/.config/systemd/user/xmpp-summary.service
   [Unit]
   Description=Privacy-First XMPP Chat Monitor and LLM Summarizer
   After=network.target

   [Service]
   Type=simple
   Environment=XMPP_PASSWORD=your_xmpp_password_here
   ExecStart=xmpp-summary daemon --config %h/.config/xmpp-summary/config.yaml
   Restart=on-failure
   RestartSec=15

   [Install]
   WantedBy=default.target
   EOF
   ```

   *(Note: Ensure `xmpp-summary` is in your user `PATH`, or provide the full
   path to your environment's executable, e.g. `%h/.local/bin/xmpp-summary`)*

2. Reload systemd, enable, and start the service:

   ```bash
   systemctl --user daemon-reload
   systemctl --user enable --now xmpp-summary.service
   ```

3. Check service status and live logs:

   ```bash
   systemctl --user status xmpp-summary.service
   journalctl --user -u xmpp-summary.service -f
   ```

______________________________________________________________________

## Troubleshooting Guide

| Issue                                                  | Likely Cause                                                                         | Solution                                                                                                                                                                             |
| :----------------------------------------------------- | :----------------------------------------------------------------------------------- | :----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **`Configuration error: No configuration file found`** | Config file does not exist at default location `~/.config/xmpp-summary/config.yaml`. | Copy `config.example.yaml` to `~/.config/xmpp-summary/config.yaml` or pass `-c /path/to/config.yaml`.                                                                                |
| **`Authentication failed` / `not-authorized`**         | Invalid XMPP username or password.                                                   | Check `xmpp.jid` and ensure `XMPP_PASSWORD` environment variable is exported or set in `config.yaml`.                                                                                |
| **`Connection refused` on port 5222 or 5223**          | Mismatched port and TLS settings or incorrect server hostname.                       | For STARTTLS use `port: 5222` with `use_ssl: false`. For direct TLS use `port: 5223` with `use_ssl: true`. Specify `xmpp.server` if domain does not resolve directly to your server. |
| **Missing 1-to-1 messages in live daemon**             | Carbons (XEP-0280) not receiving traffic.                                            | Ensure `xmpp.jid` uses a dedicated resource (e.g. `/summarizer`). Verify the XMPP server (Prosody/ejabberd) has `mod_carbons` enabled.                                               |
| **`LLM check failed: LLM server ... unreachable`**     | Local LLM server (`llama-server`, Ollama) is not running or URL is incorrect.        | Verify `llama-server` or Ollama is running and accessible at `curl http://localhost:8080/v1/models` or `curl http://localhost:11434/v1/models`.                                      |
| **`daily_summary_time must be HH:MM`**                 | Invalid time format in `schedule.daily_summary_time`.                                | Format must strictly be `"HH:MM"` in 24-hour time with leading zero (e.g., `"08:00"`, `"23:30"`).                                                                                    |
| **`UnknownTimeZoneError`**                             | Invalid timezone string in `schedule.time_zone`.                                     | Provide a valid standard IANA timezone such as `"UTC"`, `"Europe/London"`, or `"America/New_York"`.                                                                                  |

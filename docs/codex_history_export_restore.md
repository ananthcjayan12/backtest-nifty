# Codex Chat History Transfer (Export/Import)

This setup uses standalone command names to avoid confusion with normal `codex` CLI commands.

## Commands

- `codex-history-export [destination_dir]`
  - Shows thread list from latest to oldest.
  - Lets you select specific thread numbers (or `all`).
  - Creates a timestamped export folder and zip.
- `codex-history-import [export_folder_or_zip]`
  - If path is given: imports that folder/zip.
  - If path is omitted: shows available exports (latest to oldest) and lets you pick one.
  - Always creates an automatic safety backup before import.

## Export flow

1. Reload shell:
   - `source ~/.zshrc`
2. Run export:
   - `codex-history-export ~/Desktop`
3. In the selector, choose thread numbers like `1,2,5` or type `all`.
4. Note output paths printed at the end:
   - `codex-chat-history-export-YYYY-MM-DD_HH-MM-SS/`
   - `codex-chat-history-export-YYYY-MM-DD_HH-MM-SS.zip`

## Import flow (same machine, another account)

1. Close Codex app/terminal sessions.
2. Sign in to target Codex account once, then close Codex.
3. Run import either way:
   - Picker mode: `codex-history-import`
   - Direct path: `codex-history-import /path/to/codex-chat-history-export-<timestamp>.zip`
4. Script auto-creates backup at:
   - `~/.codex.backup-before-import-YYYY-MM-DD_HH-MM-SS`
5. Reopen Codex and verify threads.

## What gets exported

- Primary conversation files:
  - `~/.codex/sessions/**/rollout-*.jsonl`
  - `~/.codex/archived_sessions/rollout-*.jsonl`
- Thread index:
  - `~/.codex/session_index.jsonl`
- Optional local metadata for parity:
  - `logs_2.sqlite*`
  - `state_5.sqlite*`

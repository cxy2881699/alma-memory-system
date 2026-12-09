# Drafts System Implementation

The drafts system provides a two-phase memory formation process: immediate draft creation during the day, followed by nightly understanding that settles or cancels drafts based on broader context.

## Overview

When drafts are enabled (`settings.drafts.enabled = true`):

1. **Extraction** (day): Conversation turns → drafts in `drafts.db` ✅ memory not yet in formal repository
2. **Explicit** (day): User's explicit `remember()` → drafts ✅ immediate Git commit for the raw turn
3. **Nightly understanding** (night): Model decides which drafts become formal memories
4. **Recovery** (disaster): Lost drafts.db → reconstruct from Git's raw turns

## Components

### 1. Draft Storage (`memhub/drafts.py`)

- `DraftStore`: SQLite database for pending drafts
  - `drafts` table: draft memories, entities, episodes, relations
  - `turns` table: tracks which conversation turns have been processed
- Each draft has `night_id=""` when pending, set to a night ID when settled, or `"cancelled"` when rejected
- Key methods:
  - `add()`: Create new drafts from a batch
  - `pending()`: Get drafts awaiting nightly understanding
  - `settle()`: Mark drafts as handled by a specific night
  - `cancel_user_drafts()`: Withdraw user's drafts for undo
  - `search()`: FTS search across pending drafts

### 2. Cognitive Layer (`memhub/cognitive.py`)

**Two-phase commit pattern:**

```python
if self.drafting():
    return self._stage(changes, ...)  # → drafts.db only
else:
    return self._save(changes, ...)   # → repository + Git + index
```

**Key methods:**

- `_stage()`: Write proposed changes to drafts.db; formal repository stays unchanged
- `_save()`: Full cognitive commit → repository + Git + index
- `nightly_understanding()`: The night job that settles or cancels pending drafts
- `_commit_drafts()`: Convert settled drafts into a cognitive commit
- `recover_drafts()`: Reconstruct drafts from raw turns in Git after drafts.db loss

**Recovery logic:**

```python
handled = processed_keys(repository) | drafts.turn_keys()
gone = _deprecated_events()
for event in repository.list_events():
    if event.key not in handled and event.event_id not in gone:
        if event.kind == "explicit":
            # Rebuild the memory from the user's words
            _stage(_remember_changes(event), ...)
        else:
            # Re-extract the conversation turn
            runtime.enqueue("extract", {..., "recover": iso_now()})
```

### 3. Prompts (`memhub/prompts/night.md`)

The nightly understanding prompt receives:
- `DRAFTS`: Today's pending drafts (from extraction + explicit + corrections)
- `KNOWN_MEMORIES`: Existing formal memories that could conflict or overlap

Returns decisions:
- `settle`: Draft becomes a formal memory
- `cancel`: Draft is rejected (reason provided)

**Judgment principles:**
- User operations (`explicit`, `correct`, `forget`) → usually settle
- Extracted drafts → scrutinize for context misunderstanding
- Duplicate content → keep the most complete one, cancel others
- Vague generalizations → cancel

### 4. Hub Integration (`memhub/hub.py`)

```python
def recover_drafts() -> dict[str, int]:
    return cognition.recover_drafts()

async def nightly_understanding(dry_run: bool = False) -> dict[str, Any]:
    return await cognition.nightly_understanding(dry_run=dry_run)
```

### 5. CLI (`memhub/cli.py`)

```bash
memhub recover-drafts [--json]
memhub night [--json]
```

## Flow Examples

### Normal Day → Night Cycle

```
10:00 User: "我用 pnpm"
      → extract enqueued
      → process_pending() → draft_1 staged to drafts.db
      → Git commit: raw turn only

14:00 User: hub.remember("用户对青霉素过敏")
      → draft_2 staged to drafts.db
      → Git commit: raw turn only

22:00 Nightly understanding runs:
      - draft_1: cancel (提取可能误解上下文)
      - draft_2: settle (用户显式记录，优先确认)
      → cognitive commit: 1 formal memory
      → draft_1.night_id = "cancelled"
      → draft_2.night_id = "night_2024-12-08"
```

### Disaster Recovery

```
drafts.db deleted or corrupted
↓
hub.recover_drafts()
↓
Scan Git for turns:
  - Processed by cognitive commits? → skip
  - Recorded in remaining drafts.db? → skip
  - Otherwise → re-stage
↓
Explicit turns → rebuild from user's words
Conversation turns → enqueue for re-extraction
↓
Next night settles the recovered drafts
```

## Model Changes

### `CognitiveCommit` (`memhub/models.py`)

```python
kind: Literal["extract", "explicit", "consolidate", "revise", "night"]
```

Added `"night"` to represent nightly understanding commits.

### `SourceEvent.kind`

Already supported `"explicit"` for user's remember() calls vs regular conversation.

## Tests (`tests/test_drafts.py`)

12 tests covering:
1. Basic draft lifecycle (extraction → staging → settling)
2. User corrections (revise, deprecate, undo)
3. Draft search
4. Recovery from lost drafts.db
5. Nightly understanding (settle vs cancel decisions)

## Configuration

```json
{
  "settings": {
    "drafts": {
      "enabled": true
    }
  }
}
```

When enabled:
- `cognition.drafting()` → `True`
- Extraction and explicit remember → `_stage()` instead of `_save()`
- Nightly job becomes essential (otherwise drafts accumulate forever)

## Future Enhancements

1. **Scheduled nightly job**: Trigger nightly_understanding() automatically at a configured time
2. **Draft expiration**: Auto-cancel drafts older than N days if never settled
3. **Confidence scoring**: Track model confidence in nightly decisions
4. **Batch analytics**: Report on settle/cancel rates, common rejection reasons
5. **Interactive review**: Let users review nightly decisions before final commit

## Migration Path

**Existing deployments:**
- Drafts default to `enabled: false` → no behavior change
- Enable via `memhub config settings.drafts.enabled true`
- First night after enabling: processes all pending drafts (or none if starting fresh)

**New deployments:**
- Recommend enabling drafts from the start
- Schedule nightly understanding as a cron job or manual trigger

# Frequently Asked Questions

## General

### What is Alma Memory System?

Alma is a local-first memory hub that all your AI agents (Claude Code, Codex, Cursor, etc.) can share. Instead of each agent having its own isolated memory, they all read from and write to one shared graph-powered memory stored in your own GitHub repository.

### Why do I need this?

If you use multiple AI agents or work across multiple sessions, you've probably experienced:
- Repeating the same project context to different agents
- Agents forgetting decisions made in previous sessions
- Inconsistent conventions between different tools

Alma solves this by giving all agents access to the same memory, automatically.

### Is this free?

Alma itself is free and open source (CC BY-NC 4.0 for non-commercial use). However, you need:
- A model provider for memory understanding (Volcengine Ark, DeepSeek, OpenAI, or borrow your Claude Code/Codex subscription)
- Optionally, an embedding provider (included with some model providers, or use local Ollama for free)

### What's the difference between Alma and agent-native memory features?

| Feature | Native Agent Memory | Alma |
|---------|-------------------|------|
| Shared across agents | ❌ Each agent has its own | ✅ All agents share one memory |
| Local-first | ❌ Usually cloud-based | ✅ Local Neo4j, your GitHub |
| Inspectable | ❌ Black box | ✅ Full console, every memory viewable |
| Entity linking | ❌ Text-based | ✅ Graph with entities and relations |
| Write-time understanding | ❌ Just append | ✅ Add/confirm/update/supersede/dispute |
| Cross-device | ❌ Cloud lock-in | ✅ Syncs via your GitHub |

## Installation & Setup

### What are the system requirements?

- **Python**: 3.12 or higher
- **Git**: For memory repository
- **Neo4j**: Installed automatically (Docker recommended, or downloaded Neo4j + Java 21)
- **Storage**: ~500 MB for Neo4j + your memory data
- **OS**: macOS (tested), Linux (tested), Windows (should work, not extensively tested)

### Do I need Docker?

No, but it's recommended. If Docker is available, Neo4j runs as a container. Otherwise, Alma downloads Neo4j Community and Java 21 into `~/.agent-memory/runtime` (about 300 MB).

### Can I use my existing Neo4j instance?

Yes! Use `mem db connect --uri bolt://...` to connect to your own Neo4j instance.

### How do I uninstall?

```bash
# Stop the service
mem service uninstall

# Stop Neo4j
mem db stop

# Remove everything
rm -rf ~/.agent-memory

# Restore agent configs from backups
ls ~/.agent-memory-backups/
```

Agent configuration backups are automatically created before installation.

## Usage

### How much does memory extraction cost?

Memory extraction happens asynchronously after each turn. Using DeepSeek or Volcengine Ark, typical cost is ~$0.001-0.005 per turn (depending on turn length). The nightly consolidation pass costs ~$0.01-0.05.

For a heavy user (100 turns/day), that's roughly **$0.50-1.00/day** with cost-effective models.

### How does Alma know what to remember?

The memory extraction model analyzes each conversation turn along with related existing memories and decides:
- **Add**: New information not previously known
- **Confirm**: Reinforces existing memory
- **Update**: Partial change to existing memory
- **Supersede**: Completely replaces old memory
- **Dispute**: Contradicts existing memory (both are kept, flagged)

Every memory includes a verbatim quote as evidence.

### Can I control what gets captured?

Yes, several ways:

1. **Privacy markers** (`.agent-memory.json`):
   - `"privacy": "off"` - Don't capture at all
   - `"privacy": "local"` - Capture but never push to GitHub

2. **Explicit commands**:
   ```bash
   mem forget <memory-id>  # Deprecate a memory
   mem forget-event <event-id>  # Deprecate entire turn
   ```

3. **Secret redaction**: Common secret formats are automatically redacted

### How do I search my memories?

```bash
# Command line
mem recall "payment integration"

# Or use the console
mem ui  # Then go to Memories tab
```

### How accurate is recall?

Alma uses three routes for recall:
- **Full-text search**: Exact keyword matching
- **Vector search**: Semantic similarity
- **Graph traversal**: Entity and relation-based

Hits from multiple routes are ranked higher, so both exact matches and semantically similar memories surface.

## Privacy & Security

### Where is my data stored?

1. **Local Neo4j** (127.0.0.1 only): Working store for fast queries
2. **Local Git repository** (~/.agent-memory/repo by default): Complete archive
3. **Your private GitHub repository**: Synced copy (optional but recommended)

Your data never touches Alma's servers because there aren't any.

### Is my data sent to AI providers?

Only for memory extraction:
- **Turn content** is sent to your chosen model provider for understanding
- **Embeddings** are computed for semantic search
- **Secrets are redacted** before sending

For privacy-sensitive folders, use `"privacy": "local"` to only use local models, or `"privacy": "off"` to disable capture entirely.

### What about secrets in conversations?

Alma automatically redacts common secret patterns:
- API keys (Bearer tokens, `sk-...`, etc.)
- Private keys (SSH, PGP)
- JWT tokens
- Database connection strings with passwords

However, pattern-based redaction isn't perfect. For sensitive work:
1. Use `"privacy": "local"` or `"privacy": "off"`
2. Review captures in the console
3. If a secret was captured, rotate it and use `mem forget-event`

### Can I delete my data?

Yes, but understand what "delete" means:

- `mem forget <memory-id>`: **Deprecates** (marks as inactive), doesn't delete from Git history
- Deleting from Git history requires `git filter-branch` or similar (affects all clones)
- **True deletion** from GitHub requires force-push (breaks other devices' sync)

For true privacy, use `"privacy": "local"` from the start.

## Agents & Integration

### Which agents are supported?

| Agent | Status | Notes |
|-------|--------|-------|
| Claude Code | ✅ Fully supported | |
| Codex | ✅ Fully supported | Run `/hooks` once to trust hooks |
| Cursor | ✅ Supported | Recall arrives at first tool call |
| OpenClaw | ✅ Supported | Via plugin |
| DeepSeek Harness | 🧪 Experimental | Needs profile changes |
| Your own agent | ✅ Via HTTP API | See [HOOK_PROTOCOL.md](docs/HOOK_PROTOCOL.md) |

### How do I add a new agent?

If the agent supports hooks/plugins, use the HTTP API:

1. `mem connect generic --name my-agent` to get a token
2. Call `POST /v1/hook/recall` before each turn
3. Call `POST /v1/turns` after each turn

See [EXAMPLES.md](EXAMPLES.md) for code examples.

### Can I use Alma with Aider, Windsurf, or other tools?

Not yet out of the box, but contributions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) for integration guidelines.

## Troubleshooting

### Capture isn't working

```bash
# Check if service is running
mem status

# Check if agent is configured
mem ui  # Go to Agents tab

# Check if conversations are appearing
mem ui  # Go to Activity → Conversations tab

# Full diagnostic
mem doctor
```

### Recall isn't working / No memories returned

1. **Check if Neo4j is running**: `mem db status`
2. **Check if Neo4j is caught up**: `mem db status` (look for watermark)
3. **Rebuild if needed**: `mem rebuild`
4. **Check if embeddings are configured**: `mem model test embedding`

### Neo4j won't start

```bash
# Check status
mem db status

# Try stopping and starting
mem db stop
mem db start

# Check logs
tail -f ~/.agent-memory/logs/memhub.log

# Reinstall Neo4j
mem db install --force
```

### Memory extraction is slow

Memory extraction runs asynchronously in the background and doesn't block the agent. However, if it's too slow:

1. Use a faster model (DeepSeek v3 or Qwen)
2. Check network latency to your model provider
3. Use a local model (Ollama) if privacy allows

### Git sync failed

```bash
# Check repository status
mem status

# Check Git configuration
cd ~/.agent-memory/repo
git remote -v

# Manual sync
mem sync

# Check logs
tail -f ~/.agent-memory/logs/memhub.log
```

## Performance

### How much disk space does Alma use?

- **Neo4j database**: 100-500 MB (grows with memories)
- **Git repository**: 50-200 MB (compressed, grows over time)
- **Neo4j runtime** (if not using Docker): ~300 MB (one-time)

### How fast is recall?

Typical recall (finding 5-10 relevant memories) takes **50-150ms** because all indexes are local.

### How many memories can Alma handle?

Tested with 10,000+ memories. Beyond that, consider:
- Periodic consolidation (Alma does this nightly)
- Deprecating old memories
- Using project-specific memory scopes

### Does Alma slow down my agent?

Recall adds 50-150ms before each turn (local query). Capture happens asynchronously after the turn, so it doesn't block the agent.

## Advanced

### Can I customize extraction prompts?

Yes:

```bash
# Export default prompts
mem prompts export

# Edit ~/.agent-memory/prompts/extract.txt
# Restart service to apply
mem service stop && mem service start
```

### Can I use multiple devices with the same memory?

Yes! Each device:
1. Clones the same GitHub repository during setup
2. Pulls updates every 4 hours automatically
3. Pushes after nightly consolidation

Devices sync through your private GitHub repository.

### Can I migrate from another memory system?

There's no built-in migration, but you can:

1. Export from the old system (if possible)
2. Import into Alma using `mem remember` for each item
3. Or use the HTTP API to bulk-import with proper structure

### How do I backup my memory?

Your memory is already backed up in multiple places:
- Local Git repository
- GitHub (if configured)

For additional backup:

```bash
# Backup Git repository
cp -r ~/.agent-memory/repo ~/backups/alma-memory-$(date +%Y%m%d).git

# Backup Neo4j (while running)
mem ui  # Go to Maintenance → Backup
```

### Can I use Alma commercially?

The license (CC BY-NC 4.0) permits non-commercial use only. For commercial use, please contact the project maintainers.

## Contributing

### How can I contribute?

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines. We especially welcome:
- New agent integrations
- Bug reports and fixes
- Documentation improvements
- Performance optimizations

### I found a security issue

Please report security issues privately to the security contact in [SECURITY.md](SECURITY.md), not via public issues.

## Still have questions?

- Check the [documentation](README.md)
- Search [existing issues](https://github.com/cxy2881699/alma-memory-system/issues)
- Open a [new issue](https://github.com/cxy2881699/alma-memory-system/issues/new/choose) with the "question" label

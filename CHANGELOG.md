# Changelog

All notable changes to Alma Memory System will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Planned
- Finer entity disambiguation using activation and co-occurrence
- Image memories support
- Automatic lesson learning from corrections
- Paged loading for very large graphs

## [0.3.0] - 2024-12-16

### Added
- Initial public release
- Local-first memory hub shared by multiple AI agents
- Support for Claude Code, Codex, Cursor, OpenClaw, and DeepSeek Harness
- Write-time memory understanding with entity resolution
- Three-route recall (full-text + vector + graph)
- Episode memory for multi-turn processes
- Nightly consolidation (merge, distill, expire, review)
- Local Neo4j integration with auto-installation
- Git-based memory archive with GitHub sync
- Privacy markers (`off`, `local`) for sensitive folders
- Local web console at http://127.0.0.1:8787/admin
- Multi-provider support (Volcengine Ark, DeepSeek, Qwen, OpenAI, Ollama)
- Borrowed CLI providers (Claude Code, Codex subscriptions)
- Chinese and English mixed tokenization
- Secret redaction for common formats
- Project-aware memory scoping
- Cross-device sync via GitHub
- Complete CLI tool (`mem`)

### Security
- Admin API restricted to localhost (127.0.0.1)
- Host header validation prevents DNS rebinding
- Credentials isolated from memory repository
- Random Neo4j passwords in local secret store
- Admin token rotation support

## [0.2.0] - Internal

### Added
- Core memory graph implementation
- Entity extraction and linking
- Basic recall system
- Initial integrations with Claude Code and Codex

## [0.1.0] - Internal

### Added
- Project foundation
- Basic architecture design
- Proof of concept

---

[Unreleased]: https://github.com/cxy2881699/alma-memory-system/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/cxy2881699/alma-memory-system/releases/tag/v0.3.0

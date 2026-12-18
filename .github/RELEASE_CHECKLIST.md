# GitHub Release Checklist

Use this checklist when preparing a new release of Alma Memory System.

## Pre-Release (1-2 weeks before)

- [ ] Create a release branch: `git checkout -b release/v0.x.0`
- [ ] Update version numbers:
  - [ ] `memhub/__init__.py` → `__version__`
  - [ ] `pyproject.toml` → `version`
  - [ ] README.md badges
  - [ ] README.zh-CN.md badges
- [ ] Update CHANGELOG.md:
  - [ ] Move items from `[Unreleased]` to new version section
  - [ ] Add release date
  - [ ] Add comparison links at bottom
- [ ] Run full test suite: `pytest tests/ -v`
- [ ] Run validation: `python scripts/validate_release.py`
- [ ] Test installation from scratch:
  ```bash
  python3.12 install/bootstrap.py /tmp/test-install
  /tmp/test-install/.venv/bin/mem setup
  ```
- [ ] Update documentation:
  - [ ] README.md (new features, breaking changes)
  - [ ] README.zh-CN.md (keep in sync)
  - [ ] FAQ.md (new questions)
  - [ ] EXAMPLES.md (new examples)
- [ ] Security review:
  - [ ] No hardcoded credentials
  - [ ] Dependencies are up-to-date
  - [ ] Run `pip-audit` or `safety check`
- [ ] Performance check:
  - [ ] Recall latency < 150ms
  - [ ] Memory extraction completes < 10s
  - [ ] Neo4j memory usage reasonable

## Release Day

- [ ] Merge release branch to main
- [ ] Create Git tag: `git tag -a v0.x.0 -m "Release v0.x.0"`
- [ ] Push tag: `git push origin v0.x.0`
- [ ] Create GitHub Release:
  - [ ] Copy CHANGELOG entry as release notes
  - [ ] Mark as pre-release if beta/alpha
  - [ ] Upload any binaries if applicable
- [ ] Publish to PyPI (if applicable):
  ```bash
  python -m build
  twine upload dist/*
  ```
- [ ] Verify installation works:
  ```bash
  pip install agent-memory-hub==0.x.0
  mem --version
  ```
- [ ] Update documentation website (if applicable)
- [ ] Announce release:
  - [ ] GitHub Discussions
  - [ ] Twitter/X
  - [ ] Reddit (r/LocalLLaMA, etc.)
  - [ ] Discord/Slack communities
  - [ ] Blog post (if applicable)

## Post-Release

- [ ] Monitor for issues:
  - [ ] Check GitHub Issues
  - [ ] Check Discussion posts
  - [ ] Monitor installation reports
- [ ] Update project roadmap
- [ ] Create milestone for next version
- [ ] Prepare hotfix process if needed
- [ ] Update any dependent projects
- [ ] Archive old documentation versions

## Hotfix Process (if needed)

If a critical bug is found after release:

- [ ] Create hotfix branch from tag: `git checkout -b hotfix/v0.x.1 v0.x.0`
- [ ] Fix the issue
- [ ] Update version to 0.x.1
- [ ] Update CHANGELOG.md
- [ ] Test the fix
- [ ] Merge to main
- [ ] Tag as v0.x.1
- [ ] Release following "Release Day" steps
- [ ] Backport to develop branch if needed

## Version Numbering

Follow Semantic Versioning (semver):

- **Major (1.0.0)**: Breaking changes, incompatible API changes
- **Minor (0.x.0)**: New features, backward-compatible
- **Patch (0.0.x)**: Bug fixes, backward-compatible

For pre-1.0 releases:
- Breaking changes can happen in minor versions
- Clearly document breaking changes in CHANGELOG

## Breaking Changes Checklist

If this release contains breaking changes:

- [ ] Document migration path in CHANGELOG
- [ ] Provide migration script if possible
- [ ] Update all examples
- [ ] Consider deprecation period for removed features
- [ ] Announce well in advance (1-2 versions ahead)

## Communication Templates

### Release Announcement (GitHub Discussion)

```markdown
# Alma v0.x.0 Released 🚀

We're excited to announce the release of Alma Memory System v0.x.0!

## 🎉 What's New

- Feature 1: Description
- Feature 2: Description
- Bug fixes and improvements

## 📦 Installation

```bash
pip install --upgrade agent-memory-hub
```

## 📖 Full Changelog

See [CHANGELOG.md](link) for complete details.

## 🙏 Thanks

Thanks to all contributors who made this release possible!

Report issues: [GitHub Issues](link)
```

### Social Media Template

```
🚀 Alma Memory System v0.x.0 is out!

✨ New: [Key feature]
🐛 Fixed: [Major bug fix]
⚡ Improved: [Performance improvement]

One memory, shared by all your AI agents.

Install: pip install agent-memory-hub
Docs: github.com/cxy2881699/alma-memory-system

#AI #AIAgent #Memory #OpenSource
```

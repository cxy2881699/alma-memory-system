# Contributing to Alma Memory System

Thank you for your interest in contributing to Alma! This document provides guidelines for contributing to the project.

## Code of Conduct

This project follows the [Contributor Covenant Code of Conduct](CODE_OF_CONDUCT.md). By participating, you are expected to uphold this code.

## How Can I Contribute?

### Reporting Bugs

Before creating bug reports, please check the existing issues to avoid duplicates. When creating a bug report, include:

- **Clear title and description**
- **Steps to reproduce** the issue
- **Expected behavior** vs. actual behavior
- **Environment details**: OS, Python version, agent type (Claude Code/Codex/Cursor)
- **Logs** from `mem doctor` or `~/.agent-memory/logs/`
- **Screenshots** if applicable

### Suggesting Enhancements

Enhancement suggestions are tracked as GitHub issues. When creating an enhancement suggestion, include:

- **Clear use case** explaining the problem you're trying to solve
- **Proposed solution** with examples if possible
- **Alternative solutions** you've considered
- **Impact** on existing functionality

### Pull Requests

1. **Fork** the repository and create your branch from `main`
2. **Follow the coding style**:
   - Use Python 3.12+ features
   - Follow PEP 8 style guide
   - Write descriptive variable and function names
   - Add docstrings for public functions and classes
   - Keep functions focused (<50 lines typical)
   - Prefer immutability (create new objects, don't mutate)
3. **Add tests** for new functionality:
   - Minimum 80% test coverage required
   - Use pytest and follow AAA pattern (Arrange-Act-Assert)
   - Add both unit and integration tests
4. **Update documentation**:
   - Update README.md if adding features
   - Add docstrings to new functions
   - Update relevant docs/ files
5. **Commit messages** should follow conventional commits:
   ```
   <type>: <description>
   
   <optional body>
   ```
   Types: `feat`, `fix`, `refactor`, `docs`, `test`, `chore`, `perf`
6. **Test your changes**:
   ```bash
   pytest tests/
   mem doctor
   ```
7. **Submit the PR** with:
   - Clear title describing the change
   - Description explaining what and why
   - Link to related issues
   - Test plan showing what you tested

## Development Setup

```bash
# Clone your fork
git clone https://github.com/YOUR_USERNAME/alma-memory-system.git
cd alma-memory-system

# Create virtual environment
python3.12 -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install in development mode with dev dependencies
pip install -e ".[dev]"

# Run tests
pytest tests/

# Install and start local instance
mem setup
```

## Project Structure

```
memhub/
├── app.py           # HTTP API and background worker
├── hub.py           # Main facade
├── cognitive.py     # Memory understanding and entity resolution
├── recall.py        # Memory retrieval
├── graph.py         # Neo4j integration
├── repository.py    # Git archive management
├── model_gateway.py # LLM provider abstraction
├── cli.py           # Command-line interface
└── prompts/         # Extraction prompts
```

See [docs/PROJECT_SUMMARY.md](docs/PROJECT_SUMMARY.md) for detailed architecture.

## Testing Guidelines

- Write tests for all new features and bug fixes
- Follow the AAA pattern (Arrange-Act-Assert)
- Use descriptive test names: `test_recalls_entity_memories_when_mentioned()`
- Mock external dependencies (Neo4j, LLM calls, Git operations)
- Test both success and failure paths
- Run the full test suite before submitting

## Documentation

- Keep README.md up to date
- Document new CLI commands in `mem --help` output
- Add docstrings to public APIs following Google style:
  ```python
  def recall_memories(query: str, project_id: str) -> list[Memory]:
      """Recalls relevant memories for a query.
      
      Args:
          query: The search query text
          project_id: Project identifier for scoping
          
      Returns:
          List of Memory objects ranked by relevance
          
      Raises:
          ValueError: If query is empty
      """
  ```

## Areas for Contribution

We especially welcome contributions in these areas:

- **New agent integrations** (Windsurf, Aider, etc.)
- **Embedding providers** (more local models, cloud providers)
- **Performance optimizations** (recall speed, memory usage)
- **Test coverage** (especially integration tests)
- **Documentation** (tutorials, examples, translations)
- **Bug fixes** from the issue tracker

## Questions?

- Open an issue with the `question` label
- Check existing issues and documentation first

## License

By contributing, you agree that your contributions will be licensed under the [CC BY-NC 4.0 License](LICENSE).

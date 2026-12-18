# Development Guide

This guide is for contributors working on Alma Memory System itself.

## Development Environment Setup

### 1. Clone and Install for Development

```bash
git clone https://github.com/cxy2881699/alma-memory-system.git
cd alma-memory-system

# Create virtual environment
python3.12 -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install in editable mode with dev dependencies
pip install -e ".[dev]"
```

### 2. Install Pre-commit Hooks (Optional but Recommended)

```bash
pip install pre-commit
pre-commit install
```

### 3. Configure Your Local Instance

```bash
# Run setup wizard
mem setup

# Or use a separate test installation
python3.12 install/bootstrap.py ~/.agent-memory-dev
~/.agent-memory-dev/.venv/bin/mem setup
```

## Project Structure

```
agent-memory-v2/
├── memhub/              # Main package
│   ├── app.py          # HTTP API and worker
│   ├── hub.py          # Main facade
│   ├── cognitive.py    # Memory understanding
│   ├── recall.py       # Memory retrieval
│   ├── graph.py        # Neo4j integration
│   ├── repository.py   # Git operations
│   ├── cli.py          # Command-line interface
│   ├── prompts/        # Default prompts
│   ├── plugins/        # Agent plugins
│   └── static/         # Web console
├── tests/              # Test suite
├── docs/               # Documentation
├── install/            # Installation scripts
└── scripts/            # Development scripts
```

## Development Workflow

### Running Tests

```bash
# Run all tests
pytest

# Run specific test file
pytest tests/test_recall.py

# Run with coverage
pytest --cov=memhub --cov-report=html

# View coverage report
open htmlcov/index.html
```

### Running Linters

```bash
# Check code style
ruff check memhub/ tests/

# Format code
ruff format memhub/ tests/

# Type checking
mypy memhub/ --ignore-missing-imports
```

### Running the Service Locally

```bash
# Start the hub service
mem service start

# Or run directly for debugging
python -m memhub.app

# Check status
mem status

# View logs
tail -f ~/.agent-memory/logs/memhub.log
```

### Testing Changes to the Console

```bash
# The console is static files in memhub/static/
# Edit HTML/JS/CSS there

# Restart service to reload
mem service stop && mem service start

# Open console
mem ui
```

## Code Style Guidelines

### Python

- **PEP 8** compliant
- **Type hints** for all public functions
- **Docstrings** using Google style
- **Max line length**: 100 characters
- **Immutability**: Create new objects, don't mutate
- **Error handling**: Explicit error handling, don't swallow exceptions

Example:

```python
def recall_memories(
    query: str,
    project_id: str,
    max_items: int = 5
) -> list[Memory]:
    """Recalls relevant memories for a query.
    
    Args:
        query: The search query text
        project_id: Project identifier for scoping
        max_items: Maximum number of memories to return
        
    Returns:
        List of Memory objects ranked by relevance
        
    Raises:
        ValueError: If query is empty or max_items < 1
    """
    if not query:
        raise ValueError("Query cannot be empty")
    
    # Implementation...
```

### JavaScript (Console)

- **ES6+** features
- **Semicolons** required
- **Const** by default, **let** when reassignment needed
- **Functions**: Arrow functions for callbacks
- **Comments**: JSDoc for public APIs

## Testing Guidelines

### Test Structure

Use the AAA (Arrange-Act-Assert) pattern:

```python
def test_recall_filters_by_project():
    # Arrange
    hub = MemoryHub(repo_path="/tmp/test-repo")
    hub.capture_turn(
        session_id="test-session",
        project_id="project-a",
        content="User decided to use PostgreSQL"
    )
    
    # Act
    results = hub.recall(
        query="database",
        project_id="project-b"  # Different project
    )
    
    # Assert
    assert len(results) == 0, "Should not recall memories from other projects"
```

### Mocking

Use pytest fixtures for common setups:

```python
import pytest
from unittest.mock import Mock

@pytest.fixture
def mock_neo4j():
    """Mock Neo4j driver for testing without database."""
    driver = Mock()
    # Setup mock behavior
    return driver

def test_with_mock_neo4j(mock_neo4j):
    # Test using the mock
    pass
```

### Test Coverage Requirements

- **Minimum 80% coverage** for new code
- **100% coverage** for critical paths (security, data integrity)
- Tests for both success and failure cases
- Edge cases and error conditions

## Debugging

### Common Issues

**Service won't start:**
```bash
# Check if already running
mem status

# Check logs
tail -f ~/.agent-memory/logs/memhub.log

# Try stopping and restarting
mem service stop
mem service start
```

**Neo4j connection errors:**
```bash
# Check Neo4j status
mem db status

# Restart Neo4j
mem db stop && mem db start

# Check Neo4j logs
docker logs alma-neo4j  # If using Docker
# Or check ~/.agent-memory/data/neo4j/logs/
```

**Tests failing:**
```bash
# Clean test artifacts
rm -rf .pytest_cache/
rm -rf **/__pycache__/

# Run with verbose output
pytest -vv

# Run single test for debugging
pytest tests/test_recall.py::test_specific_case -vv
```

### Debugging Tools

**Python debugger:**
```python
import pdb; pdb.set_trace()  # Add breakpoint
```

**Logging:**
```python
import logging
logger = logging.getLogger(__name__)
logger.debug("Debugging info")
```

**Neo4j Browser:**
```bash
# Open Neo4j browser
open http://localhost:7474

# Or use Cypher via CLI
mem db query "MATCH (m:Memory) RETURN count(m)"
```

## Contributing Code

### Before Submitting a PR

1. **Write tests** for your changes
2. **Run the full test suite** and ensure it passes
3. **Run linters** and fix any issues
4. **Update documentation** if needed
5. **Add entry to CHANGELOG.md** under `[Unreleased]`
6. **Test manually** with actual agents

### PR Description Template

Include in your PR:

- **What**: What does this PR do?
- **Why**: Why is this change needed?
- **How**: How does it work?
- **Testing**: What testing did you do?
- **Screenshots**: If UI changes, include before/after

### Code Review Process

1. Automated checks run (CI, linting, tests)
2. Maintainer reviews code
3. Discussion and requested changes
4. Approval and merge

Expect feedback! It's part of the process to ensure quality.

## Release Process

See [.github/RELEASE_CHECKLIST.md](.github/RELEASE_CHECKLIST.md) for the full release process.

Quick summary:
1. Update version numbers
2. Update CHANGELOG.md
3. Create release branch
4. Test thoroughly
5. Merge and tag
6. Create GitHub release

## Useful Resources

### Internal Documentation

- [PROJECT_SUMMARY.md](docs/PROJECT_SUMMARY.md) - Architecture deep dive
- [HOOK_PROTOCOL.md](docs/HOOK_PROTOCOL.md) - Agent integration protocol
- [MVP_SCOPE.md](docs/MVP_SCOPE.md) - Feature scope decisions

### External Resources

- [Neo4j Python Driver](https://neo4j.com/docs/python-manual/current/)
- [FastAPI Documentation](https://fastapi.tiangolo.com/)
- [Pydantic Documentation](https://docs.pydantic.dev/)
- [pytest Documentation](https://docs.pytest.org/)

## Getting Help

- **Questions**: Open a GitHub Discussion
- **Bugs**: Create a GitHub Issue with the bug template
- **Features**: Propose in GitHub Discussions first
- **Security**: Report privately per SECURITY.md

## Code of Conduct

All contributors must follow our [Code of Conduct](CODE_OF_CONDUCT.md).

## License

By contributing, you agree that your contributions will be licensed under the [CC BY-NC 4.0 License](LICENSE).

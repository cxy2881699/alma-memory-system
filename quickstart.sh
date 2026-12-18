#!/bin/bash
# Quick start script for new users

set -e

INSTALL_DIR="${1:-$HOME/.agent-memory}"

echo "🚀 Alma Memory System - Quick Start"
echo "===================================="
echo ""
echo "This script will:"
echo "  1. Install Alma to $INSTALL_DIR"
echo "  2. Run the setup wizard"
echo "  3. Connect your agents"
echo ""
read -p "Continue? (y/N) " -n 1 -r
echo
if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    echo "Aborted."
    exit 0
fi

# Check Python version
echo "Checking Python version..."
if ! command -v python3.12 &> /dev/null; then
    echo "❌ Python 3.12+ is required but not found."
    echo "   Please install Python 3.12 or higher first."
    exit 1
fi

PYTHON_VERSION=$(python3.12 --version | cut -d' ' -f2)
echo "✅ Found Python $PYTHON_VERSION"

# Check Git
echo "Checking Git..."
if ! command -v git &> /dev/null; then
    echo "❌ Git is required but not found."
    echo "   Please install Git first."
    exit 1
fi
echo "✅ Found Git $(git --version | cut -d' ' -f3)"

# Install
echo ""
echo "📦 Installing Alma..."
python3.12 install/bootstrap.py "$INSTALL_DIR"

# Setup
echo ""
echo "⚙️  Running setup wizard..."
"$INSTALL_DIR/.venv/bin/mem" setup

# Success
echo ""
echo "✅ Installation complete!"
echo ""
echo "Next steps:"
echo "  1. Restart your AI agents (Claude Code, Codex, Cursor, etc.)"
echo "  2. Open the console: mem ui"
echo "  3. Try asking an agent about a previous project"
echo ""
echo "Useful commands:"
echo "  mem status     - Check if everything is running"
echo "  mem doctor     - Diagnose issues"
echo "  mem ui         - Open the web console"
echo "  mem recall     - Search your memories"
echo "  mem --help     - See all commands"
echo ""
echo "Documentation: https://github.com/cxy2881699/alma-memory-system"
echo "Need help? Open an issue: https://github.com/cxy2881699/alma-memory-system/issues"

#!/usr/bin/env python3.12
"""Pre-release validation script for Alma Memory System."""

import sys
from pathlib import Path

def check_file_exists(filepath: str, description: str) -> bool:
    """Check if a file exists and report."""
    path = Path(filepath)
    exists = path.exists()
    status = "✅" if exists else "❌"
    print(f"{status} {description}: {filepath}")
    return exists

def check_file_contains(filepath: str, search_str: str, description: str) -> bool:
    """Check if a file contains a specific string."""
    path = Path(filepath)
    if not path.exists():
        print(f"❌ {description}: File not found")
        return False

    content = path.read_text()
    contains = search_str in content
    status = "✅" if contains else "⚠️"
    print(f"{status} {description}")
    return contains

def main():
    print("🔍 Validating Alma Memory System for Open Source Release\n")

    all_checks = []

    print("📄 Essential Files:")
    all_checks.append(check_file_exists("README.md", "README"))
    all_checks.append(check_file_exists("README.zh-CN.md", "Chinese README"))
    all_checks.append(check_file_exists("LICENSE", "License file"))
    all_checks.append(check_file_exists(".gitignore", "Gitignore"))
    all_checks.append(check_file_exists("pyproject.toml", "Package config"))

    print("\n👥 Community Health Files:")
    all_checks.append(check_file_exists("CONTRIBUTING.md", "Contributing guide"))
    all_checks.append(check_file_exists("CODE_OF_CONDUCT.md", "Code of Conduct"))
    all_checks.append(check_file_exists("SECURITY.md", "Security policy"))
    all_checks.append(check_file_exists("CHANGELOG.md", "Changelog"))

    print("\n📋 GitHub Templates:")
    all_checks.append(check_file_exists(".github/ISSUE_TEMPLATE/bug_report.md", "Bug report template"))
    all_checks.append(check_file_exists(".github/ISSUE_TEMPLATE/feature_request.md", "Feature request template"))
    all_checks.append(check_file_exists(".github/pull_request_template.md", "PR template"))

    print("\n📚 Documentation:")
    all_checks.append(check_file_exists("EXAMPLES.md", "Examples guide"))
    all_checks.append(check_file_exists("docs/PROJECT_SUMMARY.md", "Project summary"))
    all_checks.append(check_file_exists("docs/HOOK_PROTOCOL.md", "Hook protocol"))

    print("\n🏷️ Badges & Metadata:")
    all_checks.append(check_file_contains("README.md", "![License:", "README badges"))
    all_checks.append(check_file_contains("README.zh-CN.md", "![License:", "Chinese README badges"))
    all_checks.append(check_file_contains("pyproject.toml", "[project.urls]", "Package URLs"))

    print("\n⚠️ Manual Actions Required:")
    needs_email_security = not check_file_contains("SECURITY.md", "@", "SECURITY.md has contact email")
    needs_email_coc = not check_file_contains("CODE_OF_CONDUCT.md", "@", "CODE_OF_CONDUCT.md has contact email")

    if needs_email_security or needs_email_coc:
        print("\n❗ Action Required: Add contact emails in:")
        if needs_email_security:
            print("   - SECURITY.md (line ~36)")
        if needs_email_coc:
            print("   - CODE_OF_CONDUCT.md (line ~68)")

    print("\n" + "="*60)
    passed = sum(all_checks)
    total = len(all_checks)

    if passed == total:
        print(f"✅ All checks passed ({passed}/{total})")
        print("🚀 Project is ready for open source release!")
        return 0
    else:
        print(f"⚠️ {passed}/{total} checks passed")
        print("📝 Review the items above before releasing")
        return 1

if __name__ == "__main__":
    sys.exit(main())

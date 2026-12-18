# Security Policy

## Supported Versions

| Version | Supported          |
| ------- | ------------------ |
| 0.3.x   | :white_check_mark: |
| < 0.3   | :x:                |

## Security Features

Alma Memory System includes several security measures:

- **Local-first architecture**: Admin API and Neo4j listen on `127.0.0.1` only
- **Host header validation**: Prevents DNS rebinding attacks
- **Credential isolation**: Model keys and agent tokens never enter the memory repository
- **Secret redaction**: API keys, tokens, and private keys are redacted before storage
- **Process isolation**: Memory extraction runs with `MEMHUB_DISABLE=1` to prevent recursive capture
- **Random passwords**: Neo4j uses randomly generated credentials stored in local secret store
- **Admin token rotation**: Remote admin access requires a token that can be rotated immediately

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub issues.**

Instead, please report them via email to: **xiangyucao1223@163.com**

You should receive a response within 48 hours. If for some reason you do not, please follow up via email to ensure we received your original message.

Please include the requested information listed below (as much as you can provide) to help us better understand the nature and scope of the possible issue:

* Type of issue (e.g. authentication bypass, data exposure, injection, etc.)
* Full paths of source file(s) related to the manifestation of the issue
* The location of the affected source code (tag/branch/commit or direct URL)
* Any special configuration required to reproduce the issue
* Step-by-step instructions to reproduce the issue
* Proof-of-concept or exploit code (if possible)
* Impact of the issue, including how an attacker might exploit it

This information will help us triage your report more quickly.

## Security Best Practices

When using Alma Memory System:

### For Administrators

1. **Keep admin tokens secure**:
   ```bash
   chmod 600 ~/.agent-memory/admin-token
   ```
   
2. **Rotate tokens if compromised**:
   ```bash
   mem admin-token rotate
   ```

3. **Use privacy markers** for sensitive folders:
   ```json
   {
     "project": "confidential-client",
     "privacy": "local"
   }
   ```

4. **Review memory contents** periodically:
   ```bash
   mem ui  # Check the Memories tab
   mem cleanup meta --apply  # Remove metadata
   ```

5. **Keep the system updated**:
   ```bash
   pip install --upgrade agent-memory-hub
   ```

### For Users

1. **Use private repositories** for memory storage on GitHub
2. **Enable two-factor authentication** on your GitHub account
3. **Review captured turns** in the console to ensure no secrets leaked
4. **Use `privacy: "off"`** in folders containing sensitive information
5. **Never commit** `.env` files or credentials to your memory repository

### Known Limitations

- **Pattern-based redaction**: While we redact common secret formats, custom or unusual formats may not be caught
- **Git history is permanent**: Even deprecated memories remain in Git history. If a secret was captured, rotate it
- **Local model calls**: When using borrowed CLI providers, extraction prompts may appear in that agent's logs
- **Network isolation**: Neo4j and the hub service bind to `127.0.0.1`, but firewall rules may expose them

## Security Updates

Security updates will be released as patch versions and announced in:

- GitHub Security Advisories
- Release notes
- Project README

## Disclosure Policy

When we receive a security bug report, we will:

1. Confirm the problem and determine affected versions
2. Audit code to find similar problems
3. Prepare fixes for all supported versions
4. Release patches as quickly as possible
5. Credit the reporter (unless anonymity is requested)

## Safe Harbor

We support safe harbor for security researchers who:

- Make a good faith effort to avoid privacy violations and service disruption
- Only interact with accounts you own or with explicit permission
- Do not exploit a vulnerability beyond demonstration
- Report the issue promptly and privately
- Give us reasonable time to fix before disclosure

We will not pursue legal action against researchers who follow these guidelines.

## Comments on This Policy

If you have suggestions on how this process could be improved, please submit a pull request or open an issue.

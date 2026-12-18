#!/usr/bin/env python3
"""
更新 GitHub 仓库的 Description 和 Topics
需要 GitHub Personal Access Token
"""

import sys
import json
try:
    import requests
except ImportError:
    print("需要安装 requests: pip install requests")
    sys.exit(1)

# 配置
OWNER = "cxy2881699"
REPO = "alma-memory-system"
DESCRIPTION = "One memory, shared by all your AI agents - local-first, graph-powered"
TOPICS = [
    "ai",
    "agent",
    "memory",
    "neo4j",
    "python",
    "claude",
    "cursor",
    "codex",
    "graph",
    "local-first",
    "github",
    "llm",
    "ai-agent"
]

def update_repo(token):
    """更新仓库的 description 和 topics"""

    # 更新 description
    url = f"https://api.github.com/repos/{OWNER}/{REPO}"
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3+json"
    }

    # 更新 description
    data = {
        "description": DESCRIPTION
    }

    print(f"正在更新 {OWNER}/{REPO}...")
    response = requests.patch(url, headers=headers, json=data)

    if response.status_code == 200:
        print(f"✅ Description 更新成功: {DESCRIPTION}")
    else:
        print(f"❌ Description 更新失败: {response.status_code}")
        print(response.text)
        return False

    # 更新 topics
    topics_url = f"https://api.github.com/repos/{OWNER}/{REPO}/topics"
    topics_headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.mercy-preview+json"
    }

    topics_data = {
        "names": TOPICS
    }

    response = requests.put(topics_url, headers=topics_headers, json=topics_data)

    if response.status_code == 200:
        print(f"✅ Topics 更新成功:")
        for topic in TOPICS:
            print(f"   • {topic}")
    else:
        print(f"❌ Topics 更新失败: {response.status_code}")
        print(response.text)
        return False

    print("\n🎉 仓库信息更新完成！")
    print(f"访问查看: https://github.com/{OWNER}/{REPO}")
    return True

def main():
    print("=" * 60)
    print("GitHub 仓库配置工具")
    print("=" * 60)
    print()

    # 获取 token
    if len(sys.argv) > 1:
        token = sys.argv[1]
    else:
        print("请输入你的 GitHub Personal Access Token")
        print("（需要 'repo' 权限）")
        print()
        print("如何获取 Token:")
        print("1. 访问 https://github.com/settings/tokens")
        print("2. 点击 'Generate new token (classic)'")
        print("3. 勾选 'repo' 权限")
        print("4. 生成并复制 token")
        print()
        token = input("Token: ").strip()

    if not token:
        print("❌ Token 不能为空")
        sys.exit(1)

    # 更新仓库
    success = update_repo(token)

    if success:
        sys.exit(0)
    else:
        sys.exit(1)

if __name__ == "__main__":
    main()

"""Query rewriting for recall: a cheap rule gate, then an optional small classifier, then the rewrite model.

Most coding prompts stop at the rule gate and never reach a model. Without a rewrite_expand model,
nothing here is called and recall behaves exactly as before.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .model_gateway import ModelGateway, load_prompt

# Pasted code or long text already carries enough literal terms to search on.
MAX_REWRITE_PROMPT_CHARS = 800
# What is sent to the models, and how much of their answer is used.
MAX_MODEL_PROMPT_CHARS = 500
MAX_QUERIES = 3
MAX_QUERY_CHARS = 300
REWRITE_INTENTS = frozenset({"recall", "portrait"})
# References, look-backs and questions about the user: literal search on the prompt alone cannot answer them.
TRIGGERS = re.compile(
    r"上次|之前|当时|当初|那年|那次|上一次|上一个|像上次|和上次|和以前|原来的方式"
    r"|那个(?!代码|文件|接口|函数|方法|项目|字段|变量|参数)"
    r"|他说|她说|(?<!其)它"
    r"|我是个什么|你觉得我|我这个人|我的性格|你了解我|你认识我|我最近怎么样|我最近状态"
    r"|\b(?:last time|previously|earlier|back when|that time|the other day)\b",
    re.IGNORECASE,
)
# A strong look-back is worth rewriting even next to technical terms ("上次那个 TypeError 怎么修的").
STRONG = re.compile(r"上次|之前|当时|当初|上一次|那次|\b(?:last time|previously|back when)\b", re.IGNORECASE)
TECH = re.compile(
    r"\.(?:py|ts|tsx|js|json|go|rs|java|md|ya?ml)\b|\b(?:def|class|import|function|const|let|var|async|await|return)\b"
    r"|\b(?:HTTP|REST|API|SQL)\b|error:|TypeError|Exception|Traceback|\b(?:git|npm|pnpm|pip|cargo|docker|kubectl)\s",
    re.IGNORECASE,
)


def should_rewrite(prompt: str) -> bool:
    if "```" in prompt or len(prompt) > MAX_REWRITE_PROMPT_CHARS:
        return False
    if not TRIGGERS.search(prompt):
        return False
    return not TECH.search(prompt) or bool(STRONG.search(prompt))


async def rewrite_queries(gateway: ModelGateway, home: Path, prompt: str, history: list[str]) -> list[str]:
    """Search queries that resolve the prompt's references; [] means "search with the prompt alone".

    The classifier is optional: it only saves rewrite calls on prompts that need no rewriting.
    Model errors propagate so the caller can record why rewriting was skipped."""
    text = prompt[:MAX_MODEL_PROMPT_CHARS]
    if gateway.configured("rewrite_classify"):
        verdict = await gateway.generate_json("rewrite_classify", load_prompt("rewrite_classify", home), {"prompt": text})
        intent = str(verdict.get("intent", "")).strip().lower() if isinstance(verdict, dict) else ""
        if intent not in REWRITE_INTENTS:
            return []
    result = await gateway.generate_json("rewrite_expand", load_prompt("rewrite_expand", home),
                                         {"history": history, "prompt": text})
    return clean_queries(result, prompt)


def clean_queries(result: Any, prompt: str) -> list[str]:
    """Distinct, bounded queries from the model's answer, dropping ones that only repeat the prompt."""
    queries = result.get("reformulated_queries") if isinstance(result, dict) else None
    if not isinstance(queries, list):
        return []
    original = prompt.strip()
    out: list[str] = []
    for query in queries:
        if not isinstance(query, str):
            continue
        text = query.strip()[:MAX_QUERY_CHARS]
        if text and text != original and text not in out:
            out.append(text)
    return out[:MAX_QUERIES]

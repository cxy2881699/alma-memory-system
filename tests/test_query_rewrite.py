from __future__ import annotations

import pytest

from memhub.query_rewrite import should_rewrite


@pytest.mark.parametrize("prompt,expected", [
    ("上次那个报错是什么", True),
    ("上次那个 TypeError 怎么修的", True),      # a strong look-back outweighs technical terms
    ("how did we fix it last time", True),
    ("你了解我吗", True),
    ("给这个接口加 email 校验", False),
    ("这个 TypeError 怎么办", False),           # technical, no strong look-back
    ("import asyncio\ndef foo(): pass", False),
    ("其它文件也改一下", False),
    ("almost done", False),
    ("fix it before merge", False),
    ("最近改的那段代码", False),
    ("```\n上次的代码\n```", False),
    ("上次" + "很长" * 500, False),
])
def test_should_rewrite(prompt, expected):
    assert should_rewrite(prompt) is expected


def test_clean_queries_bounds_and_filters():
    from memhub.query_rewrite import clean_queries

    result = {"reformulated_queries": ["  上次的报错  ", "上次的报错", {"q": 1}, "原问题", "a", "b", "c"]}
    assert clean_queries(result, "原问题") == ["上次的报错", "a", "b"]
    assert clean_queries({"queries": ["x"]}, "p") == []
    assert clean_queries(None, "p") == []


@pytest.mark.asyncio
async def test_classifier_intent_is_normalised(tmp_path):
    from memhub.query_rewrite import rewrite_queries

    class Gateway:
        def configured(self, purpose):
            return True

        async def generate_json(self, purpose, system, payload):
            return {"intent": " Recall "} if purpose == "rewrite_classify" else {"reformulated_queries": ["q"]}

    assert await rewrite_queries(Gateway(), tmp_path, "上次那个", []) == ["q"]

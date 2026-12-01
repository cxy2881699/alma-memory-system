from memhub.index import usable_context
from memhub.models import SourceEvent, stable_id, utcnow


def ev(index, revision=0, project="p1", space="user/shared", privacy="normal", agent="a1", session="s1"):
    event = SourceEvent(event_id=stable_id("evt", agent, session, str(index)), agent_id=agent, session_id=session,
                        turn_index=index, space=space, project_id=project, occurred_at=utcnow(),
                        user_text=f"u{index}r{revision}", assistant_text=f"a{index}r{revision}")
    if privacy != "normal":
        event = event.model_copy(update={"privacy_mode": privacy})
    return event


def test_revisions_of_one_turn_count_once_newest_first():
    current = ev(5)
    candidates = [ev(4, revision=2), ev(4, revision=1), ev(3)]
    found = usable_context(current, candidates, 5)
    assert [e.turn_index for e in found] == [4, 3]
    assert found[0].user_text == "u4r2"


def test_limit_is_respected():
    current = ev(9)
    found = usable_context(current, [ev(i) for i in range(8, 0, -1)], 3)
    assert [e.turn_index for e in found] == [8, 7, 6]


def test_other_project_or_space_is_never_context():
    current = ev(5, project="p1", space="user/shared")
    candidates = [ev(4, project="p2"), ev(3, space="project/x"), ev(2)]
    assert [e.turn_index for e in usable_context(current, candidates, 5)] == [2]


def test_incognito_turns_are_never_context():
    current = ev(5)
    candidates = [ev(4, privacy="incognito"), ev(3)]
    assert [e.turn_index for e in usable_context(current, candidates, 5)] == [3]


def test_local_only_turn_is_not_context_for_normal_extraction_but_is_for_local_only():
    local = ev(4, privacy="local_only")
    assert usable_context(ev(5), [local, ev(3)], 5)[0].turn_index == 3
    assert usable_context(ev(5, privacy="local_only"), [local, ev(3)], 5)[0].turn_index == 4

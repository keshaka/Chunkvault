import random

import pytest

from app.core.placement import InsufficientSpaceError, PlannedSegment, best_fit, striped


def check_plan(
    plan: list[PlannedSegment], size: int, free: dict[str, int], replicas: int, margin: int = 0
) -> None:
    """Assert what must hold for every plan, whatever the layout."""
    offset = 0
    used = dict.fromkeys(free, 0)
    for segment in plan:
        assert segment.offset == offset
        assert len(set(segment.accounts)) == replicas
        offset += segment.size
        for account in segment.accounts:
            used[account] += segment.size
    assert offset == size
    assert all(used[name] <= max(0, free[name] - margin) for name in free)


def test_whole_file_goes_to_smallest_account_that_fits() -> None:
    plan = best_fit(50, {"big": 500, "tiny": 40, "snug": 60, "mid": 100}, 1, 0)
    assert plan == [PlannedSegment(0, 50, ("snug",))]


def test_exact_fit_is_whole() -> None:
    assert best_fit(50, {"a": 50, "b": 90}, 1, 0) == [PlannedSegment(0, 50, ("a",))]


def test_safety_margin_is_kept_free() -> None:
    assert best_fit(50, {"a": 59, "b": 60}, 1, 10) == [PlannedSegment(0, 50, ("b",))]


def test_split_across_two_accounts_fills_the_roomiest_first() -> None:
    plan = best_fit(140, {"a": 50, "b": 100, "c": 80}, 1, 0)
    assert plan == [PlannedSegment(0, 100, ("b",)), PlannedSegment(100, 40, ("c",))]


def test_split_across_three_accounts_respects_margin() -> None:
    plan = best_fit(200, {"a": 60, "b": 110, "c": 90}, 1, 10)
    assert [(s.size, s.accounts) for s in plan] == [(100, ("b",)), (80, ("c",)), (20, ("a",))]


def test_replicas_use_the_smallest_accounts_that_fit() -> None:
    plan = best_fit(50, {"a": 500, "b": 60, "c": 70}, 2, 0)
    assert plan == [PlannedSegment(0, 50, ("b", "c"))]


def test_one_copy_whole_and_the_other_split() -> None:
    free = {"a": 100, "b": 60, "c": 60}
    plan = best_fit(100, free, 2, 0)
    check_plan(plan, 100, free, 2)
    assert len(plan) == 2
    assert all("a" in segment.accounts for segment in plan)


def test_replicated_split_when_greedy_filling_would_get_stuck() -> None:
    free = {"a": 50, "b": 50, "c": 50}
    plan = best_fit(75, free, 2, 0)
    check_plan(plan, 75, free, 2)


@pytest.mark.parametrize(
    ("size", "free", "replicas", "possible"),
    [
        (200, {"a": 90, "b": 100}, 1, 0),
        (100, {"a": 120, "b": 50}, 2, 1),
        (10, {"a": 1000}, 2, 1),  # space is plentiful, but there is only one account
        (10, {"a": 50, "b": 50}, 4, 2),
        (10, {}, 1, 0),
        (0, {}, 1, 0),
    ],
)
def test_rejects_when_copies_do_not_fit(
    size: int, free: dict[str, int], replicas: int, possible: int
) -> None:
    with pytest.raises(InsufficientSpaceError) as caught:
        best_fit(size, free, replicas, 0)
    assert caught.value.possible_replicas == possible


def test_empty_file() -> None:
    assert best_fit(0, {"a": 10}, 1, 0) == [PlannedSegment(0, 0, ("a",))]


def test_random_pools_always_give_valid_plans() -> None:
    rng = random.Random(1)
    planned = 0
    for _ in range(3000):
        free = {str(i): rng.randint(0, 100) for i in range(rng.randint(1, 6))}
        size, replicas, margin = rng.randint(1, 200), rng.randint(1, 3), rng.randint(0, 10)
        try:
            plan = best_fit(size, free, replicas, margin)
        except InsufficientSpaceError as error:
            if error.possible_replicas:
                plan = best_fit(size, free, error.possible_replicas, margin)
                check_plan(plan, size, free, error.possible_replicas, margin)
            continue
        planned += 1
        check_plan(plan, size, free, replicas, margin)
    assert planned > 500


def test_striped_deals_chunks_out_in_turn() -> None:
    plan = striped(250, {"a": 900, "b": 900, "c": 900}, 2, 0, chunk_size=100)
    assert plan == [
        PlannedSegment(0, 100, ("a", "b")),
        PlannedSegment(100, 100, ("c", "a")),
        PlannedSegment(200, 50, ("b", "c")),
    ]


def test_striped_skips_full_accounts_and_keeps_the_margin() -> None:
    free = {"a": 110, "b": 500, "c": 50}
    plan = striped(400, free, 1, 10, chunk_size=100)
    check_plan(plan, 400, free, 1, 10)
    assert [segment.accounts[0] for segment in plan] == ["a", "b", "b", "b"]


def test_striped_handles_pools_where_taking_turns_gets_stuck() -> None:
    free = {"a": 100, "b": 100, "c": 200}
    plan = striped(200, free, 2, 0, chunk_size=100)
    check_plan(plan, 200, free, 2)


def test_striped_reports_how_many_copies_fit() -> None:
    with pytest.raises(InsufficientSpaceError) as caught:
        striped(300, {"a": 400, "b": 100}, 2, 0, chunk_size=100)
    assert caught.value.possible_replicas == 1
    assert striped(0, {"a": 0}, 1, 0, chunk_size=100) == [PlannedSegment(0, 0, ("a",))]

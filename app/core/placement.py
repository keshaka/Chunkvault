"""Decides which accounts hold which bytes of a file. Pure logic, no I/O."""

from collections.abc import Mapping
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

Strategy = Literal["best_fit", "striped"]


@dataclass(frozen=True)
class PlannedSegment:
    offset: int
    size: int
    accounts: tuple[str, ...]


class InsufficientSpaceError(Exception):
    """The requested number of copies does not fit. Nothing has been stored."""

    def __init__(self, size: int, replicas: int, possible_replicas: int) -> None:
        self.size = size
        self.replicas = replicas
        self.possible_replicas = possible_replicas
        super().__init__(
            f"not enough space to keep {replicas} cop{'y' if replicas == 1 else 'ies'} of "
            f"{size} bytes in different accounts (room for {possible_replicas})"
        )


def best_fit(
    size: int, free_space: Mapping[str, int], replicas: int, safety_margin: int
) -> list[PlannedSegment]:
    """Keep the file whole if possible, otherwise split it as little as possible.

    Whole copies go to the accounts with the least free space that still fit, which
    saves the roomiest accounts for larger files.
    """
    if replicas < 1:
        raise ValueError("replicas must be at least 1")
    usable = {name: max(0, free - safety_margin) for name, free in free_space.items()}

    if not _fits(size, usable, replicas):
        possible = next((r for r in range(replicas - 1, 0, -1) if _fits(size, usable, r)), 0)
        raise InsufficientSpaceError(size, replicas, possible)

    whole = sorted((free, name) for name, free in usable.items() if free >= size)
    if len(whole) >= replicas:
        return [PlannedSegment(0, size, tuple(name for _, name in whole[:replicas]))]

    wrapped = _split_wrapped(size, usable, replicas)
    greedy = _split_greedy(size, usable, replicas)
    return greedy if greedy and len(greedy) <= len(wrapped) else wrapped


def striped(
    size: int, free_space: Mapping[str, int], replicas: int, safety_margin: int, chunk_size: int
) -> list[PlannedSegment]:
    """Cut the file into equal chunks and deal them out across the accounts in turn."""
    if replicas < 1:
        raise ValueError("replicas must be at least 1")
    usable = {name: max(0, free - safety_margin) for name, free in free_space.items()}
    plan = _deal(size, usable, replicas, chunk_size)
    if plan is None:
        possible = (r for r in range(replicas - 1, 0, -1) if _deal(size, usable, r, chunk_size))
        raise InsufficientSpaceError(size, replicas, next(possible, 0))
    return plan


def _deal(
    size: int, usable: Mapping[str, int], replicas: int, chunk_size: int
) -> list[PlannedSegment] | None:
    # Taking turns can use up small accounts too early. Preferring the account with the
    # most room avoids that, so it is the second try.
    in_turn = _deal_chunks(size, usable, replicas, chunk_size, take_turns=True)
    return in_turn or _deal_chunks(size, usable, replicas, chunk_size, take_turns=False)


def _deal_chunks(
    size: int, usable: Mapping[str, int], replicas: int, chunk_size: int, take_turns: bool
) -> list[PlannedSegment] | None:
    remaining = dict(usable)
    order = sorted(remaining)
    plan = []
    for offset in range(0, max(size, 1), chunk_size):
        length = min(chunk_size, size - offset)
        if not take_turns:
            order.sort(key=lambda name: (-remaining[name], name))
        chosen = [name for name in order if remaining[name] >= length][:replicas]
        if len(chosen) < replicas:
            return None
        plan.append(PlannedSegment(offset, length, tuple(chosen)))
        for name in chosen:
            remaining[name] -= length
        # Whoever was just used goes to the back of the queue.
        order = [name for name in order if name not in chosen] + chosen
    return plan


def _fits(size: int, usable: Mapping[str, int], replicas: int) -> bool:
    # An account can hold each byte at most once, so space beyond `size` does not help.
    room = sum(min(free, size) for free in usable.values())
    return len(usable) >= replicas and room >= size * replicas


def _split_greedy(
    size: int, usable: Mapping[str, int], replicas: int
) -> list[PlannedSegment] | None:
    """Repeatedly fill the roomiest accounts. Few segments, but can run out of
    distinct accounts even though the copies would fit; returns None then."""
    remaining = dict(usable)
    segments: list[PlannedSegment] = []
    offset = 0
    while offset < size:
        chosen = sorted(remaining, key=lambda name: (-remaining[name], name))[:replicas]
        length = min(size - offset, remaining[chosen[-1]])
        if length == 0:
            return None
        segments.append(PlannedSegment(offset, length, tuple(chosen)))
        for name in chosen:
            remaining[name] -= length
        offset += length
    return segments


def _split_wrapped(size: int, usable: Mapping[str, int], replicas: int) -> list[PlannedSegment]:
    """Always succeeds when the copies fit (McNaughton's wrap-around rule).

    Lay all copies end to end and hand each account one consecutive stretch. A stretch
    is never longer than the file, so no account gets the same byte twice.
    """
    stretches: list[tuple[int, int, str]] = []
    position, total = 0, size * replicas
    for name in sorted(usable, key=lambda name: (-usable[name], name)):
        length = min(usable[name], size, total - position)
        if length:
            stretches.append((position, position + length, name))
            position += length

    cuts = sorted({0, size} | {end % size for _, end, _ in stretches})
    segments = []
    for start, end in pairwise(cuts):
        copies = [start + copy * size for copy in range(replicas)]
        accounts = tuple(next(n for lo, hi, n in stretches if lo <= c < hi) for c in copies)
        segments.append(PlannedSegment(start, end - start, accounts))
    return segments

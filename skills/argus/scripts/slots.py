"""Host sub-Agent slots and wave-aware shard packing shared by every design-stage slicer."""
import math

DEFAULT_SLOTS = 10
CASE_SHARD_FLOOR = 4
CASE_SHARD_CEILING = 10


def effective_slots(*limits):
    """Smallest of configured / host / budget limits; all unset means the default cap."""
    values = [value for value in limits if value is not None]
    if not all(type(value) is int and value > 0 for value in values):
        raise ValueError('positive concurrency or host slots required')
    return min(values or [DEFAULT_SLOTS])


def shard_cap(total, slots, floor, ceiling):
    """Per-shard size that fits `total` into one wave of `slots`, clamped to [floor, ceiling]."""
    return min(ceiling, max(floor, math.ceil(total / slots)))


def pack(sizes, slots, cap):
    """Cut ordered units into contiguous groups balanced by size.

    Uses only as many groups as `cap` requires (no 1-case shards on wide hosts). When
    that exceeds one wave of `slots`, rounds up to full waves so no straggler shard
    runs alone in a last wave.
    """
    if not sizes:
        return []
    total = sum(sizes)
    needed = math.ceil(total / cap)
    count = min(len(sizes), needed if needed <= slots else slots * math.ceil(needed / slots))
    prefix, acc = [], 0
    for size in sizes:
        acc += size
        prefix.append(acc)
    cuts = []
    for k in range(1, count):
        lo = (cuts[-1] if cuts else 0) + 1
        hi = len(sizes) - (count - k)
        cuts.append(min(range(lo, hi + 1), key=lambda i: abs(prefix[i - 1] - total * k / count)))
    bounds = [0, *cuts, len(sizes)]
    return [list(range(a, b)) for a, b in zip(bounds, bounds[1:])]

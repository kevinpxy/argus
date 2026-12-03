from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from slots import effective_slots, pack, shard_cap


def plan(total, slots):
    cap = shard_cap(total, slots, 4, 10)
    return sorted((len(group) for group in pack([1] * total, slots, cap)), reverse=True)


class SlotsTest(unittest.TestCase):
    def test_effective_slots_takes_smallest_known_limit(self):
        self.assertEqual(effective_slots(), 10)
        self.assertEqual(effective_slots(None, 3), 3)
        self.assertEqual(effective_slots(6, None, 8), 6)
        with self.assertRaises(ValueError):
            effective_slots(0)

    def test_three_slot_host_gets_one_wave_of_larger_shards(self):
        self.assertEqual(plan(7, 3), [4, 3])
        self.assertEqual(plan(14, 3), [5, 5, 4])
        self.assertEqual(plan(30, 3), [10, 10, 10])

    def test_wide_host_keeps_small_shards_without_one_case_tasks(self):
        self.assertEqual(plan(7, 10), [4, 3])
        self.assertEqual(plan(14, 10), [4, 4, 3, 3])
        self.assertEqual(len(plan(40, 10)), 10)

    def test_overflow_fills_whole_waves(self):
        sizes = plan(50, 3)
        self.assertEqual(len(sizes) % 3, 0)
        self.assertLessEqual(max(sizes), 10)
        self.assertEqual(sum(sizes), 50)

    def test_groups_are_contiguous_and_cover_all_units(self):
        groups = pack([3, 1, 2, 5, 1, 1, 4], 2, 6)
        self.assertEqual([i for group in groups for i in group], list(range(7)))


if __name__ == '__main__':
    unittest.main()

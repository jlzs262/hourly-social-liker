import unittest
from datetime import datetime, timedelta, timezone

from maintenance import INTERVAL, due_status, format_time, parse_time


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)

    def test_missing_history_is_due_immediately(self):
        due, next_due = due_status({}, self.now)
        self.assertTrue(due)
        self.assertEqual(next_due, self.now)

    def test_not_due_before_55_complete_days(self):
        state = {"last_maintenance_at": format_time(self.now)}
        due, next_due = due_status(state, self.now + timedelta(days=54, hours=23))
        self.assertFalse(due)
        self.assertEqual(next_due, self.now + INTERVAL)

    def test_due_at_exact_interval(self):
        state = {"last_maintenance_at": format_time(self.now)}
        due, _ = due_status(state, self.now + INTERVAL)
        self.assertTrue(due)

    def test_timestamp_round_trip(self):
        self.assertEqual(parse_time(format_time(self.now)), self.now)
        self.assertEqual(INTERVAL.days, 55)


if __name__ == "__main__":
    unittest.main()

import logging
import unittest
from unittest.mock import MagicMock

from study_overlap import count_study_overlaps, refresh_study_overlap


class StudyOverlapTests(unittest.TestCase):
    def test_exact_public_combinations_and_full_group_deduplication(self):
        participants = [
            (" a::A ", "b::B, a::A, ,"),
            ("b::B", "a::A"),
            ("a2::A", "b2::B,c2::C"),
            ("c2::C", "b2::B, a2::A"),
            ("a3::A", "b3::B,p3::PRIVATE"),
            ("p3::PRIVATE", "b3::B,a3::A"),
            # A different full group still counts after stripping the private ID.
            ("a3::A", "b3::B"),
            ("a4::A", "a5::A,b4::B"),
            ("a5::A", "b4::B,a4::A"),
            ("a6::A", "a7::A,p6::PRIVATE"),
            ("a8::A", None),
            (None, " ,broken, "),
            (" ", None),
            ("d::DATASET", "b5::B"),
        ]
        counts = count_study_overlaps(iter(participants), {"A", "B", "C", "DATASET"})
        self.assertEqual(
            counts, {("A", "B"): 4, ("A", "B", "C"): 1, ("B", "DATASET"): 1}
        )

    def test_no_overlaps(self):
        self.assertEqual(count_study_overlaps([], {"A", "B"}), {})
        self.assertEqual(
            count_study_overlaps([("a::A", "p::PRIVATE")], {"A", "B"}), {}
        )

    def make_connection(self, participants, stored_rows, totals):
        connection = MagicMock()
        domains = MagicMock()
        domains.fetchall.return_value = [("A",), ("B",)]
        stream = MagicMock()
        stream.__iter__.side_effect = lambda: iter(participants)
        writer = MagicMock()
        writer.fetchone.return_value = totals
        validator = MagicMock()
        validator.__iter__.side_effect = lambda: iter(stored_rows)
        cursors = [domains, stream, writer, validator]
        for cursor in cursors:
            cursor.__enter__.return_value = cursor
        connection.cursor.side_effect = cursors
        return connection, writer

    def test_refresh_replaces_only_requested_version(self):
        connection, writer = self.make_connection(
            [("a::A", "b::B"), ("b::B", "a::A")], [("A,B", 2, 1)], (1, 1)
        )
        refresh_study_overlap(connection, 7, logging.getLogger(__name__))
        self.assertEqual(
            writer.execute.call_args_list[0].args,
            ("DELETE FROM cpi.study_overlap WHERE version_id = %s", (7,)),
        )
        self.assertEqual(writer.executemany.call_args.args[1], [(7, "A,B", 2, 1)])
        connection.commit.assert_not_called()

    def test_refresh_empty_result_still_deletes_previous_rows(self):
        connection, writer = self.make_connection([], [], (0, 0))
        refresh_study_overlap(connection, 7, logging.getLogger(__name__))
        writer.executemany.assert_not_called()
        self.assertEqual(writer.execute.call_args_list[0].args[1], (7,))

    def test_refresh_rejects_invalid_stored_combinations(self):
        for studies, domain_count in [("B,A", 2), ("A, B", 2), ("A,A", 2), ("A", 1)]:
            with self.subTest(studies=studies):
                connection, _ = self.make_connection(
                    [("a::A", "b::B")], [(studies, domain_count, 1)], (1, 1)
                )
                with self.assertRaisesRegex(ValueError, "Invalid study overlap"):
                    refresh_study_overlap(connection, 7, logging.getLogger(__name__))

    def test_refresh_rejects_mismatched_totals(self):
        connection, _ = self.make_connection([("a::A", "b::B")], [], (0, 0))
        with self.assertRaisesRegex(ValueError, "totals do not match"):
            refresh_study_overlap(connection, 7, logging.getLogger(__name__))

    def test_refresh_rejects_changed_persisted_count(self):
        connection, _ = self.make_connection(
            [("a::A", "b::B")], [("A,B", 2, 2)], (1, 1)
        )
        with self.assertRaisesRegex(ValueError, "Invalid study overlap"):
            refresh_study_overlap(connection, 7, logging.getLogger(__name__))


if __name__ == "__main__":
    unittest.main()

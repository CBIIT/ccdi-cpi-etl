import unittest
from unittest.mock import MagicMock, patch

from main_prefect import update_statistics


class StatisticsTransactionTests(unittest.TestCase):
    def run_statistics(self, overlap_error=None):
        connection = MagicMock()
        cursor = connection.cursor.return_value
        cursor.fetchall.side_effect = [
            [("version_id",)],
            [("A", 10)],
            [],
        ]
        cursor.fetchone.side_effect = [("v1.0",), (8,), (3,), (2,), (5,)]
        cursor.lastrowid = 7
        with (
            patch("main_prefect.get_mysql_credentials", return_value={
                "host": "unused", "user_name": "unused", "password": "unused",
            }),
            patch("main_prefect.pymysql.connect", return_value=connection),
            patch("main_prefect.get_run_logger") as logger,
            patch("main_prefect.refresh_study_overlap") as refresh,
        ):
            def overlap(conn, version_id, run_logger):
                conn.begin.assert_called_once()
                conn.commit.assert_not_called()
                self.assertEqual(version_id, 7)
                self.assertIs(run_logger, logger.return_value)
                if overlap_error:
                    raise overlap_error

            refresh.side_effect = overlap
            if overlap_error:
                with self.assertRaisesRegex(ValueError, str(overlap_error)):
                    update_statistics.fn()
            else:
                update_statistics.fn()
            refresh.assert_called_once_with(connection, 7, logger.return_value)
        return connection

    def test_commits_version_counts_and_overlap_together(self):
        connection = self.run_statistics()
        connection.commit.assert_called_once()
        connection.rollback.assert_not_called()
        connection.close.assert_called_once()

    def test_overlap_failure_rolls_back_statistics_and_version(self):
        connection = self.run_statistics(ValueError("invalid overlap"))
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()
        connection.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()

import unittest

from unittest.mock import patch, MagicMock

from irrigation_edge_ai.weather_backfill import (
    expected_dates,
    load_batch,
    wait_for_data,
    check_completion,
    run_backfill,
    BackfillError,
)


class WeatherBackfillTest(unittest.TestCase):

    def test_expected_dates(self):
        result = expected_dates(
            "2024-06-01",
            "2024-06-03",
        )

        self.assertEqual(result, {
            "2024-06-01",
            "2024-06-02",
            "2024-06-03",
        })

    def test_invalid_period(self):
        with self.assertRaises(BackfillError):
            expected_dates("2024-06-05", "2024-06-01")

    def test_missing_file(self):
        with self.assertRaisesRegex(
            BackfillError, "Fichier météo absent"
        ):
            load_batch(
                "/nonexistent/weather.csv",
                "2024-06-01",
                "2024-06-03",
            )

    def test_availability_timeout(self):
        with patch(
            "irrigation_edge_ai.weather_backfill.load_batch",
            side_effect=BackfillError("Données absentes"),
        ):
            with self.assertRaisesRegex(
                BackfillError, "Timeout"
            ):
                wait_for_data(
                    "weather.csv",
                    "2024-06-01",
                    "2024-06-03",
                    timeout=0,
                )

    def test_availability_recovery(self):
        batch = [{"event_id": "test-1"}]

        with (
            patch(
                "irrigation_edge_ai.weather_backfill.load_batch",
                side_effect=[
                    BackfillError("Données absentes"),
                    batch,
                ],
            ),
            patch(
                "irrigation_edge_ai.weather_backfill.time.sleep"
            ),
        ):
            result = wait_for_data(
                "weather.csv",
                "2024-06-01",
                "2024-06-01",
            )

        self.assertEqual(result, batch)

    def test_complete_batch(self):
        engine = MagicMock()
        connection = engine.connect.return_value.__enter__.return_value
        connection.execute.return_value.scalars.return_value = ["a", "b"]

        result = check_completion(engine, ["a", "b"])

        self.assertTrue(result["complete"])
        self.assertEqual(result["persisted"], 2)

    def test_incomplete_batch(self):
        engine = MagicMock()
        connection = engine.connect.return_value.__enter__.return_value
        connection.execute.return_value.scalars.return_value = ["a"]

        result = check_completion(engine, ["a", "b"])

        self.assertFalse(result["complete"])
        self.assertEqual(result["missing"], ["b"])

    def test_empty_batch(self):
        with self.assertRaises(BackfillError):
            run_backfill(MagicMock(), [])

    def test_backfill_idempotence(self):
        batch = [{"event_id": "a"}, {"event_id": "b"}]

        with (
            patch(
                "irrigation_edge_ai.weather_backfill.persist_event",
                side_effect=[True, False],
            ),
            patch(
                "irrigation_edge_ai.weather_backfill.check_completion",
                return_value={
                    "expected": 2,
                    "persisted": 2,
                    "missing": [],
                    "complete": True,
                },
            ),
        ):
            result = run_backfill(MagicMock(), batch)

        self.assertEqual(result["inserted"], 1)
        self.assertEqual(result["duplicates"], 1)


if __name__ == "__main__":
    unittest.main()

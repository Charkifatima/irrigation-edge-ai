import unittest

from unittest.mock import patch, MagicMock

from irrigation_edge_ai.pipeline_alerts import (
    send_failure_alert,
    airflow_failure_callback,
)


class PipelineAlertsTest(unittest.TestCase):

    @patch("irrigation_edge_ai.pipeline_alerts.smtplib.SMTP")
    def test_send_alert(self, smtp):

        send_failure_alert(
            "weather_backfill",
            "Données indisponibles",
            host="localhost",
            port=1025,
        )

        smtp.assert_called_once_with(
            "localhost", 1025, timeout=10
        )

        server = smtp.return_value.__enter__.return_value
        server.send_message.assert_called_once()

        message = server.send_message.call_args.args[0]

        self.assertIn("weather_backfill", message["Subject"])
        self.assertIn("Données indisponibles", message.get_content())

    @patch("irrigation_edge_ai.pipeline_alerts.send_failure_alert")
    def test_airflow_callback(self, alert):

        task = MagicMock()
        task.task_id = "weather_backfill"

        airflow_failure_callback({
            "task_instance": task,
            "exception": RuntimeError("Lot incomplet"),
        })

        alert.assert_called_once_with(
            "weather_backfill",
            "Lot incomplet",
        )

    @patch("irrigation_edge_ai.pipeline_alerts.smtplib.SMTP")
    def test_smtp_failure(self, smtp):

        smtp.side_effect = ConnectionRefusedError(
            "SMTP indisponible"
        )

        with self.assertRaises(ConnectionRefusedError):
            send_failure_alert(
                "backfill",
                "Erreur",
                host="localhost",
                port=1025,
            )


if __name__ == "__main__":
    unittest.main()

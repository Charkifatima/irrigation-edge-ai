"""Alertes SMTP pour les échecs du pipeline."""

import os
import smtplib

from email.message import EmailMessage


def send_failure_alert(
    task_name,
    error,
    host=None,
    port=None,
):

    host = host or os.getenv("SMTP_HOST", "localhost")
    port = port or int(os.getenv("SMTP_PORT", "1025"))

    message = EmailMessage()

    message["Subject"] = f"[IRRIGATION] Echec : {task_name}"

    message["From"] = os.getenv(
        "SMTP_FROM",
        "pipeline@example.test",
    )

    message["To"] = os.getenv(
        "SMTP_TO",
        "admin@example.test",
    )

    message.set_content(
        f"Tache : {task_name}\n"
        f"Statut : ECHEC\n"
        f"Erreur : {error}\n"
        "Action : verifier les donnees et relancer le traitement.\n"
    )

    with smtplib.SMTP(host, port, timeout=10) as smtp:
        smtp.send_message(message)

    print(f"Alerte SMTP envoyee : {task_name}")


def airflow_failure_callback(context):

    task = context.get("task_instance")

    task_name = getattr(task, "task_id", "unknown")

    error = context.get("exception", "Erreur inconnue")

    send_failure_alert(task_name, str(error))

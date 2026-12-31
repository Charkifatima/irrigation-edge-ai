"""Contrôle de fraîcheur du téléchargement du cache météo."""

import json
import math
from datetime import datetime, timezone
from pathlib import Path


def check_cache_freshness(metadata_path, max_age_hours=48, now=None):

    if (
        isinstance(max_age_hours, bool)
        or not isinstance(max_age_hours, (int, float))
        or not math.isfinite(max_age_hours)
        or max_age_hours <= 0
    ):
        raise ValueError("Seuil de fraîcheur invalide")

    try:
        metadata = json.loads(
            Path(metadata_path).read_text(encoding="utf-8")
        )

        downloaded = datetime.fromisoformat(
            metadata["downloaded_at_utc"]
        )

        if downloaded.utcoffset() is None:
            raise ValueError("Fuseau horaire absent")

        now = now or datetime.now(timezone.utc)
        age_hours = (now - downloaded).total_seconds() / 3600

        if age_hours < 0:
            raise ValueError("Date de téléchargement future")

    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {
            "status": "invalid",
            "usable_for_freshness": False,
            "reason": str(exc),
        }

    fresh = age_hours <= max_age_hours

    return {
        "status": "fresh" if fresh else "stale",
        "age_hours": round(age_hours, 3),
        "max_age_hours": max_age_hours,
        "usable_for_freshness": fresh,
    }

"""Population Stability Index for numeric model inputs, independent of the UI."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import math
from numbers import Real

import numpy as np
import pandas as pd


EPSILON = 1e-4


@dataclass(frozen=True)
class DriftConfig:
    """Calendar window and heuristic PSI thresholds, with a minimum valid count."""

    window_days: int = 30
    warning_threshold: float = 0.10
    drift_threshold: float = 0.25
    min_observations: int = 20
    bins: int = 10

    def __post_init__(self) -> None:
        for name in ("window_days", "min_observations", "bins"):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} doit être un entier strictement positif.")
        if self.bins < 2:
            raise ValueError("bins doit être supérieur ou égal à 2.")
        if not all(
            isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)
            for value in (self.warning_threshold, self.drift_threshold)
        ) or not 0 < self.warning_threshold < self.drift_threshold:
            raise ValueError("Les seuils doivent respecter 0 < warning < drift et être finis.")


@dataclass(frozen=True)
class DistributionBin:
    """Observed relative frequencies before regularization."""

    label: str
    reference_fraction: float
    comparison_fraction: float


@dataclass(frozen=True)
class FeatureDrift:
    feature: str
    unit: str
    score: float | None
    status: str
    reference_count: int
    comparison_count: int
    reference_missing: int
    comparison_missing: int
    warning_threshold: float
    drift_threshold: float
    reason: str | None = None
    distribution: tuple[DistributionBin, ...] = ()


def classify_score(score: float, config: DriftConfig) -> str:
    """Return the heuristic status with inclusive warning and drift thresholds."""
    if not math.isfinite(score) or score < 0:
        raise ValueError("Le score PSI doit être fini et positif ou nul.")
    if score >= config.drift_threshold:
        return "DRIFT"
    if score >= config.warning_threshold:
        return "WARNING"
    return "STABLE"


def _finite_values(frame: pd.DataFrame, feature: str) -> tuple[np.ndarray, str | None]:
    """Extract numeric finite observations; account for invalid or absent values."""
    if feature not in frame.columns:
        return np.array([], dtype=float), "colonne absente"
    column = frame[feature]
    if isinstance(column, pd.DataFrame):
        return np.array([], dtype=float), "colonne dupliquée"
    values = pd.to_numeric(column, errors="coerce").to_numpy(dtype=float, na_value=np.nan)
    return values[np.isfinite(values)], None


def _distribution(
    reference: np.ndarray, comparison: np.ndarray, bins: int
) -> tuple[np.ndarray, np.ndarray, tuple[str, ...]]:
    """Build quantile buckets exclusively from reference data.

    Separate values outside the observed reference range and merge tied quantile
    boundaries. Isolate a minimum repeated across quantiles (e.g. dry days), or
    a constant reference, so shifts away from that value cannot be hidden in a
    broad bucket. The right endpoints of the remaining intervals are inclusive.
    """
    quantiles = np.quantile(reference, np.linspace(0, 1, bins + 1))
    cuts = np.unique(quantiles)
    minimum, maximum = cuts[0], cuts[-1]
    isolate_minimum = quantiles[0] == quantiles[1]
    labels = [f"< {float(minimum)}"]
    if isolate_minimum:
        labels.append(f"= {float(minimum)}")
    for index, (left, right) in enumerate(zip(cuts, cuts[1:])):
        opening = "[" if index == 0 and not isolate_minimum else "("
        labels.append(f"{opening}{float(left)}, {float(right)}]")
    labels.append(f"> {float(maximum)}")

    boundaries = cuts if isolate_minimum else cuts[1:]

    def frequencies(values: np.ndarray) -> np.ndarray:
        memberships = np.searchsorted(boundaries, values, side="left") + 1
        memberships[values < minimum] = 0
        counts = np.bincount(memberships, minlength=len(labels))
        return counts / len(values)

    return frequencies(reference), frequencies(comparison), tuple(labels)


def _psi(reference: np.ndarray, comparison: np.ndarray) -> float:
    """Regularize each empirical proportion equally to avoid logarithms of zero.

    For k bins, p' = (p + epsilon) / (1 + k * epsilon), identically for q'.
    Smoothing proportions (rather than counts) preserves an exact zero score
    for identical proportions, even when the sample sizes differ.
    """
    normalizer = 1 + len(reference) * EPSILON
    p = (reference + EPSILON) / normalizer
    q = (comparison + EPSILON) / normalizer
    return float(np.sum((q - p) * np.log(q / p)))


def compare_features(
    reference: pd.DataFrame,
    comparison: pd.DataFrame,
    features: Mapping[str, str],
    config: DriftConfig = DriftConfig(),
) -> tuple[FeatureDrift, ...]:
    """Calculate per-feature PSI for already aligned dates, schema and units.

    Missing/non-finite values are excluded from the histogram and counted.
    Insufficient observations or an absent feature have no numeric score.
    The caller checks temporal separation and source/schema compatibility.
    """
    results: list[FeatureDrift] = []
    for feature, unit in features.items():
        ref, ref_error = _finite_values(reference, feature)
        cmp, cmp_error = _finite_values(comparison, feature)
        reason = None
        distribution = ()
        score = None
        status = "UNAVAILABLE"
        if ref_error:
            reason = f"Référence : {ref_error} ({feature})."
        elif cmp_error:
            reason = f"Comparaison : {cmp_error} ({feature})."
        elif min(len(ref), len(cmp)) < config.min_observations:
            reason = (
                f"Observations valides insuffisantes (minimum {config.min_observations} "
                "pour chaque période)."
            )
        else:
            p, q, labels = _distribution(ref, cmp, config.bins)
            score = _psi(p, q)
            status = classify_score(score, config)
            distribution = tuple(
                DistributionBin(label, float(ref_fraction), float(cmp_fraction))
                for label, ref_fraction, cmp_fraction in zip(labels, p, q)
            )
        results.append(FeatureDrift(
            feature=feature,
            unit=unit,
            score=score,
            status=status,
            reference_count=len(ref),
            comparison_count=len(cmp),
            reference_missing=len(reference) - len(ref),
            comparison_missing=len(comparison) - len(cmp),
            warning_threshold=config.warning_threshold,
            drift_threshold=config.drift_threshold,
            reason=reason,
            distribution=distribution,
        ))
    return tuple(results)


def overall_status(results: Iterable[FeatureDrift]) -> str:
    """Prioritize alerts, with STABLE reserved for full feature coverage."""
    statuses = {result.status for result in results}
    for status in ("DRIFT", "WARNING", "UNAVAILABLE"):
        if status in statuses:
            return status
    return "STABLE" if statuses else "UNAVAILABLE"

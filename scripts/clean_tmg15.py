"""Nettoyage et contrôles qualité TMGROUP-15."""

import hashlib
import json
from pathlib import Path

import pandas as pd

SOURCE = Path("datasets/tmg14/weather_2021_2025.csv")
OUTPUT = Path("data/processed/weather_clean.csv")
REPORT_DIR = Path("reports/tmg15")

REQUIRED = [
    "date",
    "temperature_mean_c",
    "temperature_max_c",
    "temperature_min_c",
    "precipitation_sum_mm",
    "wind_speed_max_kmh",
    "shortwave_radiation_sum_mj_m2",
    "et0_fao_mm",
    "relative_humidity_mean_pct",
    "relative_humidity_hours_missing",
]

NUMERIC = REQUIRED[1:]

def main():
    if not SOURCE.exists():
        raise FileNotFoundError(f"Source introuvable : {SOURCE}")

    df = pd.read_csv(SOURCE)

    missing_columns = set(REQUIRED) - set(df.columns)
    if missing_columns:
        raise ValueError(f"Colonnes absentes : {sorted(missing_columns)}")

    df["date"] = pd.to_datetime(df["date"], errors="coerce")

    for col in NUMERIC:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    issues = []

    if df["date"].isna().any():
        issues.append("Dates invalides ou manquantes")

    dates = df["date"].dropna()

    if not dates.is_monotonic_increasing:
        issues.append("Dates non ordonnées")

    if dates.duplicated().any():
        issues.append("Dates dupliquées")

    expected = pd.date_range("2021-01-01", "2025-12-31", freq="D")
    if len(expected.difference(dates)) > 0:
        issues.append("Dates manquantes")

    if len(dates[~dates.isin(expected)]) > 0:
        issues.append("Dates hors période")

    for col in NUMERIC:
        if df[col].isna().any():
            issues.append(f"Valeurs manquantes : {col}")

    valid = df.dropna(subset=NUMERIC + ["date"])

    if not (valid["temperature_min_c"] <= valid["temperature_mean_c"]).all():
        issues.append("Température minimale supérieure à la moyenne")

    if not (valid["temperature_mean_c"] <= valid["temperature_max_c"]).all():
        issues.append("Température moyenne supérieure au maximum")

    ranges = {
        "relative_humidity_mean_pct": (0, 100),
        "relative_humidity_hours_missing": (0, 24),
    }

    for col, (minimum, maximum) in ranges.items():
        if not valid[col].between(minimum, maximum).all():
            issues.append(f"Valeurs hors plage : {col}")

    for col in [
        "precipitation_sum_mm",
        "wind_speed_max_kmh",
        "shortwave_radiation_sum_mj_m2",
        "et0_fao_mm",
    ]:
        if (valid[col] < 0).any():
            issues.append(f"Valeurs négatives : {col}")

    if issues:
        print("ANOMALIES DÉTECTÉES :")
        for issue in issues:
            print("-", issue)
        raise SystemExit("Export interrompu.")

    empty_columns = [
        col for col in df.columns if df[col].isna().all()
    ]

    cleaned = df.drop(columns=empty_columns).copy()
    cleaned["date"] = cleaned["date"].dt.strftime("%Y-%m-%d")

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)

    cleaned.to_csv(OUTPUT, index=False, encoding="utf-8")

    coverage = {}
    for col in NUMERIC:
        coverage[col] = {
            "present": int(df[col].notna().sum()),
            "missing": int(df[col].isna().sum()),
            "coverage_percent": round(float(df[col].notna().mean() * 100), 2),
        }

    yearly = {}
    dated = df.dropna(subset=["date"]).copy()
    dated["year"] = dated["date"].dt.year

    for year, group in dated.groupby("year"):
        yearly[str(year)] = {
            col: round(float(group[col].notna().mean() * 100), 2)
            for col in NUMERIC
        }

    source_hash = hashlib.sha256(SOURCE.read_bytes()).hexdigest()

    report = {
        "source": str(SOURCE),
        "source_sha256": source_hash,
        "observations_source": len(df),
        "observations_exported": len(cleaned),
        "rows_excluded": 0,
        "columns_removed_all_null": empty_columns,
        "imputation_applied": False,
        "date_start": str(dates.min().date()),
        "date_end": str(dates.max().date()),
        "variable_coverage": coverage,
        "yearly_coverage": yearly,
    }

    json_path = REPORT_DIR / "quality_report.json"
    json_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    lines = [
        "# Rapport qualité — TMGROUP-15",
        "",
        f"- Observations source : {len(df)}",
        f"- Observations exportées : {len(cleaned)}",
        "- Lignes exclues : 0",
        f"- Période : {dates.min().date()} à {dates.max().date()}",
        f"- Colonnes entièrement vides retirées : {', '.join(empty_columns) or 'Aucune'}",
        "- Imputation : aucune, réservée au preprocessing temporel.",
        "",
        "## Couverture par variable",
        "",
        "| Variable | Présentes | Manquantes | Couverture |",
        "|---|---:|---:|---:|",
    ]

    for col, values in coverage.items():
        lines.append(
            f"| {col} | {values['present']} | {values['missing']} | "
            f"{values['coverage_percent']} % |"
        )

    lines.extend(["", "## Couverture annuelle", ""])

    for year, values in yearly.items():
        lines.append(f"### {year}")
        for col, percentage in values.items():
            lines.append(f"- {col} : {percentage} %")

    lines.extend([
        "",
        "## Traçabilité",
        "",
        f"- SHA-256 source : `{source_hash}`",
        "- Les lignes n'ont pas été supprimées.",
        "- Les valeurs extrêmes plausibles sont conservées.",
        "- Les colonnes entièrement vides sont documentées avant retrait.",
    ])

    md_path = REPORT_DIR / "quality_report.md"
    md_path.write_text("\n".join(lines), encoding="utf-8")

    print("NETTOYAGE TMGROUP-15 : OK")
    print("Dataset :", OUTPUT)
    print("Rapport Markdown :", md_path)
    print("Rapport JSON :", json_path)
    print("Observations :", len(cleaned))
    print("Colonnes vides retirées :", empty_columns)


if __name__ == "__main__":
    main()

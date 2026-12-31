"""Streamlit dashboard for the Irrigation Edge AI demonstration."""

from __future__ import annotations

from datetime import date, timedelta
import math
import os
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

from dashboard.services.data import (
    DEFAULT_DATASET_PATH,
    DashboardData,
    load_dashboard_data,
    quality_summary,
)
from dashboard.services.dataops import (
    DEFAULT_REPORTS_PATH,
    PipelineHistory,
    load_pipeline_history,
)
from dashboard.services.model import (
    DEFAULT_MODEL_PATH,
    build_prediction_features,
    load_local_model_metadata,
    predict_observation,
)
from dashboard.services.monitoring import (
    DEFAULT_EDGE_API_URL,
    DEFAULT_METRICS_PATH,
    EdgeAPIError,
    edge_api_health,
    load_mlflow_run,
    load_model_info,
    mlflow_health,
    predict_with_edge_api,
)
from irrigation_edge_ai.data_drift import DriftConfig
from irrigation_edge_ai.drift_monitoring import build_drift_report
from irrigation_edge_ai.modeling import ModelingError


st.set_page_config(
    page_title="Irrigation Edge AI",
    page_icon="🌱",
    layout="wide",
)


@st.cache_data(ttl=60, show_spinner=False)
def get_dashboard_data(dataset_path: str) -> DashboardData:
    return load_dashboard_data(Path(dataset_path))


@st.cache_data(ttl=30, show_spinner=False)
def get_pipeline_history(report_path: str) -> PipelineHistory:
    return load_pipeline_history(Path(report_path))


@st.cache_data(ttl=10, show_spinner=False)
def get_edge_health(
    base_url: str,
) -> tuple[bool, str, dict[str, object] | None]:
    return edge_api_health(base_url)


def _display_value(value: object, unit: str, digits: int = 1) -> str:
    if pd.isna(value):
        return "Non disponible"
    return f"{float(value):.{digits}f} {unit}"


def _filtered_observations(
    observations: pd.DataFrame, period_days: int | None
) -> pd.DataFrame:
    if observations.empty or period_days is None:
        return observations
    cutoff = observations["date"].max() - pd.Timedelta(days=period_days - 1)
    return observations.loc[observations["date"] >= cutoff]


def _latest_observation(observations: pd.DataFrame) -> pd.Series | None:
    if observations.empty:
        return None
    return observations.sort_values("date").iloc[-1]


@st.cache_data(ttl=60, show_spinner=False)
def _cached_edge_prediction(
    observations: pd.DataFrame,
    parcel: str,
    issue_date: date,
    base_url: str,
    model_version: str,
) -> dict[str, object]:
    features = build_prediction_features(
        observations,
        parcel=parcel,
        issue_date=issue_date,
    )
    result = predict_with_edge_api(features, base_url)
    if result.get("model_version") != model_version:
        raise EdgeAPIError(
            "La version de /predict ne correspond pas à la version annoncée "
            "par /health."
        )
    return result


def _prediction_result(
    observations: pd.DataFrame,
    *,
    parcel: str,
    issue_date: date,
    model_path: Path,
    edge_url: str,
    edge_available: bool,
    edge_health: dict[str, object] | None,
) -> tuple[dict[str, object], dict[str, object]]:
    if edge_available:
        result = _cached_edge_prediction(
            observations,
            parcel,
            issue_date,
            edge_url,
            str((edge_health or {}).get("model_version", "")),
        )
        if result.get("target") != "net_irrigation_proxy_mm_day":
            raise EdgeAPIError("La cible de l'API Edge est incompatible.")
        if "proxy" not in str(result.get("target_status", "")).lower():
            raise EdgeAPIError("La cible Edge n'est pas identifiée comme proxy.")
        return result, {
            "algorithm": result.get("algorithm"),
            "model_version": result.get("model_version"),
            "source": result.get("source"),
            "target_status": result.get("target_status"),
            "unit": result.get("unit"),
            "horizon_days": result.get("horizon_days"),
            "mode": "API Edge",
        }

    build_prediction_features(
        observations,
        parcel=parcel,
        issue_date=issue_date,
    )
    metadata, error = load_local_model_metadata(model_path)
    if metadata is None:
        raise ModelingError(
            "API Edge indisponible et modèle local indisponible : "
            f"{error or 'métadonnées absentes'}"
        )
    result = predict_observation(
        observations,
        parcel=parcel,
        issue_date=issue_date,
        model_path=model_path,
    )
    return result, {**metadata, "mode": "Modèle local"}


def _show_data_health(data: DashboardData) -> None:
    if data.postgres_status.startswith("Disponible"):
        st.success(f"PostgreSQL : {data.postgres_status}")
    elif data.postgres_status == "Non configuré":
        st.info("PostgreSQL : Non disponible (variables d'environnement absentes).")
    else:
        st.warning(f"PostgreSQL : {data.postgres_status}")
    if data.postgres_error:
        st.caption(data.postgres_error)
    if data.sensor_status != "Disponible":
        st.caption(f"Tables de capteurs : {data.sensor_status}")


def _overview(
    data: DashboardData,
    selected_parcel: str,
    edge_url: str,
    edge_available: bool,
    edge_health: dict[str, object] | None,
) -> None:
    st.title("Irrigation Edge AI")
    st.write(
        "Prototype de démonstration pour explorer les données météo et "
        "le proxy de besoin en irrigation J+1."
    )
    st.caption(f"Parcelle / point sélectionné : {selected_parcel} · {data.source}")

    selected = data.weather_observations.loc[
        data.weather_observations["parcel"] == selected_parcel
    ]
    latest = _latest_observation(selected)
    if latest is None:
        st.info("Aucune observation météo quotidienne disponible pour cette parcelle.")
        return

    model_path = Path(os.getenv("MODEL_PATH", DEFAULT_MODEL_PATH))
    prediction_value = "Non disponible"
    model_details = None
    prediction_error = None
    try:
        result, model_details = _prediction_result(
            selected,
            parcel=selected_parcel,
            issue_date=latest["date"].date(),
            model_path=model_path,
            edge_url=edge_url,
            edge_available=edge_available,
            edge_health=edge_health,
        )
        prediction_value = f"{result['prediction_mm_day']:.3f} {result['unit']}"
    except (ModelingError, EdgeAPIError, OSError, ValueError, KeyError) as error:
        prediction_error = str(error)

    indicators = [
        (
            "Température moyenne (dernière météo)",
            _display_value(latest["temperature_mean_c"], "°C"),
        ),
        ("Humidité relative", _display_value(latest["relative_humidity_mean_pct"], "%")),
        ("Précipitations", _display_value(latest["precipitation_sum_mm"], "mm/jour")),
        ("Besoin prédit J+1 (proxy)", prediction_value),
        ("Dernière observation météo", latest["date"].strftime("%Y-%m-%d")),
    ]
    for column, (label, value) in zip(st.columns(len(indicators)), indicators):
        column.metric(label, value)
    st.caption(
        f"Origine météo : {latest['source']} · horizon du modèle : J+1 · "
        "les données ne sont pas des mesures météo en temps réel."
    )
    if model_details:
        st.caption(
            f"Modèle utilisé : {model_details.get('algorithm') or 'Non disponible'} · "
            f"version : {model_details.get('model_version') or 'Non disponible'} · "
            f"provenance : {model_details.get('source') or 'Non disponible'} · "
            f"horizon : J+{model_details.get('horizon_days') or 'Non disponible'}"
        )
    if prediction_error:
        st.warning(f"Prédiction indisponible : {prediction_error}")


def _data_visualization(
    weather_observations: pd.DataFrame,
    sensor_measurements: pd.DataFrame,
    selected_parcel: str,
) -> None:
    st.header("Visualisation des données")
    period = st.selectbox(
        "Période (par rapport à la dernière observation météo)",
        ("30 jours", "90 jours", "365 jours", "Toute la période"),
    )
    period_days = {
        "30 jours": 30,
        "90 jours": 90,
        "365 jours": 365,
        "Toute la période": None,
    }[period]
    weather = weather_observations.loc[
        weather_observations["parcel"] == selected_parcel
    ]
    if weather.empty:
        st.info("Aucune observation météo quotidienne pour cette parcelle.")
    else:
        filtered = _filtered_observations(weather, period_days)
        st.caption(f"{len(filtered)} observations météo quotidiennes affichées")
        for column, title, unit in (
            ("temperature_mean_c", "Température moyenne météo", "°C"),
            ("relative_humidity_mean_pct", "Humidité relative météo", "%"),
            ("precipitation_sum_mm", "Précipitations météo", "mm/jour"),
            ("et0_fao_mm", "Évapotranspiration de référence", "mm/jour"),
        ):
            chart_data = filtered.loc[filtered[column].notna()]
            if chart_data.empty:
                st.info(f"{title} : aucune valeur disponible.")
                continue
            figure = px.line(
                chart_data,
                x="date",
                y=column,
                title=title,
                labels={"date": "Date", column: unit},
                markers=True,
            )
            st.plotly_chart(figure, width="stretch")
        st.dataframe(
            filtered.sort_values("date", ascending=False).head(20),
            width="stretch",
            hide_index=True,
        )

    st.subheader("Mesures capteurs")
    sensors = sensor_measurements.loc[
        sensor_measurements["parcel"] == selected_parcel
    ]
    if sensors.empty:
        st.info("Aucune mesure capteur disponible pour cette parcelle.")
        return
    sensor_period = _filtered_observations(sensors, period_days)
    st.caption(
        f"{len(sensor_period)} mesures capteurs affichées · "
        "série distincte des observations météo quotidiennes"
    )
    for column, title, unit in (
        ("air_temperature_c", "Température mesurée par capteur", "°C"),
        ("relative_humidity_pct", "Humidité mesurée par capteur", "%"),
        ("soil_moisture_pct", "Humidité du sol mesurée par capteur", "%"),
    ):
        chart_data = sensor_period.loc[sensor_period[column].notna()]
        if chart_data.empty:
            continue
        figure = px.line(
            chart_data,
            x="date",
            y=column,
            color="sensor_id",
            title=title,
            labels={"date": "Horodatage", column: unit, "sensor_id": "Capteur"},
            markers=True,
        )
        st.plotly_chart(figure, width="stretch")
    st.dataframe(
        sensor_period.sort_values("date", ascending=False).head(20),
        width="stretch",
        hide_index=True,
    )


def _prediction(
    data: DashboardData,
    selected_parcel: str,
    edge_url: str,
    edge_available: bool,
    edge_health: dict[str, object] | None,
) -> None:
    st.header("Prédiction IA")
    st.warning(
        "La cible du modèle est un proxy agronomique simulé, pas une mesure "
        "d'irrigation terrain ni un conseil agronomique. Les données disponibles "
        "sont historiques ou rejouées."
    )
    parcel_data = data.weather_observations.loc[
        data.weather_observations["parcel"] == selected_parcel
    ].sort_values("date")
    if parcel_data.empty:
        st.info("Aucune observation météo quotidienne ne peut être sélectionnée.")
        return
    available_dates = [
        timestamp.date()
        for timestamp in parcel_data["date"].dropna().drop_duplicates()
    ]
    issue_date = st.selectbox(
        "Observation météo à charger (date d'émission J)",
        available_dates,
        index=len(available_dates) - 1,
        format_func=date.isoformat,
    )
    st.caption(
        f"Horizon demandé : J+1, soit le {issue_date + timedelta(days=1)}. "
        "Seules huit observations météo quotidiennes complètes et uniques "
        "sont compatibles."
    )
    try:
        build_prediction_features(
            parcel_data,
            parcel=selected_parcel,
            issue_date=issue_date,
        )
        input_error = None
    except ModelingError as error:
        input_error = str(error)
        st.warning(f"Fenêtre météo incompatible : {input_error}")

    model_path = Path(os.getenv("MODEL_PATH", DEFAULT_MODEL_PATH))
    if not edge_available and not model_path.is_file():
        st.info(
            "L'API Edge est indisponible et aucun artefact local n'est chargé. "
            "La prédiction est désactivée."
        )
    if st.button(
        "Exécuter le modèle disponible",
        type="primary",
        disabled=input_error is not None,
    ):
        try:
            result, model_details = _prediction_result(
                parcel_data,
                parcel=selected_parcel,
                issue_date=issue_date,
                model_path=model_path,
                edge_url=edge_url,
                edge_available=edge_available,
                edge_health=edge_health,
            )
        except (ModelingError, EdgeAPIError, OSError, ValueError, KeyError) as error:
            st.error(f"Prédiction indisponible : {error}")
            return
        info = load_model_info(
            Path(os.getenv("MODEL_METADATA_PATH", DEFAULT_METRICS_PATH))
        )
        expected_target = (
            info.metadata.get("target") if info.metadata is not None else None
        )
        if expected_target and result["target"] != expected_target:
            st.error("La cible du modèle chargé ne correspond pas aux métadonnées.")
            return
        st.metric(
            f"{result['target']} · {result['unit']}",
            f"{result['prediction_mm_day']:.3f} {result['unit']}",
        )
        st.write(
            f"Mode : **{model_details['mode']}** · "
            f"modèle : **{model_details.get('algorithm') or result.get('model', 'Non disponible')}** · "
            f"version : **{model_details.get('model_version') or 'Non disponible'}** · "
            f"provenance : **{model_details.get('source') or 'Non disponible'}** · "
            f"unité : **{result['unit']}** · horizon : **J+{result['horizon_days']}** · "
            f"date cible : **{result.get('date') or issue_date + timedelta(days=1)}**"
        )
        if result.get("missing_feature_count", 0):
            st.warning(
                f"{result['missing_feature_count']} variables du modèle manquent "
                "et sont imputées par le prétraitement ajusté à l'entraînement."
            )
        st.caption(
            "La prédiction reprend le pipeline d'inférence du dépôt. Sa fiabilité "
            "est limitée par une cible proxy, un point ERA5 de démonstration et "
            "l'absence de validation sur des parcelles indépendantes."
        )


def _dataops_monitoring(data: DashboardData, report_path: str) -> None:
    st.header("DataOps Monitoring")
    _show_data_health(data)
    summary = quality_summary(data.weather_observations)
    latest = _latest_observation(data.weather_observations)
    columns = st.columns(4)
    columns[0].metric("Observations météo", summary["observations"])
    columns[1].metric(
        "Dernière observation",
        latest["date"].strftime("%Y-%m-%d") if latest is not None else "Non disponible",
    )
    if latest is None:
        freshness = "Non disponible"
    else:
        age = pd.Timestamp.now(tz="UTC") - latest["date"]
        freshness = f"{age.days} jours"
    columns[2].metric("Fraîcheur des données", freshness)
    columns[3].metric(
        "Complétude",
        (
            f"{100 * (1 - summary['missing_values'] / summary['measured_cells']):.1f} %"
            if summary["measured_cells"]
            else "Non disponible"
        ),
    )
    st.write(f"Sources : {data.source}")
    history = get_pipeline_history(report_path)
    st.subheader("Pipeline irrigation_daily_dataops")
    if history.latest is None:
        st.info("Aucun rapport d'exécution disponible.")
    else:
        latest_run = history.latest
        if latest_run.status == "SUCCESS":
            st.success(f"Dernière exécution : {latest_run.status}")
        else:
            st.error(f"Dernière exécution : {latest_run.status}")
        run_columns = st.columns(4)
        run_columns[0].metric(
            "Date d'exécution",
            latest_run.execution_at or latest_run.issue_date or "Non disponible",
        )
        run_columns[1].metric(
            "Durée",
            (
                f"{latest_run.duration_seconds:.3f} s"
                if latest_run.duration_seconds is not None
                else "Non disponible"
            ),
        )
        run_columns[2].metric(
            "Observations traitées",
            (
                str(latest_run.observations_processed)
                if latest_run.observations_processed is not None
                else "Non disponible"
            ),
        )
        run_columns[3].metric("Run ID", latest_run.run_id)
        st.caption(
            f"Date logique : {latest_run.issue_date or 'Non disponible'} · "
            f"horodatage : {latest_run.execution_time_source}"
        )
        if latest_run.errors:
            st.error("Erreurs : " + " · ".join(latest_run.errors))
        elif latest_run.status == "SUCCESS":
            st.caption("Le rapport ne signale aucune erreur.")
    for error in history.errors:
        st.warning(f"Rapport DataOps : {error}")
    if history.runs:
        st.dataframe(
            [
                {
                    "Run ID": run.run_id,
                    "Statut": run.status,
                    "Date d'exécution": run.execution_at,
                    "Date logique": run.issue_date,
                    "Durée (s)": run.duration_seconds,
                    "Observations": run.observations_processed,
                    "Erreurs": " · ".join(run.errors),
                }
                for run in history.runs
            ],
            width="stretch",
            hide_index=True,
        )


def _weather_drift(
    dataset_path: Path,
    metadata: dict[str, object] | None,
    active_version: str | None,
) -> None:
    st.subheader("Suivi de dérive des données météo (PSI)")
    sources = {
        "historical": "CSV historique rejoué (hors entraînement)",
        "postgres": "PostgreSQL (observations météo)",
    }
    source_column, window_column, end_column = st.columns(3)
    source = source_column.selectbox(
        "Source de comparaison",
        tuple(sources),
        format_func=sources.__getitem__,
        key="drift_source",
    )
    window_days = window_column.number_input(
        "Fenêtre de comparaison (jours)",
        min_value=1,
        max_value=3650,
        value=30,
        step=1,
        key="drift_window_days",
    )
    end_date = end_column.date_input(
        "Fin de fenêtre (facultative)",
        value=None,
        key="drift_end_date",
        help=(
            "Laisser vide pour utiliser la dernière date complète du CSV, "
            "ou la veille pour PostgreSQL."
        ),
    )
    report = build_drift_report(
        dataset_path,
        metadata,
        source=source,
        config=DriftConfig(window_days=int(window_days)),
        end_date=end_date,
    )
    config = report.config
    st.caption(
        f"Seuils PSI heuristiques : STABLE < {config.warning_threshold:.2f} · "
        f"WARNING entre {config.warning_threshold:.2f} inclus et "
        f"{config.drift_threshold:.2f} exclu · "
        f"DRIFT ≥ {config.drift_threshold:.2f}. "
        f"Minimum : {config.min_observations} valeurs valides par période et variable."
    )
    if report.status == "UNAVAILABLE":
        reason = report.reason or "référence ou données insuffisantes"
        st.info(f"Suivi de dérive : Non disponible ({reason})")
    elif report.status == "DRIFT":
        st.error("Suivi de dérive : DRIFT — dérive détectée.")
    elif report.status == "WARNING":
        st.warning("Suivi de dérive : WARNING — évolution des distributions à surveiller.")
    elif report.status == "STABLE":
        st.success("Suivi de dérive : STABLE")
    if report.reason and report.status != "UNAVAILABLE":
        st.caption(report.reason)

    if report.model_version:
        st.write(
            f"Modèle de référence (entraînement enregistré) : **{report.model_name}** · "
            f"version **{report.model_version}** · provenance {report.model_source}."
        )
        if report.model_run_id:
            st.caption(f"Run d'entraînement MLflow : {report.model_run_id}")
        if active_version and active_version != report.model_version:
            st.warning(
                f"Le suivi de dérive du modèle actif ({active_version}) est non disponible. "
                f"Les résultats ci-dessous concernent l'entraînement enregistré "
                f"({report.model_version})."
            )
        elif not active_version:
            st.caption(
                "Version du modèle actif non vérifiée. "
                "Les résultats concernent la référence d'entraînement enregistrée."
            )
    if report.dataset_sha256:
        st.caption(f"Empreinte SHA-256 du dataset de référence : `{report.dataset_sha256}`")
    if report.reference_start and report.reference_end:
        st.write(
            f"Référence (dates des exemples d'entraînement) : "
            f"**{report.reference_start} → {report.reference_end}** · "
            f"{report.reference_count} observations."
        )
    if report.training_start and report.training_end:
        st.caption(f"Bornes du split train : {report.training_start} → {report.training_end}")
    if report.reference_source:
        st.caption(f"Source de référence : {report.reference_source}")
    if report.comparison_window_start and report.comparison_window_end:
        st.write(
            f"Fenêtre de comparaison : "
            f"**{report.comparison_window_start} → {report.comparison_window_end}** · "
            f"{report.comparison_count} observations sur "
            f"{report.comparison_expected_count} jours, "
            f"{report.comparison_missing_days} jour(s) sans observation."
        )
    if report.comparison_start and report.comparison_end:
        st.caption(
            f"Dates observées : {report.comparison_start} → {report.comparison_end}."
        )
    st.write(f"Source de comparaison : {report.comparison_source or sources[source]}")

    if report.features:
        st.dataframe(
            [
                {
                    "Variable": result.feature,
                    "Unité": result.unit,
                    "PSI": result.score,
                    "Statut": result.status,
                    "Référence (valides)": result.reference_count,
                    "Comparaison (valides)": result.comparison_count,
                    "Référence (manquantes)": result.reference_missing,
                    "Comparaison (manquantes)": result.comparison_missing,
                    "Motif": result.reason,
                }
                for result in report.features
            ],
            column_config={"PSI": st.column_config.NumberColumn(format="%.4f")},
            width="stretch",
            hide_index=True,
        )
        unavailable = [
            result.feature for result in report.features if result.status == "UNAVAILABLE"
        ]
        if unavailable:
            st.caption(f"Variables non disponibles : {', '.join(unavailable)}.")
        distributions = {
            result.feature: result for result in report.features if result.distribution
        }
        if distributions:
            feature = st.selectbox(
                "Distribution à comparer", tuple(distributions), key="drift_distribution"
            )
            result = distributions[feature]
            figure = px.bar(
                pd.DataFrame(
                    {
                        "Intervalle": entry.label,
                        "Référence (%)": 100 * entry.reference_fraction,
                        "Comparaison (%)": 100 * entry.comparison_fraction,
                    }
                    for entry in result.distribution
                ),
                x=["Référence (%)", "Comparaison (%)"],
                y="Intervalle",
                orientation="h",
                barmode="group",
                labels={"value": "Fréquence (%)", "variable": "Période"},
            )
            figure.update_yaxes(autorange="reversed")
            st.plotly_chart(figure, width="stretch")
            st.caption("Fréquences observées dans les intervalles calculés sur la référence.")

    st.caption(
        "Les distributions concernent les variables météo J+1 construites avant "
        "l'imputation et la standardisation. La saisonnalité météorologique peut "
        "expliquer un décalage de distribution sur une courte fenêtre. "
        "La dérive des données météo seule ne suffit pas à démontrer une "
        "dégradation des performances du modèle. L'évaluation des performances "
        "exige des valeurs cibles réelles."
    )


def _model_monitoring(
    edge_url: str,
    edge_available: bool,
    edge_message: str,
    edge_health: dict[str, object] | None,
    *,
    dataset_path: Path,
) -> None:
    st.header("Model Monitoring")
    tracking_uri = os.getenv("MLFLOW_TRACKING_URI")
    available, message = mlflow_health(tracking_uri)
    info = load_model_info(Path(os.getenv("MODEL_METADATA_PATH", DEFAULT_METRICS_PATH)))
    if info.metadata is None:
        st.info(f"Métadonnées modèle : Non disponible ({info.error})")
    else:
        metadata = info.metadata
        model_name = metadata.get("selected_model")
        model_name = model_name if isinstance(model_name, str) else None
        validation_metrics = metadata.get("validation_metrics")
        validation = (
            validation_metrics.get(model_name, {})
            if isinstance(validation_metrics, dict)
            else {}
        )
        training_data = metadata.get("input", {})
        mlflow = metadata.get("mlflow", {})
        training_data = training_data if isinstance(training_data, dict) else {}
        mlflow = mlflow if isinstance(mlflow, dict) else {}
        st.write(f"Nom du modèle : **{model_name or 'Non disponible'}**")
        mlflow_runs = mlflow.get("runs", {})
        model_run = mlflow_runs.get(model_name, {}) if isinstance(mlflow_runs, dict) else {}
        run_id = model_run.get("run_id") if isinstance(model_run, dict) else None
        run_id = run_id if isinstance(run_id, str) else None
        if available:
            mlflow_run, mlflow_error = load_mlflow_run(tracking_uri, run_id)
        else:
            mlflow_run, mlflow_error = None, message
        measured_metrics = (
            mlflow_run.get("metrics", {})
            if mlflow_run is not None
            else validation
        )
        cols = st.columns(3)
        cols[0].metric(
            "MAE de validation (mm/jour)",
            _format_metric(measured_metrics, "mae_mm_day"),
        )
        cols[1].metric(
            "RMSE de validation (mm/jour)",
            _format_metric(measured_metrics, "rmse_mm_day"),
        )
        cols[2].metric(
            "Run MLflow",
            str(run_id or "Non disponible"),
        )
        if mlflow_run is not None:
            st.write(
                f"Expérience MLflow réelle : **{mlflow_run['experiment_name']}** · "
                f"statut : **{mlflow_run['status']}** · "
                f"début : **{mlflow_run['start_time'] or 'Non disponible'}**"
            )
            st.caption("Métriques lues dans le run MLflow sélectionné.")
        else:
            st.write(
                "Expérience enregistrée : "
                f"**{mlflow.get('experiment_name', 'Non disponible')}**"
            )
            if mlflow_error:
                st.caption(
                    "Serveur/run MLflow non consultable; affichage des métriques "
                    f"de validation enregistrées avec l'entraînement. {mlflow_error}"
                )
        st.write(
            "Dataset historique enregistré : "
            f"{training_data.get('rows', 'Non disponible')} lignes, "
            f"{training_data.get('date_start', 'Non disponible')} → "
            f"{training_data.get('date_end', 'Non disponible')}"
        )
        st.write(f"Statut de tracking enregistré : {mlflow.get('status', 'Non disponible')}")
        st.caption(
            "Les MAE/RMSE sont des métriques mesurées pendant la validation "
            "temporelle 2024 contre "
            "le proxy agronomique uniquement, pas contre une irrigation mesurée."
        )

    active_version = None
    if edge_available:
        active_version = (edge_health or {}).get("model_version")
        st.write(
            f"Backend actif : **API Edge** · version de `/health` : "
            f"**{(edge_health or {}).get('model_version', 'Non disponible')}**"
        )
        st.caption(f"Endpoint configuré : {edge_url}/health et {edge_url}/predict.")
        st.caption(
            "La provenance, l'unité et l'horizon du modèle servi sont "
            "affichés avec chaque réponse réelle de `/predict`."
        )
    else:
        local_metadata, local_error = load_local_model_metadata(
            Path(os.getenv("MODEL_PATH", DEFAULT_MODEL_PATH))
        )
        if local_metadata is not None:
            active_version = local_metadata.get("model_version")
            st.write(
                f"Backend actif : **modèle local** · version : "
                f"**{local_metadata.get('model_version') or 'Non disponible'}** · "
                f"provenance : **{local_metadata['source']}** · "
                f"unité : **{local_metadata['unit']}** · "
                f"horizon : **J+{local_metadata['horizon_days']}**"
            )
            st.caption(
                "API Edge indisponible; le mode local documenté est utilisé. "
                f"État de l'API : {edge_message}"
            )
        else:
            st.write(
                f"API Edge : **Non disponible** ({edge_message}); "
                f"modèle local : **Non disponible** ({local_error or 'absent'})."
            )

    st.write(f"Serveur MLflow : **{'Disponible' if available else 'Non disponible'}**")
    if not available:
        st.caption(message)
    st.write(f"API Edge : **{'Disponible' if edge_available else 'Non disponible'}**")
    if not edge_available:
        st.caption(edge_message)
    _weather_drift(
        dataset_path,
        info.metadata,
        active_version if isinstance(active_version, str) else None,
    )
    st.write(
        "Limites : cible proxy non mesurée, point météo unique et absence "
        "d'évaluation sur des parcelles terrain indépendantes."
    )


def _format_metric(metrics: object, key: str) -> str:
    if not isinstance(metrics, dict):
        return "Non disponible"
    value = metrics.get(key)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        return "Non disponible"
    return f"{value:.4f}"


def _quality(data: DashboardData, selected_parcel: str) -> None:
    st.header("Qualité des données et capteurs")
    weather = data.weather_observations.loc[
        data.weather_observations["parcel"] == selected_parcel
    ]
    sensors = data.sensor_measurements.loc[
        data.sensor_measurements["parcel"] == selected_parcel
    ]
    weather_summary = quality_summary(weather)
    sensor_summary = quality_summary(sensors)
    columns = st.columns(5)
    columns[0].metric("Observations météo", weather_summary["observations"])
    columns[1].metric("Mesures capteurs", sensor_summary["observations"])
    columns[2].metric("Valeurs météo manquantes", weather_summary["missing_values"])
    columns[3].metric(
        "Anomalies météo",
        weather_summary["anomalous_observations"],
    )
    columns[4].metric(
        "Anomalies capteurs",
        sensor_summary["anomalous_observations"],
    )
    if not weather.empty:
        latest_weather = _latest_observation(weather)
        st.write(
            "Dernière observation météo quotidienne : "
            f"{latest_weather['date'].strftime('%Y-%m-%d')}"
        )
    if not sensors.empty:
        latest_sensor = _latest_observation(sensors)
        st.write(
            "Dernière mesure capteur : "
            f"{latest_sensor['date'].strftime('%Y-%m-%d %H:%M UTC')}"
        )
    if sensors["simulated"].notna().any():
        simulated_count = int(sensors["simulated"].fillna(False).sum())
        non_simulated_count = int(
            (sensors["simulated"].notna() & ~sensors["simulated"].fillna(True)).sum()
        )
        st.write(
            f"Mesures marquées simulées : {simulated_count} · "
            f"marquées non simulées : {non_simulated_count}"
        )
        if non_simulated_count:
            st.warning(
                "Le champ simulé=false ne prouve pas à lui seul qu'un capteur "
                "physique est opérationnel."
            )
    st.caption(
        "Observations météo et mesures capteurs sont contrôlées séparément. "
        "Contrôles de plausibilité : température [-80, 60] °C, "
        "humidité relative et humidité du sol [0, 100] %, précipitations et "
        "ET0 >= 0. Ces seuils génériques détectent des valeurs manifestement "
        "hors plage ; ils ne constituent pas une validation agronomique."
    )


def main() -> None:
    st.sidebar.title("Navigation")
    page = st.sidebar.radio(
        "Section",
        (
            "Vue générale",
            "Visualisation des données",
            "Prédiction IA",
            "DataOps Monitoring",
            "Model Monitoring",
            "Qualité des données et capteurs",
        ),
    )
    dataset_path = os.getenv("HISTORICAL_DATA_PATH", str(DEFAULT_DATASET_PATH))
    report_path = os.getenv("DATAOPS_REPORTS_PATH", str(DEFAULT_REPORTS_PATH))
    edge_url = os.getenv("EDGE_API_URL", DEFAULT_EDGE_API_URL).strip().rstrip("/")
    if edge_url:
        edge_available, edge_message, edge_health = get_edge_health(edge_url)
    else:
        edge_available = False
        edge_message = "désactivée par EDGE_API_URL vide"
        edge_health = None
    if page == "Model Monitoring":
        _model_monitoring(
            edge_url,
            edge_available,
            edge_message,
            edge_health,
            dataset_path=Path(dataset_path),
        )
        return

    data = get_dashboard_data(dataset_path)
    weather_observations = data.weather_observations
    sensor_measurements = data.sensor_measurements
    if weather_observations.empty and sensor_measurements.empty:
        st.error(
            "Aucune observation météo ni mesure capteur disponible. "
            "Vérifiez les sources configurées."
        )
        if data.postgres_error:
            st.caption(data.postgres_error)
        return

    parcels = sorted(
        set(weather_observations["parcel"].dropna().unique())
        | set(sensor_measurements["parcel"].dropna().unique())
    )
    selected_parcel = st.sidebar.selectbox("Parcelle / point météo", parcels)
    if page == "Vue générale":
        _overview(
            data,
            selected_parcel,
            edge_url,
            edge_available,
            edge_health,
        )
    elif page == "Visualisation des données":
        _data_visualization(
            weather_observations,
            sensor_measurements,
            selected_parcel,
        )
    elif page == "Prédiction IA":
        _prediction(
            data,
            selected_parcel,
            edge_url,
            edge_available,
            edge_health,
        )
    elif page == "DataOps Monitoring":
        _dataops_monitoring(data, report_path)
    else:
        _quality(data, selected_parcel)


if __name__ == "__main__":
    main()

"""Streamlit dashboard for the Irrigation Edge AI demonstration."""

from __future__ import annotations

from datetime import date, timedelta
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
from dashboard.services.model import DEFAULT_MODEL_PATH, predict_observation
from dashboard.services.monitoring import (
    DEFAULT_METRICS_PATH,
    load_model_info,
    mlflow_health,
)
from irrigation_edge_ai.modeling import ModelingError


st.set_page_config(
    page_title="Irrigation Edge AI",
    page_icon="🌱",
    layout="wide",
)


@st.cache_data(ttl=60, show_spinner=False)
def get_dashboard_data(dataset_path: str) -> DashboardData:
    return load_dashboard_data(Path(dataset_path))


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


@st.cache_data(ttl=300, show_spinner=False)
def _cached_prediction(
    observations: pd.DataFrame,
    parcel: str,
    issue_date: date,
    model_path: str,
) -> dict[str, object]:
    return predict_observation(
        observations,
        parcel=parcel,
        issue_date=issue_date,
        model_path=Path(model_path),
    )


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


def _overview(data: DashboardData, selected_parcel: str) -> None:
    st.title("Irrigation Edge AI")
    st.write(
        "Prototype de démonstration pour explorer les données météo et "
        "le proxy de besoin en irrigation J+1."
    )
    st.caption(
        f"Parcelle / point sélectionné : {selected_parcel} · "
        f"Origine : {data.source}"
    )

    selected = data.observations.loc[
        data.observations["parcel"] == selected_parcel
    ]
    latest = _latest_observation(selected)
    if latest is None:
        st.info("Aucune observation disponible pour cette parcelle.")
        return

    model_path = Path(os.getenv("MODEL_PATH", DEFAULT_MODEL_PATH))
    prediction_value = "Non disponible"
    prediction_error = None
    if model_path.is_file():
        try:
            result = _cached_prediction(
                selected,
                selected_parcel,
                latest["date"].date(),
                str(model_path),
            )
            prediction_value = (
                f"{result['prediction_mm_day']:.3f} {result['unit']}"
            )
        except (ModelingError, OSError, ValueError, KeyError) as error:
            prediction_error = str(error)

    indicators = [
        (
            "Température (dernière observation)",
            _display_value(latest["temperature_mean_c"], "°C"),
        ),
        ("Humidité relative", _display_value(latest["relative_humidity_mean_pct"], "%")),
        ("Précipitations", _display_value(latest["precipitation_sum_mm"], "mm/jour")),
    ]
    if selected["soil_moisture_pct"].notna().any():
        indicators.append(
            ("Humidité du sol", _display_value(latest["soil_moisture_pct"], "%"))
        )
    indicators.extend(
        [
            ("Besoin prédit J+1 (proxy)", prediction_value),
            ("Dernière mise à jour", latest["date"].strftime("%Y-%m-%d")),
        ]
    )
    for column, (label, value) in zip(st.columns(len(indicators)), indicators):
        column.metric(label, value)
    st.caption(
        "Dernière observation : "
        f"{latest['date'].strftime('%Y-%m-%d %H:%M UTC')} · "
        "horizon du modèle : J+1 · ce n'est pas une mesure météo en temps réel."
    )
    if prediction_error:
        st.warning(f"Prédiction indisponible : {prediction_error}")


def _data_visualization(
    observations: pd.DataFrame,
    selected_parcel: str,
) -> None:
    st.header("Visualisation des données")
    period = st.selectbox(
        "Période (par rapport à la dernière observation)",
        ("30 jours", "90 jours", "365 jours", "Toute la période"),
    )
    period_days = {
        "30 jours": 30,
        "90 jours": 90,
        "365 jours": 365,
        "Toute la période": None,
    }[period]
    parcel_data = observations.loc[observations["parcel"] == selected_parcel]
    filtered = _filtered_observations(parcel_data, period_days)
    st.caption(f"{len(filtered)} observations affichées · {selected_parcel}")
    if filtered.empty:
        st.info("Aucune observation à afficher sur la période choisie.")
        return

    charts = (
        ("temperature_mean_c", "Température moyenne", "°C"),
        ("relative_humidity_mean_pct", "Humidité relative", "%"),
        ("precipitation_sum_mm", "Précipitations", "mm/jour"),
        ("soil_moisture_pct", "Humidité du sol", "%"),
    )
    for column, title, unit in charts:
        chart_data = filtered.loc[filtered[column].notna()]
        if chart_data.empty:
            if column == "soil_moisture_pct":
                st.info("Humidité du sol : aucune mesure disponible.")
            else:
                st.warning(f"{title} : aucune valeur disponible.")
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


def _prediction(
    data: DashboardData,
    selected_parcel: str,
) -> None:
    st.header("Prédiction IA")
    st.warning(
        "La cible du modèle est un proxy agronomique simulé, pas une mesure "
        "d'irrigation terrain ni un conseil agronomique. Les données disponibles "
        "sont historiques ou rejouées."
    )
    if not Path(os.getenv("MODEL_PATH", DEFAULT_MODEL_PATH)).is_file():
        st.error(
            "Modèle local indisponible. Entraînez le modèle existant avec "
            "`python -m irrigation_edge_ai.modeling train` avant toute prédiction."
        )
        return

    parcel_data = data.observations.loc[
        data.observations["parcel"] == selected_parcel
    ].sort_values("date")
    if parcel_data.empty:
        st.info("Aucune observation existante ne peut être sélectionnée.")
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
    st.caption(f"Horizon : J+1, soit le {issue_date + timedelta(days=1)}.")
    if st.button("Exécuter le modèle entraîné", type="primary"):
        try:
            result = predict_observation(
                data.observations,
                parcel=selected_parcel,
                issue_date=issue_date,
                model_path=Path(os.getenv("MODEL_PATH", DEFAULT_MODEL_PATH)),
            )
        except (ModelingError, OSError, ValueError, KeyError) as error:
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
            f"Modèle : **{result['model']}** · "
            f"horizon : **{result['horizon_days']} jour** · "
            f"date cible : **{result['date']}**"
        )
        if result["missing_feature_count"]:
            st.warning(
                f"{result['missing_feature_count']} variables du modèle manquent "
                "et sont imputées par le prétraitement ajusté à l'entraînement."
            )
        st.caption(
            "La prédiction reprend le pipeline d'inférence du dépôt. Sa fiabilité "
            "est limitée par une cible proxy, un point ERA5 de démonstration et "
            "l'absence de validation sur des parcelles indépendantes."
        )


def _dataops_monitoring(data: DashboardData) -> None:
    st.header("DataOps Monitoring")
    _show_data_health(data)
    summary = quality_summary(data.observations)
    latest = _latest_observation(data.observations)
    columns = st.columns(4)
    columns[0].metric("Observations disponibles", summary["observations"])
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
    st.write("Dernier pipeline Airflow : **Non disponible**")
    st.caption(
        "Aucun DAG Airflow versionné ni rapport d'exécution configuré dans "
        "ce dépôt. Aucun statut de succès n'est supposé."
    )
    st.write("API FastAPI : **Non disponible**")
    st.caption(
        "Aucun service ou endpoint `/predict` FastAPI n'est présent dans "
        "le dépôt. Les prédictions utilisent le modèle local existant."
    )


def _model_monitoring() -> None:
    st.header("Model Monitoring")
    info = load_model_info(Path(os.getenv("MODEL_METADATA_PATH", DEFAULT_METRICS_PATH)))
    if info.metadata is None:
        st.info(f"Métadonnées modèle : Non disponible ({info.error})")
    else:
        metadata = info.metadata
        model_name = metadata.get("selected_model")
        validation = metadata.get("validation_metrics", {}).get(model_name, {})
        training_data = metadata.get("input", {})
        mlflow = metadata.get("mlflow", {})
        st.write(f"Nom du modèle : **{model_name or 'Non disponible'}**")
        st.write("Version : **Non disponible** (pas de version Registry locale)")
        st.write("Date d'entraînement : **Non disponible**")
        st.write(
            "Expérience MLflow : "
            f"**{mlflow.get('experiment_name', 'Non disponible')}**"
        )
        cols = st.columns(2)
        cols[0].metric(
            "MAE validation (mm/jour)",
            (
                f"{validation['mae_mm_day']:.4f}"
                if "mae_mm_day" in validation
                else "Non disponible"
            ),
        )
        cols[1].metric(
            "RMSE validation (mm/jour)",
            (
                f"{validation['rmse_mm_day']:.4f}"
                if "rmse_mm_day" in validation
                else "Non disponible"
            ),
        )
        st.write(
            "Données d'entraînement : "
            f"{training_data.get('rows', 'Non disponible')} lignes, "
            f"{training_data.get('date_start', 'Non disponible')} → "
            f"{training_data.get('date_end', 'Non disponible')}"
        )
        st.write(f"Statut de tracking enregistré : {mlflow.get('status', 'Non disponible')}")
        st.caption(
            "MAE/RMSE sont des métriques de validation 2024 calculées contre "
            "le proxy agronomique uniquement, pas contre une irrigation mesurée."
        )

    tracking_uri = os.getenv("MLFLOW_TRACKING_URI")
    available, message = mlflow_health(tracking_uri)
    st.write(f"Serveur MLflow : **{'Disponible' if available else 'Non disponible'}**")
    if not available:
        st.caption(message)
    st.write("Suivi de dérive : **Non disponible**")
    st.caption(
        "Aucune distribution de référence exploitable n'est enregistrée. "
        "Aucun seuil ou score de dérive n'est inventé."
    )
    st.write(
        "Limites : cible proxy non mesurée, point météo unique et absence "
        "d'évaluation sur des parcelles terrain indépendantes."
    )


def _quality(data: DashboardData, selected_parcel: str) -> None:
    st.header("Qualité des données et capteurs")
    selected = data.observations.loc[
        data.observations["parcel"] == selected_parcel
    ]
    summary = quality_summary(selected)
    columns = st.columns(4)
    columns[0].metric("Observations", summary["observations"])
    columns[1].metric("Observations valides", summary["valid_observations"])
    columns[2].metric("Valeurs manquantes", summary["missing_values"])
    columns[3].metric("Observations anormales", summary["anomalous_observations"])

    if selected.empty:
        st.info("Dernière observation : Non disponible")
        return
    latest = _latest_observation(selected)
    st.write(
        "Dernière observation reçue : "
        f"{latest['date'].strftime('%Y-%m-%d %H:%M UTC')}"
    )
    if selected["simulated"].notna().any():
        simulated_count = int(selected["simulated"].fillna(False).sum())
        non_simulated_count = int(
            (selected["simulated"].notna() & ~selected["simulated"].fillna(True)).sum()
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
    else:
        st.write("Capteurs : Non disponibles · aucune mesure capteur dans cette source")
    st.caption(
        "Contrôles de plausibilité : température moyenne [-80, 60] °C, "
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
    data = get_dashboard_data(dataset_path)
    observations = data.observations
    if observations.empty:
        st.error(
            "Aucune observation disponible. Vérifiez le CSV configuré ou la "
            "connexion PostgreSQL."
        )
        if data.postgres_error:
            st.caption(data.postgres_error)
        return

    parcels = sorted(observations["parcel"].dropna().unique().tolist())
    selected_parcel = st.sidebar.selectbox("Parcelle / point météo", parcels)
    if page == "Vue générale":
        _overview(data, selected_parcel)
    elif page == "Visualisation des données":
        _data_visualization(observations, selected_parcel)
    elif page == "Prédiction IA":
        _prediction(data, selected_parcel)
    elif page == "DataOps Monitoring":
        _dataops_monitoring(data)
    elif page == "Model Monitoring":
        _model_monitoring()
    else:
        _quality(data, selected_parcel)


if __name__ == "__main__":
    main()

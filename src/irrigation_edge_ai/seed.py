
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from irrigation_edge_ai.config import get_database_url
from irrigation_edge_ai.models import Parcel, Sensor


def main():
    engine = create_engine(get_database_url())

    try:
        with Session(engine) as session:
            parcel = session.scalar(
                select(Parcel).where(Parcel.name == "parcel-demo")
            )

            if parcel is None:
                parcel = Parcel(
                    name="parcel-demo",
                    region="Morocco",
                    crop="Tomato",
                    area_ha=1.0,
                )
                session.add(parcel)
                session.flush()

            sensor = session.scalar(
                select(Sensor).where(Sensor.device_id == "edge-sim-01")
            )

            if sensor is None:
                sensor = Sensor(
                    device_id="edge-sim-01",
                    parcel_id=parcel.id,
                )
                session.add(sensor)

            session.commit()
            print("Parcelle et capteur prêts !")
            print(f"Parcel ID: {parcel.id}")
            print(f"Sensor ID: {sensor.id}")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()

# TMGROUP-49 — NDVI de la zone pilote d’Aït Melloul

Le NDVI est calculé par pixel avec (B08 − B04) / (B08 + B04), puis
moyenné sur les pixels valides. La zone de démonstration est le rectangle
WGS84 [-9.4982, 30.3332, -9.4962, 30.3352], autour du point météo
d’Aït Melloul. Cette emprise indicative ne représente pas une limite
cadastrale. Le raster est lu sur la fenêtre englobante de cette emprise
dans la projection de la tuile Sentinel-2.

Le catalogue public Copernicus Data Space a renvoyé dix produits
Sentinel-2 L2A dans la première page pour cette emprise du 1er au 20
novembre 2025. Le manifeste du pilote retient quatre scènes de la
tuile 29RMP, datées des 1, 4, 6 et 8 novembre 2025, et utilise les 
GeoTIFF publics du catalogue Earth Search pour lire les pixels.
Le manifeste allégé conserve les identifiants, horodatages, URL et
coefficients radiométriques. La requête catalogue a été vérifiée sans
authentification.La lecture des pixels réels a réussi sous Windows. Le fichier ndvi-ait-melloul.csv contient 20 lignes d’émission du 1er au 20 novembre 2025. Pour les émissions du 2 au 4 novembre, le NDVI moyen est de 0,15018, calculé sur 458 pixels valides, avec un âge de 1 à 3 jours.

- Catalogue officiel : https://stac.dataspace.copernicus.eu/v1/
- Bandes et classification : https://documentation.dataspace.copernicus.eu/APIs/SentinelHub/Data/S2L2A.html
- Catalogue des GeoTIFF : https://earth-search.aws.element84.com/v1/

B04 et B08 ont une résolution native de 10 m. Le masque SCL à 20 m
est rééchantillonné au plus proche sur la grille à 10 m. La règle du
pilote retient les classes 4 (végétation) et 5 (sol nu), élimine les
nuages et les ombres et applique l’échelle et le décalage STAC avant
de calculer le NDVI. Les pixels masqués, les réflectances négatives
et les dénominateurs nuls sont exclus. Le seuil de 20 % de pixels
valides et la durée de conservation de sept jours sont des choix
de démonstration.

Pour une émission à 06 h à Casablanca, seule une scène déjà disponible
à cette heure est admissible. La preuve de disponibilité est le maximum
des horodatages connus de création, publication et mise à jour de la
copie du catalogue, avec la date d’acquisition comme borne minimale.
Un jour sans observation admissible produit une ligne avec NDVI vide.
Le CSV indique l’âge de la scène, le nombre et la fraction de pixels
valides et la provenance. Cette série courte ne permet pas une
comparaison météo seule contre météo et NDVI. Le NDVI reste une
caractéristique facultative de végétation.

## Reproduire sur Windows sans Docker

Depuis la racine du projet, avec le Python de l’environnement virtuel :

```powershell
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install rasterio tzdata
& $python -m unittest discover -s tests -p test_parcel_ndvi.py -v
$env:GDAL_DISABLE_READDIR_ON_OPEN = "EMPTY_DIR"
& $python scripts/parcel_ndvi.py docs/ndvi/ait-melloul-stac.json ndvi-ait-melloul.csv --bbox -9.4982 30.3332 -9.4962 30.3352 --parcel ait-melloul-demo --start 2025-11-01 --end 2025-11-20
```

Le script lit uniquement les fenêtres utiles, limite leur taille à
10 000 pixels et refuse d’écraser une sortie existante. Les tests
utilisent des rasters synthétiques pour vérifier les coefficients
radiométriques, l’exclusion des nuages et ombres, l’expiration de la
dernière observation et l’absence d’utilisation de données futures.

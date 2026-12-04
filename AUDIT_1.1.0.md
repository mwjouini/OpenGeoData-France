# Audit et corrections d'OpenGeoData France (1.0.2 vers 1.1.0)

Date : 4 décembre 2026. Périmètre : les 6 855 lignes Python du dossier `OpenGeoDataFR/`, les endpoints distants et les noms de couches.

## Méthode

1. Analyse statique avec ruff, bandit et vulture.
2. Trois revues de code en parallèle : clients réseau, service d'import, interface et moteur NLP.
3. Vérification en direct des URL et des GetCapabilities (data.geopf.fr WMS-R, WMS-V et WFS, Géorisques, BRGM, CRIGE, data.gouv.fr, geo.api.gouv.fr, GPU).
4. Corrections, puis test de bout en bout dans QGIS 3.40.5 (Qt5) et QGIS 4.2.0 (Qt6) : recherche, tri, imports cadastre, GPU, ZNIEFF, Admin Express découpé, et quatre flux WMS.

Résultat final : 15 tests sur 15 réussis sur les deux versions de QGIS. Ruff (E9, F, B) et bandit (niveaux moyen et haut) ne signalent plus rien.

## Anomalies corrigées

### Bloquantes

| Zone | Anomalie | Correction |
|---|---|---|
| `metadata.txt` | Pas de `supportsQt6=True` : QGIS 4 n'affiche pas le plugin | Drapeau ajouté, version 1.1.0 |
| Dock, recherche | Une nouvelle recherche écrasait un QThread encore actif (plantage « QThread destroyed ») et les anciens résultats arrivaient après les nouveaux | Identifiant de requête, worker détaché et conservé jusqu'à sa fin |
| Dock, import | Deux imports simultanés partageaient le même `ImportManager` | Un seul import à la fois, message à l'utilisateur |
| Dock, déchargement | Recharger le plugin pendant un traitement détruisait un thread actif | `cleanup()` déconnecte les signaux et garde les workers en vie |
| Dock, table | Après un tri, la ligne cliquée importait une autre couche | L'index de l'élément est stocké dans la cellule (`UserRole`) |
| Dock, zoom | Un tuple de 2 éléments était déballé en 5, donc le zoom sur le territoire ne marchait jamais | Déballage corrigé |
| Import, GPU | `created_layers` était remis à zéro à chaque sous-couche : un PLUi ne renvoyait que la dernière | Point d'entrée public et implémentation interne séparés |
| Import, Qt6 | Types de géométrie comparés à des entiers : symbologie et découpage inopérants sous QGIS 4 | Module `services/qgis_compat.py` |
| Import, WMS | URI encodée intégralement : aucune couche WMS ne se chargeait (vérifié dans QGIS) | URI construite par `QgsDataSourceUri.encodedUri()` |
| Import, territoire | Contours de département et de région demandés à geo.api, qui ne les fournit pas : découpage ignoré, France entière importée | Contours lus dans le WFS Admin Express de l'IGN |

### Données et services distants

Toutes les valeurs ci-dessous ont été vérifiées en direct.

- Cadastre : `subdfisc.json.gz` renvoyait 404. Le nom correct est `subdivisions_fiscales.json.gz`.
- BAN par commune : l'ancienne URL renvoyait 404. Le plugin utilise désormais `plateforme.adresse.data.gouv.fr/ban/communes/{insee}/download/csv-legacy/adresses`, qui contient les colonnes lon et lat.
- API Adresse : passage à `data.geopf.fr/geocodage/search` et suppression d'un appel réseau dont la réponse était ignorée.
- GPU : le paramètre `municipality=` n'existe pas et `code_insee` n'est pas un champ de `zone_urba`. La partition réelle (par exemple `DU_200040715` pour le PLUi de Grenoble) est maintenant lue dans `wfs_du:doc_urba_com`, en une seule requête pour toutes les communes.
- Presets corrigés : ZNIEFF 1 et 2, Natura 2000 (`patrinat_sic:sic`), PPRN (`PPRN_COMMUNE_RISQINOND_APPROUV`), bâtiments (`BUILDINGS.BUILDINGS`), PIGMA, GéoBretagne, Geo2France, IRVE, BNLC, covoiturage, registre ENR, SIRENE, satellite (EUMETSAT).
- Presets retirés : le radar RainViewer (son URL exige désormais un horodatage) et le CRAIG (son service renvoie 404).
- Les noms WMS GPU `document`, `zone_secteur` et `prescription` sont valides. Un des audits les mettait en doute à tort.

### Réseau et robustesse

- `fetch_url_bytes` appliquait le délai QGIS par défaut (60 s) au lieu de 3 à 5 s. Le délai demandé est maintenant passé avec `setTransferTimeout`, et l'énumération `NoError` est compatible de 3.22 à 4.x.
- Les fausses communes créées en cas d'erreur réseau (code INSEE égal au texte saisi) sont supprimées. La résolution des communes est regroupée dans `clients/geo_resolver.py` : Corse (2A/2B), repli sur le code postal, une nouvelle tentative en cas d'erreur transitoire.
- Le cache de recherche ne garde que les recherches réussies, pendant 15 minutes, avec 100 entrées au plus. Les sources en échec s'affichent dans la barre de messages.
- La détection de format data.gouv.fr ne repose plus sur des sous-chaînes : `tab` dans « tableau » ne marque plus un fichier comme vecteur.
- Les identifiants stables utilisent sha1 au lieu de `hash()`, qui change à chaque session.

### Service d'import (`import_manager.py`)

- Téléchargements en flux avec un plafond de 2 Go, un dossier temporaire par téléchargement (plus d'erreur WinError 32) et une purge du cache au-delà de 7 jours.
- ZIP : l'erreur de « zip slip » n'est plus ignorée, l'extraction des archives imbriquées est limitée à deux niveaux, et la taille totale est plafonnée contre les bombes de décompression.
- Un `.dbf` accompagnant un `.shp` n'est plus chargé en double. Les `.txt` d'un GTFS ne deviennent plus des tables parasites.
- NeTEx : les coordonnées sont lues dans le même élément, alors qu'une expression régulière associait la latitude d'un arrêt à la longitude du suivant. Les fichiers contenant DOCTYPE ou ENTITY sont refusés.
- Les GeoPackage, KML et GML à plusieurs couches chargent toutes leurs couches.
- WFS direct paginé (COUNT/STARTINDEX, plafond de 50 000 entités journalisé). Un découpage vide produit une couche « 0 entité » au lieu d'importer silencieusement toute la France.
- Plus d'accès à `QgsProject.instance()` depuis le thread de travail. Les couches sont rattachées au thread principal avant d'être ajoutées au projet.

### Recherche en langage naturel

- « loire atlantique » renvoyait la Loire (42), et « pays de la loire » aussi. Les noms sont désormais testés du plus long au plus court, et une région est renvoyée sous la forme `reg:52`.
- « cadastre » ou « inondation » en fin de phrase pouvaient être pris pour des communes. Un nom de commune doit maintenant correspondre exactement.
- Le découpage des clauses sur les virgules ne fonctionnait pas. « du 38 » est maintenant reconnu.
- Un thème générique (« eau », « zones ») ne passe plus devant un résultat précis.
- L'analyse NLP, qui faisait jusqu'à 6 appels réseau, tourne hors du thread de l'interface. Un territoire détecté automatiquement est effacé à la recherche suivante.

### Interface

- Le dialogue de territoire chargeait EPCI et communes en bloquant l'interface. Il passe par `QgsNetworkAccessManager` en asynchrone, ignore les réponses périmées et pré-sélectionne le territoire courant.
- Les métadonnées distantes sont échappées (pas d'interprétation HTML).
- Texte lisible en thème sombre.
- CSV : URL de fichier portable (`QUrl.fromLocalFile`) et codec `UTF-8`.
- Les `print()` sont remplacés par `QgsMessageLog`, sous l'onglet « OpenGeoData France ».

## Points restants

1. L'import tourne toujours dans un QThread qui crée lui-même les couches QGIS. Le rattachement au thread principal (`moveToThread`) suit la règle QGIS, mais l'architecture cible sépare téléchargement (worker) et création des couches (thread principal), de préférence avec `QgsTask`.
2. Le dialogue d'import CSV ne s'affiche pas depuis le worker. Les CSV utilisent la détection automatique.
3. La ressource « aménagements cyclables » (BNLC) change d'identifiant chaque mois et finira par expirer. Il faudrait la résoudre via l'API du jeu de données.
4. Il n'y a ni traduction (`tr()`, fichiers `.ts`) ni tests automatisés dans le dépôt. Les scripts de test utilisés pour cet audit pourraient servir de base à un dossier `tests/` exécuté en CI.
5. Ruff signale encore 45 `except Exception` larges, désormais journalisés. Ce n'est plus bloquant, mais il faudrait les resserrer progressivement.

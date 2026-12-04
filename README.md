# OpenGeoData France - Extension QGIS

[![CI](https://github.com/mwjouini/OpenGeoData-France/actions/workflows/ci.yml/badge.svg)](https://github.com/mwjouini/OpenGeoData-France/actions/workflows/ci.yml)
[![CodeQL](https://github.com/mwjouini/OpenGeoData-France/actions/workflows/codeql.yml/badge.svg)](https://github.com/mwjouini/OpenGeoData-France/actions/workflows/codeql.yml)
[![Services distants](https://github.com/mwjouini/OpenGeoData-France/actions/workflows/endpoints.yml/badge.svg)](https://github.com/mwjouini/OpenGeoData-France/actions/workflows/endpoints.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/mwjouini/OpenGeoData-France/badge)](https://scorecard.dev/viewer/?uri=github.com/mwjouini/OpenGeoData-France)
[![QGIS](https://img.shields.io/badge/QGIS-3.22%20à%204.x-589632.svg?logo=qgis&logoColor=white)](https://qgis.org/)
[![Python](https://img.shields.io/badge/Python-3.9+-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/badge/Licence-GPL--2.0%2B-blue.svg)](LICENSE)
[![GitHub release](https://img.shields.io/github/v/release/mwjouini/OpenGeoData-France?label=Version&color=orange)](https://github.com/mwjouini/OpenGeoData-France/releases)

**OpenGeoData France** est une extension QGIS conçue pour rechercher, explorer, découper et importer facilement toutes les données géographiques ouvertes françaises directement dans votre projet SIG.

---

## Fonctionnalités principales (v1.1.0)

### 1. Moteur de recherche unifié & filtres territoriaux multi-échelles
- **Recherche par mots-clés et référentiels** : Accès direct et instantané à plus de 1 200 API et services ouverts nationaux et régionaux.
- **Sélecteur territorial intelligent en cascade** :
  - Sélection par **Région**, **Département**, **EPCI (Intercommunalité)** ou **liste de communes multiples**.
  - Cache disque local persistant des contours (`<0.001s`) et téléchargement parallèle multithreadé.
  - Découpage vectoriel et masquage d'emprise adaptatifs (points, lignes, polygones et flux WMS raster).

### 2. Catalogue enrichi de 45 préréglages officiels prêts à l'emploi
- **Foncier & Cadastre** : Parcelles cadastrales (PCI Etalab / DGFiP), bâti, sections, lieux-dits, plan cadastral WMS Parcellaire Express.
- **Urbanisme réglementaire (GPU)** : Documents d'urbanisme (PLU/PLUi/POS), zonages (Zones U, AU, A, N), prescriptions et Servitudes d'Utilité Publique (SUP).
- **Adresses & Référentiels** : Base Adresse Nationale (BAN) et géocodage haute performance.
- **Météorologie & Climat en direct** :
  - **Imagerie satellite infrarouge** en continu (EUMETSAT, Meteosat Third Generation).
  - **Réseau des stations météo SYNOP** et climatologiques (Météo-France / Infoclimat).
- **Imagerie spatiale, aérienne & historique** *(Suivi de l'évolution du territoire)* :
  - **Photographies aériennes haute résolution Ortho HR® 20 cm** (IGN).
  - **Photos aériennes historiques 1950-1965** (*IGN Remonter le Temps*).
  - **Imagerie satellite très haute résolution Pléiades 50 cm** et **SPOT 6-7** (CNES / IGN).
  - **Orthophotos Infrarouge Couleur (IRC)** pour l'analyse de la vigueur végétale et des forêts.
  - **Cartes historiques d'État-Major (1820-1866)** et **SCAN 50 (1950)**.
- **Environnement & Risques** : Natura 2000, ZNIEFF 1 & 2, Réserves naturelles, PPRN Inondations (EAIP), Aléa retrait-gonflement des argiles (RGA), Géologie 1/50 000 (BRGM).
- **Transports & Mobilités** : Voies BD TOPO®, aménagements cyclables (BNLC), réseau ferré et gares (SNCF), aires de covoiturage et bornes de recharge IRVE.
- **Logement & Données tabulaires** : Logements sociaux (RPLS), tables INSEE et conversion de données tabulaires (XLSX, XLS, ODS, CSV, Parquet).

### 3. Découpage territorial intelligent & masques cartographiques
- **Découpage vectoriel exact** : Intersection géométrique selon les limites officielles des communes (contours geo.api.gouv.fr pour les communes, Admin Express IGN pour les départements et régions).
- **Masquage dynamique des fonds WMS/Raster** : Génération d'un masque inversé pour isoler proprement votre zone d'étude sur vos cartes et orthophotos.
- **Import à la carte** : Choix lors de l'import entre l'emprise communale découpée ou le jeu de données complet.

### 4. Gestion des systèmes de coordonnées (CRS)
- Reprojection automatique vers **Lambert-93 (EPSG:2154)**, **WGS 84 (EPSG:4326)**, **Web Mercator (EPSG:3857)** ou les projections officielles d'Outre-Mer (**RGAF09, RGM04, UTM**).

### 5. Performance & traitement asynchrone
- Téléchargements et traitements exécutés en arrière-plan pour conserver une interface fluide dans QGIS.
- Intégration sécurisée des couches sur le thread principal pour éviter tout blocage.
- Panneau d'information avec métadonnées, liens vers les fiches sources et copie rapide des URLs.

---

## Installation

### Méthode 1 : depuis le fichier ZIP (recommandé)
1. Téléchargez `OpenGeoDataFR-<version>.zip` depuis la page des [**releases**](https://github.com/mwjouini/OpenGeoData-France/releases/latest).
2. Dans QGIS, ouvrez le menu **Extensions** > **Installer/Gérer les extensions**.
3. Allez dans l'onglet **Installer depuis un ZIP**.
4. Sélectionnez le fichier téléchargé, puis cliquez sur **Installer l'extension**.

### Méthode 2 : depuis les sources (Git)

Le plugin se trouve dans le sous-dossier `OpenGeoDataFR/` du dépôt. Copiez ce sous-dossier dans le répertoire des extensions de votre profil QGIS.

**Sous Windows (PowerShell) :**
```powershell
git clone https://github.com/mwjouini/OpenGeoData-France.git
Copy-Item -Recurse OpenGeoData-France\OpenGeoDataFR "$env:APPDATA\QGIS\QGIS3\profiles\default\python\plugins\"
```

**Sous Linux :**
```bash
git clone https://github.com/mwjouini/OpenGeoData-France.git
cp -r OpenGeoData-France/OpenGeoDataFR ~/.local/share/QGIS/QGIS3/profiles/default/python/plugins/
```

**Sous macOS :**
```bash
git clone https://github.com/mwjouini/OpenGeoData-France.git
cp -r OpenGeoData-France/OpenGeoDataFR ~/Library/Application\ Support/QGIS/QGIS3/profiles/default/python/plugins/
```

Pour QGIS 4, remplacez `QGIS3` par `QGIS4` dans ces chemins.

---

## Utilisation rapide

1. Activez l'extension depuis la barre d'outils ou via le menu **Extensions > OpenGeoData France**.
2. Dans le panneau latéral :
   - Saisissez votre recherche (mots-clés ou langage naturel).
   - Indiquez si besoin un filtre territorial (commune ou code INSEE).
   - Choisissez le système de projection souhaité (ex: `EPSG:2154 - Lambert-93`).
3. Double-cliquez sur un résultat ou cliquez sur **Ajouter au projet** pour charger la donnée.

---

## Services et données connectés

- [**GéoPlateforme IGN**](https://geoservices.ign.fr/) : Flux WMS-R, WMS-V, WFS et WMTS.
- [**data.gouv.fr**](https://www.data.gouv.fr/) : Plateforme nationale des données ouvertes.
- [**Cadastre PCI Etalab / DGFiP**](https://cadastre.data.gouv.fr/) : Plan cadastral informatisé.
- [**Géoportail de l'Urbanisme (GPU)**](https://www.geoportail-urbanisme.gouv.fr/) : Document d'urbanisme (PLU, PLUi, POS) et SUP.
- [**Base Adresse Nationale (BAN)**](https://adresse.data.gouv.fr/) : Référentiel des adresses.
- [**INPN / PatriNat / OFB**](https://inpn.mnhn.fr/) : Données de biodiversité et espaces protégés.
- [**BRGM / Géorisques**](https://www.georisques.gouv.fr/) : Risques naturels, PPRN et données géologiques.
- [**SNCF Réseau Open Data**](https://data.sncf.com/) : Réseau ferroviaire et gares.
- [**geo.api.gouv.fr**](https://geo.api.gouv.fr/) : Découpage administratif.

---

## Développement et qualité

Chaque push et chaque pull request passent par la CI GitHub Actions :

| Contrôle | Outil |
|---|---|
| Lint | `ruff` (erreurs de syntaxe, pyflakes, bugbear) |
| Sécurité du code | `bandit` (sévérité moyenne et haute), CodeQL `security-extended` |
| Tests | `pytest` dans les images Docker officielles QGIS 3.44 LTR (Qt5) et QGIS 4.4 (Qt6) |
| Services distants | `scripts/check_endpoints.py`, chaque lundi : chaque préréglage doit répondre et exposer sa couche |
| Chaîne d'approvisionnement | actions épinglées par SHA, Dependabot, OpenSSF Scorecard |

Lancer les tests en local, avec le Python de QGIS :

```bash
python -m pytest tests
```

Construire l'archive installable dans `dist/` :

```bash
python scripts/build_plugin_zip.py
```

Publier une version : mettre à jour `version` et `changelog` dans `metadata.txt`, puis pousser un tag `vX.Y.Z`. Le workflow `release.yml` construit l'archive et crée la release GitHub.

Pour signaler une faille de sécurité, suivez [SECURITY.md](SECURITY.md).

---

## Auteur & Contact

- **Auteur** : Mohamed Wael JOUINI
- **Contact** : [mohamed.wael.jouini@gmail.com](mailto:mohamed.wael.jouini@gmail.com)
- **Dépôt GitHub** : [https://github.com/mwjouini/OpenGeoData-France](https://github.com/mwjouini/OpenGeoData-France)
- **Signalement d'anomalies (Issues)** : [https://github.com/mwjouini/OpenGeoData-France/issues](https://github.com/mwjouini/OpenGeoData-France/issues)

---

## Licence

Ce projet est sous licence libre **GNU General Public License v2.0 or later (GPL-2.0+)**.


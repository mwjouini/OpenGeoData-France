# Politique de sécurité

## Versions suivies

Seule la dernière version publiée d'OpenGeoData France reçoit des correctifs de sécurité.

| Version | Suivie |
|---|---|
| 1.1.x | Oui |
| < 1.1 | Non |

## Signaler une vulnérabilité

N'ouvrez pas de ticket public pour une faille de sécurité.

Utilisez le signalement privé de GitHub : onglet **Security**, puis **Report a vulnerability**
([lien direct](https://github.com/mwjouini/OpenGeoData-France/security/advisories/new)).
Le rapport n'est visible que par le mainteneur.

Indiquez si possible :

- la version du plugin et de QGIS ;
- les étapes pour reproduire le problème (requête, préréglage ou fichier utilisé) ;
- l'impact constaté ou supposé.

Vous recevrez une première réponse sous 7 jours. Une fois le correctif publié, l'avis de sécurité
est rendu public et vous y êtes crédité, sauf si vous préférez rester anonyme.

## Périmètre

Le plugin télécharge et ouvre des fichiers venant de services publics (ZIP, GeoJSON, CSV, XML NeTEx…).
Les points suivants nous intéressent en priorité :

- extraction d'archives hors du dossier prévu (zip slip) ou bombes de décompression ;
- injection dans les filtres CQL, les expressions QGIS ou les URI de fournisseur ;
- exécution de code ou de HTML venant de métadonnées distantes ;
- téléchargement sans limite de taille ou vers un emplacement inattendu.

Les pannes ou changements d'URL des services publics eux-mêmes ne sont pas des failles :
signalez-les dans un ticket ordinaire.

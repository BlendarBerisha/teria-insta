# teria-insta

File d'attente et visuels des publications Instagram de Teria. Dépôt public : Instagram va chercher chaque image par son adresse web. **Aucun secret ici** : le jeton est dans les secrets GitHub (`IG_ACCESS_TOKEN`, `IG_USER_ID`).

## Comment ça marche

1. Un post validé par Blendaros est déposé dans `media/AAAA-MM-JJ-sujet/` (images en **JPEG**, vidéos en MP4) avec une entrée `queue/AAAA-MM-JJ-sujet.json` : type, heure (`publish_at`), médias, légende, `"status": "pending"`.
2. Le workflow `publier.yml` passe à 18 h 30 (semaine) et 19 h (week-end), heure de Zurich. `scripts/publish.py` publie ce qui est dû et écrit le résultat dans l'entrée (`published` avec le lien, ou `error` avec la raison).
3. Annuler un post : mettre `"status": "cancelled"` avant l'heure.

## Règles

- Aucune nouvelle tentative automatique après `publishing` ou `error` : on évite les doublons.
- Un post en retard de plus de 6 h n'est plus publié (`missed`).
- Essais sans rien publier : `python3 scripts/publish.py --check` ou `--dry-run`.
- Économie de CI : pas de déclencheur sur push ni pull request ; deux horaires par créneau, quelques secondes chacun.

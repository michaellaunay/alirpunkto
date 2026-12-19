# Interroger la ZODB et retirer une candidature

Les deux commandes s'exécutent depuis la racine du dépôt, dans un shell
**root sur l'hôte Linux**. Elles vérifient les UID réel et effectif, les
espaces de noms Linux et les marqueurs de conteneur avant tout accès à la
base. Un administrateur AlirPunkto ou un root dans un conteneur ne suffit
pas. Les outils restent hors de l'image Pyramid.

## Préparer l'intervention

Utiliser une copie de confiance du code déployé et son environnement
Python 3.12, tous deux protégés contre les modifications par des tiers.
La ZODB désérialise des objets Python. N'ouvrir que la base de l'installation
ou une sauvegarde de confiance. Les outils ouvrent le répertoire en tant
que root puis prennent les droits du propriétaire de `Data.fs` pour accéder
au stockage et à ses fichiers auxiliaires. Le code et les dépendances
doivent rester lisibles par ce compte.

Si l'environnement manque, le créer sur l'hôte.

```sh
python3 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements.lock
```

Sauvegarder avant toute suppression. Arrêter Pyramid et les autres
écrivains, laisser LDAP accessible et suspendre les modifications de
comptes pendant l'opération. Avec la pile Docker de production, utiliser
le volume local monté par Pyramid. Vérifier la réussite de la sauvegarde
avant de continuer.

```sh
umask 077
docker/backup.sh
docker compose --env-file docker/.env -f docker/docker-compose.yaml stop pyramid
volume=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/home/alirpunkto/app/var"}}{{.Source}}{{end}}{{end}}' alirpunkto-pyramid)
db="${volume:?Volume Pyramid introuvable}/filestorage/Data.fs"
```

Sur hôte nu, arrêter le service et utiliser le chemin de `zodbconn.uri`
dans `production.ini`, par défaut `db="$PWD/var/filestorage/Data.fs"`.
Pour une simple consultation, on peut aussi lire une copie cohérente.

## Rechercher un dossier

`tools/zodb_query.py` lit `root['members']` sans contacter LDAP. Les filtres
se cumulent. `--oid` désigne la clé exacte du dossier. `--email` et
`--pseudonym` recherchent une valeur entière sans tenir compte de la casse.
`--state` filtre l'état de la candidature et `--member-state` l'état du
membre. Le modèle écrit `REGISTRED` pour un membre inscrit.

```sh
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --count
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --member-state REGISTRED --count
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --kind candidature --state PENDING
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --type COOPERATOR --pseudonym exemple
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --email exemple@example.org
oid='0ea54a84-10ea-49f9-ae8a-7090164c490d'
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --oid "$oid" --show-contact
```

Remplacer l'OID d'exemple par celui du dossier visé. Chaque ligne JSON
indique la classe stockée (`--kind member` ou `--kind candidature`), le type,
les deux états, la dernière modification en UTC et le suivi des relances.
La classe `Candidature` peut subsister **après** l'inscription. Le type
`COOPERATOR` peut déjà être demandé **avant** le vote. Pour vérifier aussi
l'annuaire, lancer la simulation ci-dessous. `--count` donne le nombre de résultats.
`--show-contact` ajoute uniquement le pseudonyme et le courriel. Protéger
les sorties et l'historique du shell qui peuvent contenir ces données.

## Simuler puis supprimer un seul dossier

Utiliser le fichier de configuration de **la même installation**. Pour
Docker, joindre LDAP par le port publié sur la boucle locale de l'hôte.
Sur hôte nu, remplacer `--env-file docker/.env` par `--env-file .env` et
omettre `--ldap-host` et `--ldap-port` pour garder les paramètres du fichier.
Le fichier doit contenir `LDAP_SERVER`, `LDAP_BASE_DN`, `LDAP_LOGIN` et
`LDAP_PASSWORD`. Le compte LDAP doit pouvoir rechercher tous les UID sous
`LDAP_BASE_DN`. Des droits insuffisants peuvent masquer des comptes.

```sh
.venv/bin/python -I tools/zodb_delete_candidature.py --data-fs "$db" --oid "$oid" \
  --env-file docker/.env --ldap-host 127.0.0.1 --ldap-port 8389
```

La simulation (par défaut ou avec `--dry-run`) ouvre le fichier en lecture
seule. Vérifier l'OID et l'état annoncés. Pour exécuter la suppression,
répéter avec `--apply`.

```sh
.venv/bin/python -I tools/zodb_delete_candidature.py --data-fs "$db" --oid "$oid" \
  --env-file docker/.env --ldap-host 127.0.0.1 --ldap-port 8389 --apply
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --oid "$oid" --count
docker compose --env-file docker/.env -f docker/docker-compose.yaml start pyramid
```

Le décompte attendu est zéro. Sur hôte nu, redémarrer le service habituel.
En cas d'erreur, vérifier le chemin, le verrou et l'accès LDAP avant de
réessayer. Ne jamais effacer le verrou. Les commandes renvoient 0 en cas
de succès, 1 pour un refus ou une erreur et 2 pour des arguments invalides.

## Protections et portée

- Seule une `Candidature` dont l'état **membre** est `DRAFT` peut être
  retirée. Les états **candidature** admis sont `DRAFT`, `EMAIL_VALIDATION`,
  `CONFIRMED_HUMAN`, `UNIQUE_DATA`, `PENDING` et `REFUSED`. Retirer un
  dossier en cours interrompt la validation et les votes.
- Un `Member`, un dossier approuvé ou déjà inscrit, une promotion liée
  par `existing_member_oid`, un rôle ou des droits de membre, une référence
  de récupération de compte ou des index incohérents bloquent l'opération.
- LDAP fait autorité. Une entrée portant l'UID du dossier suffit à le
  protéger, même si la transaction ZODB d'approbation a échoué. Une
  recherche LDAP en erreur ou incomplète bloque aussi la suppression.
- Avec `--apply`, le script vérifie le dossier sous verrou exclusif et
  retire sa clé de `members` et de `monitored_members` en une transaction.
  Il ne modifie ni LDAP ni Keycloak et n'envoie aucun courriel. Les
  anciennes révisions ZODB et les sauvegardes peuvent conserver le dossier.
  Pour le récupérer, restaurer la sauvegarde hors ligne en tenant compte
  de toutes les autres modifications intervenues depuis.

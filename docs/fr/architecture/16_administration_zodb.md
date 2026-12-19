# Interroger la ZODB et retirer une candidature

Les deux commandes s'exécutent depuis la racine du dépôt, dans un shell
**root sur l'hôte Linux**. Elles vérifient les UID réel et effectif, les
espaces de noms Linux et les marqueurs de conteneur avant tout accès à la
base. Un administrateur AlirPunkto ou un root dans un conteneur ne suffit
pas. Les outils restent hors de l'image Pyramid. Sur un serveur physique
ou une VM Linux, tester le contexte avec `.venv/bin/python -I tools/zodb_query.py --help`.
Dans Docker, LXC ou OpenVZ, se placer sur l'hôte. En cas de doute sur les
espaces de noms, la commande refuse de démarrer.

## Préparer l'intervention

Utiliser une copie de confiance du code déployé et son environnement
Python 3.12, tous deux protégés contre les modifications par des tiers.
La ZODB désérialise des objets Python. N'ouvrir que la base de l'installation
ou une sauvegarde de confiance. Les outils chargent les modules et ouvrent
le répertoire de stockage en tant que root. Avant de lire la base, ils
abandonnent les groupes supplémentaires et prennent les GID et UID du
propriétaire de `Data.fs`. Cela permet de garder le dépôt dans un répertoire
privé tout en laissant les fichiers auxiliaires accessibles à Pyramid.
Restreindre les droits sur la base, son répertoire et ses copies. Quiconque
peut écrire dans ces fichiers peut modifier les données par ses propres
moyens, indépendamment des contrôles de ces commandes.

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
`--search` cherche un fragment dans le courriel ou le pseudonyme.
`--since` inclut la date de début et `--before` exclut la date de fin.
Ces bornes portent sur la dernière modification ZODB en UTC.
`--state` filtre l'état de la candidature et `--member-state` l'état du
membre. Le modèle écrit `REGISTRED` pour un membre inscrit.

```sh
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --count
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --member-state REGISTRED --count
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --kind candidature --state PENDING
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --type COOPERATOR --pseudonym exemple
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --email exemple@example.org
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --search exemple --since 2026-01-01 --before 2026-02-01
oid='0ea54a84-10ea-49f9-ae8a-7090164c490d'
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --oid "$oid" --show-contact
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --oid "$oid" --votes --history
```

Remplacer l'OID d'exemple par celui du dossier visé. Chaque ligne JSON
indique la classe stockée (`--kind member` ou `--kind candidature`), le type,
les deux états, la dernière modification en UTC et le suivi des relances.
La classe `Candidature` peut subsister **après** l'inscription. Le type
`COOPERATOR` peut déjà être demandé **avant** le vote. Pour vérifier aussi
l'annuaire, lancer la simulation ci-dessous. `--count` donne le nombre de résultats.
`--show-contact` ajoute le pseudonyme et le courriel. Pour un seul `--oid`,
`--votes` indique l'OID et le choix de chaque vérificateur (`null` si le vote
manque). `--history` donne les horodatages enregistrés et les actions. Seuls
les changements d'état et de type montrent les valeurs avant et après.
Protéger les sorties et l'historique du shell, qui peuvent contenir des
données personnelles et des votes.

## Simuler puis supprimer un seul dossier

Utiliser le fichier de configuration de **la même installation**. Pour
Docker, joindre LDAP par le port publié sur la boucle locale de l'hôte.
Sur hôte nu, remplacer `--env-file docker/.env` par `--env-file .env` et
omettre `--ldap-host` et `--ldap-port` pour garder les paramètres du fichier.
Le fichier doit contenir `LDAP_SERVER`, `LDAP_BASE_DN`, `LDAP_LOGIN` et
`LDAP_PASSWORD`. Le compte LDAP doit pouvoir rechercher tous les UID sous
`LDAP_BASE_DN` et lire `employeeType` pour les promotions. Des droits
insuffisants peuvent masquer des comptes.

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
```

Le décompte attendu est zéro. Pour une promotion, utiliser l'OID de la
candidature. Le membre ordinaire conserve son propre OID et peut déposer
une nouvelle demande.

## Traiter une liste vérifiée

Créer un fichier privé, contrôler chaque ligne, puis simuler. Ne poursuivre
que si la recherche et la simulation ont toutes deux réussi. Le fichier
UTF-8 doit contenir un OID distinct par ligne, sans ligne vide ni en-tête.

```sh
selection=$(mktemp)
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --state REFUSED --before 2026-01-01 --oid-only > "$selection"
cat "$selection"
.venv/bin/python -I tools/zodb_delete_candidature.py --data-fs "$db" --oid-file "$selection" \
  --env-file docker/.env --ldap-host 127.0.0.1 --ldap-port 8389 --dry-run
```

Après vérification, remplacer `--dry-run` par `--apply`. Un seul refus
annule tout le lot. Supprimer le fichier de sélection après usage.

## Terminer l'intervention

Redémarrer le service habituel ou, avec Docker, exécuter la commande suivante.

```sh
docker compose --env-file docker/.env -f docker/docker-compose.yaml start pyramid
```

En cas d'erreur, `--debug` indique les UID et GID, les classes d'exception
et les emplacements du code, sans afficher les variables ni les messages
bruts des exceptions. Vérifier le chemin, les droits, le verrou et l'accès
LDAP. Ne jamais effacer le verrou. Les commandes renvoient 0 en cas de
succès, 1 pour un refus ou une erreur et 2 pour des arguments invalides.

## Protections et portée

- Seule une `Candidature` dont l'état **membre** est `DRAFT` peut être
  retirée. Les états **candidature** admis sont `DRAFT`, `EMAIL_VALIDATION`,
  `CONFIRMED_HUMAN`, `UNIQUE_DATA`, `PENDING` et `REFUSED`. Retirer un
  dossier en cours interrompt la validation et les votes.
- Un `Member`, un dossier approuvé ou déjà inscrit, un rôle ou des droits
  de membre, une référence de récupération de compte ou des index
  incohérents bloquent l'opération.
- LDAP fait autorité. Une entrée portant l'UID du dossier suffit à le
  protéger, même si la transaction ZODB d'approbation a échoué. Une
  recherche LDAP en erreur ou incomplète bloque aussi la suppression.
- Une promotion non approuvée exige aussi un membre ordinaire distinct en
  ZODB et exactement une entrée LDAP sous `existing_member_oid` dont le type
  est `ORDINARY` ou `ORDINARY_MEMBER`. Une promotion déjà réalisée dans
  l'annuaire bloque le retrait même si la ZODB la croit en attente.
- Toutes les vérifications LDAP précèdent l'ouverture en écriture. Un refus
  à ce stade préserve aussi `.index`, `.tmp` et `.lock`. Avec `--apply`, le
  script revérifie les dossiers et leurs révisions sous verrou exclusif et
  retire leurs clés de `members` et de `monitored_members` en une transaction.
  Il ne modifie ni LDAP ni Keycloak et n'envoie aucun courriel. Les
  anciennes révisions ZODB et les sauvegardes peuvent conserver le dossier.
  Pour le récupérer, restaurer la sauvegarde hors ligne en tenant compte
  de toutes les autres modifications intervenues depuis.

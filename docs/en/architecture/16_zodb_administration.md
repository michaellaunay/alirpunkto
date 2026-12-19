# Query the ZODB and remove a candidature

Run both commands from the repository root in a **root shell on the Linux
host**. They check real and effective UIDs, Linux namespaces and container
markers before accessing the database. An AlirPunkto administrator or
root inside a container cannot run them. The tools stay outside the
Pyramid image.

## Prepare for maintenance

Use a trusted copy of the deployed code and its Python 3.12 environment.
Protect both against changes by other users. ZODB deserializes Python
objects. Only open this installation's database or a trusted backup. The
tools open the directory as root, then assume the identity of the owner
of `Data.fs` to access the storage and its auxiliary files. That account
must be able to read the code and dependencies.

If needed, create the environment on the host.

```sh
python3 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements.lock
```

Back up before deleting anything. Stop Pyramid and other writers, keep
LDAP available and pause account changes during maintenance. For the
production Docker stack, use the local volume mounted by Pyramid. Verify
that the backup succeeded before continuing.

```sh
umask 077
docker/backup.sh
docker compose --env-file docker/.env -f docker/docker-compose.yaml stop pyramid
volume=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/home/alirpunkto/app/var"}}{{.Source}}{{end}}{{end}}' alirpunkto-pyramid)
db="${volume:?Pyramid volume not found}/filestorage/Data.fs"
```

On bare metal, stop the service and use the path from `zodbconn.uri`
in `production.ini`, by default `db="$PWD/var/filestorage/Data.fs"`.
For queries alone, a consistent copy also works.

## Find a record

`tools/zodb_query.py` reads `root['members']` without contacting LDAP.
Filters combine. `--oid` selects the exact record key. `--email` and
`--pseudonym` perform case-insensitive whole-value searches.
`--state` filters the candidature state and `--member-state` the member
state. The model spells the registered member state `REGISTRED`.

```sh
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --count
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --member-state REGISTRED --count
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --kind candidature --state PENDING
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --type COOPERATOR --pseudonym exemple
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --email exemple@example.org
oid='0ea54a84-10ea-49f9-ae8a-7090164c490d'
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --oid "$oid" --show-contact
```

Replace the example OID with the intended record's OID. Each JSON line
includes the stored class (`--kind member` or `--kind candidature`), type, both states, last
modification in UTC and reminder tracking. A record can retain the
`Candidature` class **after** registration. Applicants can request the
`COOPERATOR` type **before** the vote. To check the directory too, run
the preview below. `--count` returns the number of matches. `--show-contact`
adds only the pseudonym and email. Protect output and shell history
that may contain these details.

## Preview and delete a single record

Use the configuration file for **the same installation**. For Docker,
reach LDAP through the published port on the host's loopback interface.
On bare metal, replace `--env-file docker/.env` with `--env-file .env`
and omit `--ldap-host` and `--ldap-port` to keep the file settings. The
file must contain `LDAP_SERVER`, `LDAP_BASE_DN`, `LDAP_LOGIN` and
`LDAP_PASSWORD`. The LDAP account must be able to search all UIDs under
`LDAP_BASE_DN`. Insufficient permissions can hide accounts.

```sh
.venv/bin/python -I tools/zodb_delete_candidature.py --data-fs "$db" --oid "$oid" \
  --env-file docker/.env --ldap-host 127.0.0.1 --ldap-port 8389
```

The preview (default or `--dry-run`) opens the file read-only. Check
the reported OID and state. To perform the deletion, repeat with `--apply`.

```sh
.venv/bin/python -I tools/zodb_delete_candidature.py --data-fs "$db" --oid "$oid" \
  --env-file docker/.env --ldap-host 127.0.0.1 --ldap-port 8389 --apply
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --oid "$oid" --count
docker compose --env-file docker/.env -f docker/docker-compose.yaml start pyramid
```

Expect a count of zero. On bare metal, restart your usual service. On
error, verify the path, lock and LDAP access before retrying. Never
delete the lock. Commands return 0 on success, 1 on refusal or error
and 2 for invalid arguments.

## Safeguards and scope

- Only a `Candidature` with **member** state `DRAFT` can be removed.
  Allowed **candidature** states are `DRAFT`, `EMAIL_VALIDATION`,
  `CONFIRMED_HUMAN`, `UNIQUE_DATA`, `PENDING` and `REFUSED`. Removing
  an ongoing application interrupts validation and voting.
- A `Member`, an approved or previously registered application, an
  upgrade linked by `existing_member_oid`, a member role or entitlement,
  an account recovery reference or inconsistent indexes block the operation.
- LDAP is authoritative. An entry with the application's UID protects
  it even if the ZODB approval transaction failed. Failed or incomplete
  LDAP searches also block deletion.
- With `--apply`, the script checks the record under the exclusive lock
  and removes its key from `members` and `monitored_members` in one
  transaction. It leaves LDAP and Keycloak unchanged and sends no email.
  Old ZODB revisions and backups may retain the record. To recover it,
  restore the backup offline, accounting for all other changes since
  that backup.

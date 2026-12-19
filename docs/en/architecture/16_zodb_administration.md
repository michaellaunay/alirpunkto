# Query the ZODB and remove a candidature

Run both commands from the repository root in a **root shell on the Linux
host**. They check real and effective UIDs, Linux namespaces and container
markers before accessing the database. An AlirPunkto administrator or
root inside a container cannot run them. The tools stay outside the
Pyramid image. On bare metal or a Linux VM, test the context with
`.venv/bin/python -I tools/zodb_query.py --help`. For Docker, LXC or OpenVZ,
run on the host. The command refuses to start if it cannot verify the
namespaces.

## Prepare for maintenance

Use a trusted copy of the deployed code and its Python 3.12 environment.
Protect both against changes by other users. ZODB deserializes Python
objects. Only open this installation's database or a trusted backup. The
tools load the modules and open the storage directory as root. Before
reading the database, they drop supplementary groups and assume the GID
and UID of the owner of `Data.fs`. This lets the checkout stay in a private
directory while auxiliary files remain accessible to Pyramid. Restrict
access to the database, its directory and its copies. Anyone with write
access to those files can independently modify the data outside these
commands.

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
`--search` matches a substring of the email or pseudonym. `--since` includes
the start date and `--before` excludes the end date. Both use the last
ZODB modification date in UTC.
`--state` filters the candidature state and `--member-state` the member
state. The model spells the registered member state `REGISTRED`.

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

Replace the example OID with the intended record's OID. Each JSON line
includes the stored class (`--kind member` or `--kind candidature`), type, both states, last
modification in UTC and reminder tracking. A record can retain the
`Candidature` class **after** registration. Applicants can request the
`COOPERATOR` type **before** the vote. To check the directory too, run
the preview below. `--count` returns the number of matches. `--show-contact`
adds the pseudonym and email. For a single `--oid`, `--votes` shows each
verifier's OID and choice (`null` for a missing vote). `--history` lists
recorded timestamps and actions. Only changes of state and type include
before and after values. Protect the output and shell history, which
can contain personal details and votes.

## Preview and delete a single record

Use the configuration file for **the same installation**. For Docker,
reach LDAP through the published port on the host's loopback interface.
On bare metal, replace `--env-file docker/.env` with `--env-file .env`
and omit `--ldap-host` and `--ldap-port` to keep the file settings. The
file must contain `LDAP_SERVER`, `LDAP_BASE_DN`, `LDAP_LOGIN` and
`LDAP_PASSWORD`. The LDAP account must be able to search all UIDs under
`LDAP_BASE_DN` and read `employeeType` for upgrades. Insufficient
permissions can hide accounts.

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
```

Expect a count of zero. For an upgrade, use the candidature's OID.
The ordinary member retains their own OID and can apply again.

## Process a reviewed list

Create a private file, review every line and preview the operation. Only
proceed if both the query and preview succeeded. The UTF-8 file must
contain one distinct OID per line, with no blank lines or header.

```sh
selection=$(mktemp)
.venv/bin/python -I tools/zodb_query.py --data-fs "$db" --state REFUSED --before 2026-01-01 --oid-only > "$selection"
cat "$selection"
.venv/bin/python -I tools/zodb_delete_candidature.py --data-fs "$db" --oid-file "$selection" \
  --env-file docker/.env --ldap-host 127.0.0.1 --ldap-port 8389 --dry-run
```

After review, replace `--dry-run` with `--apply`. A single refusal cancels
the entire batch. Delete the selection file after use.

## Finish maintenance

Restart your usual service or, with Docker, run the following command.

```sh
docker compose --env-file docker/.env -f docker/docker-compose.yaml start pyramid
```

On error, `--debug` shows the UID, GID, exception classes and code
locations. It omits local variables and raw exception messages. Verify
the path, permissions, lock and LDAP access. Never delete the lock.
Commands return 0 on success, 1 on refusal or error and 2 for invalid
arguments.

## Safeguards and scope

- Only a `Candidature` with **member** state `DRAFT` can be removed.
  Allowed **candidature** states are `DRAFT`, `EMAIL_VALIDATION`,
  `CONFIRMED_HUMAN`, `UNIQUE_DATA`, `PENDING` and `REFUSED`. Removing
  an ongoing application interrupts validation and voting.
- A `Member`, an approved or previously registered application, a member
  role or entitlement, an account recovery reference or inconsistent
  indexes block the operation.
- LDAP is authoritative. An entry with the application's UID protects
  it even if the ZODB approval transaction failed. Failed or incomplete
  LDAP searches also block deletion.
- An unapproved upgrade also requires a distinct ordinary member in ZODB
  and exactly one LDAP entry under `existing_member_oid` with type
  `ORDINARY` or `ORDINARY_MEMBER`. A completed LDAP upgrade blocks removal
  even if ZODB still shows the request as pending.
- All LDAP checks precede opening the storage for writing. A refusal at
  that stage also preserves `.index`, `.tmp` and `.lock`. With `--apply`,
  the script rechecks records and revisions under the exclusive lock
  and removes their keys from `members` and `monitored_members` in one
  transaction. It leaves LDAP and Keycloak unchanged and sends no email.
  Old ZODB revisions and backups may retain the record. To recover it,
  restore the backup offline, accounting for all other changes since
  that backup.

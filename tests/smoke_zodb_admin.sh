#!/usr/bin/env bash
# Run only in the throwaway smoke stack, after stopping Pyramid.
set -euo pipefail
umask 077
: "${SMOKE_COOPERATOR:?}" "${SMOKE_ORDINARY:?}" "${RUNNER_TEMP:?}"
work=$(mktemp -d "$RUNNER_TEMP/zodb.XXXXXXXX")
mkdir "$work/data"
db="$work/data/Data.fs"
cp "$RUNNER_TEMP/Data.fs" "$db"
cp -a alirpunkto tools .venv "$work/"
cp docker/.env "$work/settings"

# Prepare the disposable copy without privileges. The two UIDs come from
# the real LDAP seed. A stale pending record must not override LDAP.
upgrade=$(.venv/bin/python -I - "$db" <<'PY'
from contextlib import closing
import os
import sys
from cryptography.fernet import Fernet
from ZODB import DB
from ZODB.FileStorage import FileStorage

sys.path.insert(0, os.getcwd())
os.environ["SECRET_KEY"] = Fernet.generate_key().decode()
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
from alirpunkto.models.candidature import Candidature, CandidatureStates
from alirpunkto.models.member import Member, Members, MemberTypes

with closing(DB(FileStorage(sys.argv[1]))) as db, db.transaction() as conn:
    members = Members._instance = conn.root()["members"]
    ordinary = os.environ["SMOKE_ORDINARY"]
    members[ordinary] = Member(oid=ordinary, type=MemberTypes.ORDINARY)
    stale = Candidature()
    stale._oid = os.environ["SMOKE_COOPERATOR"]
    stale.candidature_state = CandidatureStates.PENDING
    members[stale.oid] = stale
    upgrade = Candidature()
    upgrade.existing_member_oid = ordinary
    upgrade.type = MemberTypes.COOPERATOR
    upgrade.candidature_state = CandidatureStates.PENDING
    members[upgrade.oid] = members.monitored_members[upgrade.oid] = upgrade
    print(upgrade.oid)
PY
)

# Even when the runner is UID 1001, neither the checkout nor the venv
# can be traversed by that UID after the command drops privileges.
sudo -n chown -R 1001:1001 "$work/data"
sudo -n chown root:root "$work"
sudo -n chmod 700 "$work"
trap 'sudo -n chown -R "$(id -u):$(id -g)" "$work"' EXIT
sudo -n setpriv --reuid=1001 --regid=1001 --clear-groups test ! -r "$work/tools/zodb_query.py"
python_host=(sudo -n env -i "$work/.venv/bin/python" -I)
query=("${python_host[@]}" "$work/tools/zodb_query.py" --data-fs "$db")
delete=("${python_host[@]}" "$work/tools/zodb_delete_candidature.py" --data-fs "$db"
        --env-file "$work/settings" --ldap-host 127.0.0.1 --ldap-port 8389)

storage_metadata() {
    sudo -n stat -c '%i %a %s %y' "$db" "$db.index" "$db.lock" "$db.tmp"
}
before=$(storage_metadata)
test "$("${query[@]}" --oid "$upgrade" --count --debug)" = 1
"${delete[@]}" --oid "$upgrade" --dry-run --debug
if "${delete[@]}" --oid "$SMOKE_COOPERATOR" --apply --debug 2>"$RUNNER_TEMP/refusal"; then
    echo "Deleted an existing LDAP account's record" >&2
    exit 1
fi
grep -q 'LDAP account found' "$RUNNER_TEMP/refusal"
grep -q 'debug: uid=1001 gid=1001' "$RUNNER_TEMP/refusal"
test "$(storage_metadata)" = "$before"
"${delete[@]}" --oid "$upgrade" --apply --debug
test "$(sudo -n stat -c '%u:%g' "$db.index")" = 1001:1001
test "$("${query[@]}" --oid "$upgrade" --count)" = 0
test "$("${query[@]}" --oid "$SMOKE_ORDINARY" --count)" = 1
test "$("${query[@]}" --oid "$SMOKE_COOPERATOR" --count)" = 1

"""Inspect AlirPunkto records on the host without exposing their full contents."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import _zodb_admin as admin


def _rows(members, args):
    from alirpunkto.models.candidature import Candidature
    from alirpunkto.models.member import Member

    if args.oid is None:
        entries = members.items()
    elif args.oid in members:
        entries = [(args.oid, members[args.oid])]
    else:
        return

    for oid, obj in entries:
        if not isinstance(obj, Member):
            raise admin.Refused("Unexpected object in members.")
        kind = "candidature" if isinstance(obj, Candidature) else "member"
        state = getattr(getattr(obj, "candidature_state", None), "name", None)
        member_state = getattr(obj.member_state, "name", None)
        requested_type = getattr(obj.type, "name", None)
        if ((args.kind and args.kind != kind)
                or (args.state and args.state != state)
                or (args.member_state and args.member_state != member_state)
                or (args.type and args.type != requested_type)
                or (args.email is not None
                    and args.email.casefold() != (obj.email or "").casefold())
                or (args.pseudonym is not None
                    and args.pseudonym.casefold() != (obj.pseudonym or "").casefold())):
            continue
        row = {
            "oid": oid,
            "kind": kind,
            "type": requested_type,
            "member_state": member_state,
            "candidature_state": state,
            "monitored": oid in members.monitored_members,
            "upgrade": bool(getattr(obj, "existing_member_oid", None)),
            "last_modified_utc": datetime.fromtimestamp(obj._p_mtime, timezone.utc).isoformat(),
        }
        if args.show_contact:
            row.update(pseudonym=obj.pseudonym, email=obj.email)
        yield row


def _query(argv):
    from alirpunkto.models.candidature import CandidatureStates
    from alirpunkto.models.member import MemberStates, MemberTypes

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--data-fs", required=True, type=Path, help="existing FileStorage")
    parser.add_argument("--oid", help="exact application OID")
    parser.add_argument("--kind", choices=("member", "candidature"), help="stored class")
    parser.add_argument("--state", choices=CandidatureStates.get_names(), help="candidature state")
    parser.add_argument("--member-state", choices=MemberStates.get_names())
    parser.add_argument("--type", choices=MemberTypes.get_names(), help="requested or current type")
    parser.add_argument("--email", help="exact email, ignoring case")
    parser.add_argument("--pseudonym", help="exact pseudonym, ignoring case")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--show-contact", action="store_true", help="include pseudonym and email")
    output.add_argument("--count", action="store_true", help="print only the number of matches")
    args = parser.parse_args(argv)
    with admin.storage_path(args.data_fs) as name, admin.database(name) as root:
        members = root["members"]
        rows = _rows(members, args)
        if args.count:
            filters = (args.kind, args.state, args.member_state, args.type,
                       args.oid, args.email, args.pseudonym)
            # A total count need not load every profile and its history.
            print(len(members) if all(f is None for f in filters) else sum(1 for _ in rows))
        else:
            for row in rows:
                print(json.dumps(row))


def main(argv=None):
    return admin.run(_query, argv)


if __name__ == "__main__":
    raise SystemExit(main())

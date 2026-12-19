"""Inspect AlirPunkto records on the host without exposing their full contents."""
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import _zodb_admin as admin


def _history(obj):
    """Keep event times and enum transitions. Other values can contain secrets."""
    from alirpunkto.models.candidature import CandidatureStates
    from alirpunkto.models.member import MemberStates, MemberTypes

    transitions = {"state": CandidatureStates, "member_state": MemberStates, "type": MemberTypes}
    for event in obj.modifications:
        action = event.function_name
        item = {"at": event.datetime.isoformat(), "action": action}
        if action in transitions:
            for key, value in (("before", event.value_before), ("after", event.value_after)):
                name = getattr(value, "name", value)
                if isinstance(name, str) and name in transitions[action].__members__:
                    item[key] = name
        yield item


def _votes(obj):
    from alirpunkto.models.candidature import VotingChoice

    # vote_view writes names on Voter. Older objects may hold the enum.
    for voter in getattr(obj, "voters", ()):
        choice = getattr(voter.vote, "name", voter.vote)
        if choice is not None and choice not in VotingChoice.__members__:
            choice = "UNKNOWN"
        yield {"voter_oid": voter.oid, "choice": choice}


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
        modified = datetime.fromtimestamp(obj._p_mtime, timezone.utc)
        if ((args.kind and args.kind != kind)
                or (args.state and args.state != state)
                or (args.member_state and args.member_state != member_state)
                or (args.type and args.type != requested_type)
                or (args.since and modified.date() < args.since)
                or (args.before and modified.date() >= args.before)
                or (args.search and not any(args.search.casefold() in (field or "").casefold()
                                            for field in (obj.email, obj.pseudonym)))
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
            "last_modified_utc": modified.isoformat(),
        }
        if args.show_contact:
            row.update(pseudonym=obj.pseudonym, email=obj.email)
        if args.history:
            row["history"] = list(_history(obj))
        if args.votes:
            row["votes"] = list(_votes(obj))
        yield row


def _query(argv):
    parser = admin.command_parser(__doc__)
    from alirpunkto.models.candidature import CandidatureStates
    from alirpunkto.models.member import MemberStates, MemberTypes

    parser.add_argument("--oid", help="exact application OID")
    parser.add_argument("--kind", choices=("member", "candidature"), help="stored class")
    parser.add_argument("--state", choices=CandidatureStates.get_names(), help="candidature state")
    parser.add_argument("--member-state", choices=MemberStates.get_names())
    parser.add_argument("--type", choices=MemberTypes.get_names(), help="requested or current type")
    parser.add_argument("--email", help="exact email, ignoring case")
    parser.add_argument("--pseudonym", help="exact pseudonym, ignoring case")
    parser.add_argument("--search", help="substring of email or pseudonym, ignoring case")
    parser.add_argument("--since", type=date.fromisoformat, help="modified on/after YYYY-MM-DD UTC")
    parser.add_argument("--before", type=date.fromisoformat, help="modified before YYYY-MM-DD UTC")
    parser.add_argument("--votes", action="store_true", help="include voter OIDs and choices for --oid")
    parser.add_argument("--history", action="store_true", help="include redacted history for --oid")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--show-contact", action="store_true", help="include pseudonym and email")
    output.add_argument("--count", action="store_true", help="print only the number of matches")
    output.add_argument("--oid-only", action="store_true", help="one OID per line for review")
    args = parser.parse_args(argv)
    if args.since and args.before and args.since >= args.before:
        parser.error("--since must precede --before")
    if (args.votes or args.history) and (not args.oid or args.count or args.oid_only):
        parser.error("--votes and --history require JSON output for one --oid")
    with admin.storage_path(args.data_fs) as name, admin.database(name) as root:
        members = root["members"]
        rows = _rows(members, args)
        if args.count:
            filters = (args.kind, args.state, args.member_state, args.type,
                       args.oid, args.email, args.pseudonym, args.search, args.since, args.before)
            # A total count need not load every profile and its history.
            print(len(members) if all(f is None for f in filters) else sum(1 for _ in rows))
        else:
            for row in rows:
                if args.oid_only:
                    oid = row["oid"]
                    if not oid or not oid.isprintable() or oid.strip() != oid:
                        raise admin.Refused("Unsafe OID for line-based export.")
                    print(oid)
                else:
                    print(json.dumps(row))


def main(argv=None):
    return admin.run(_query, argv)


if __name__ == "__main__":
    raise SystemExit(main())

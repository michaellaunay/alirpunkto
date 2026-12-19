"""Preview removal of unconverted candidatures. Stop Pyramid and back up first."""
import importlib
import json
from pathlib import Path
import ssl
import sys
from typing import NamedTuple

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import _zodb_admin as admin


class Removal(NamedTuple):
    oid: str
    state: str
    revision: bytes
    member_oid: str | None
    member_revision: bytes | None


def _directory_settings(args):
    from dotenv import dotenv_values

    try:
        with args.env_file.open(encoding="utf-8") as stream:
            settings = {key: value for key, value in dotenv_values(
                stream=stream, interpolate=False).items() if key.startswith("LDAP_")}
    except (OSError, UnicodeError) as exc:
        raise admin.Refused("Cannot read LDAP settings from --env-file.") from exc
    if args.ldap_host:
        settings["LDAP_SERVER"] = args.ldap_host
    if args.ldap_port is not None:
        settings["LDAP_PORT"] = str(args.ldap_port)
    required = ("LDAP_SERVER", "LDAP_BASE_DN", "LDAP_LOGIN", "LDAP_PASSWORD")
    if not all(settings.get(key) for key in required):
        raise admin.Refused("Incomplete LDAP settings in --env-file.")
    return settings


def _search(conn, base, oid, attributes):
    import ldap3
    from ldap3.utils.conv import escape_filter_chars

    # ldap3 returns False for both zero matches and failed searches.
    conn.search(base, f"(uid={escape_filter_chars(oid)})",
                search_scope=ldap3.SUBTREE, attributes=attributes)
    if (conn.result.get("type") != "searchResDone"
            or conn.result.get("result") != 0 or conn.result.get("referrals")
            or not isinstance(conn.response, list)
            or any(row.get("type") != "searchResEntry" for row in conn.response)):
        raise admin.Refused("Incomplete LDAP search.")
    return conn.response


def _check_directory(plan, settings):
    import ldap3

    base = settings["LDAP_BASE_DN"]
    user = ",".join(filter(None, (settings["LDAP_LOGIN"], settings.get("LDAP_OU"), base)))
    host = settings["LDAP_SERVER"]
    secure = (settings.get("LDAP_USE_SSL") or "false").strip().lower()
    if secure not in ("true", "1", "yes", "y", "false", "0", "no", "n"):
        raise admin.Refused("Invalid LDAP_USE_SSL setting.")
    use_ssl = secure in ("true", "1", "yes", "y")
    try:
        # A dedicated read-only bind avoids the application's test directory
        # and prevents a referral from changing the directory being checked.
        tls = ldap3.Tls(validate=ssl.CERT_REQUIRED,
                         ca_certs_file=settings.get("LDAP_CA_CERT_FILE") or None)
        server = ldap3.Server(host, port=int(settings.get("LDAP_PORT") or 389),
                              use_ssl=use_ssl, tls=tls, get_info=ldap3.NONE,
                              connect_timeout=10)
        if use_ssl and not server.ssl:
            raise admin.Refused("LDAP server URL conflicts with LDAP_USE_SSL.")
        with ldap3.Connection(server, user=user, password=settings["LDAP_PASSWORD"],
                              auto_bind=True, auto_referrals=False, read_only=True,
                              receive_timeout=10) as conn:
            if not conn.bound:
                raise admin.Refused("LDAP bind failed.")
            for item in plan:
                if _search(conn, base, item.oid, [ldap3.NO_ATTRIBUTES]):
                    raise admin.Refused(f"LDAP account found for {json.dumps(item.oid)}.")
                if item.member_oid is None:
                    continue
                # Upgrades modify employeeType on the original UID in place.
                # The Docker seed also uses ORDINARY_MEMBER for ordinary users.
                matches = _search(conn, base, item.member_oid, ["employeeType"])
                if (len(matches) != 1 or matches[0]["attributes"].get("employeeType")
                        not in (["ORDINARY"], ["ORDINARY_MEMBER"])):
                    raise admin.Refused("LDAP cannot confirm one ordinary member for "
                                        f"upgrade {json.dumps(item.oid)}.")
    except admin.Refused:
        raise
    except Exception as exc:
        raise admin.Refused("Cannot verify the account status in LDAP.") from exc


def _candidate(root, oid):
    from alirpunkto.constants_and_globals import MEMBERS_BEING_MODIFIED
    from alirpunkto.models.candidature import Candidature, CandidatureStates
    from alirpunkto.models.member import Member, MemberRoles, MemberStates, MemberTypes

    members = root["members"]
    if oid not in members:
        raise admin.Refused("OID not found.")
    obj = members[oid]
    if type(obj) is not Candidature:
        raise admin.Refused("Only a Candidature can be removed.")
    monitored = members.monitored_members
    if obj.oid != oid or monitored.get(oid, obj) is not obj:
        raise admin.Refused("Inconsistent OID or reminder reference.")
    if oid in root.get(MEMBERS_BEING_MODIFIED, {}):
        raise admin.Refused("Linked to a password reset.")
    if (obj.member_state is not MemberStates.DRAFT
            or obj.type not in (None, MemberTypes.ORDINARY, MemberTypes.COOPERATOR)):
        raise admin.Refused("Member state or type protects this record.")
    data = obj.data
    if data is not None and (
            data.role is not MemberRoles.NONE or data.number_shares_owned
            or data.unique_member_of or data.date_end_validity_yearly_contribution
            or data.date_erasure_all_data or not data.is_active):
        raise admin.Refused("Member profile protects this record.")
    if obj.candidature_state not in (
            CandidatureStates.DRAFT, CandidatureStates.EMAIL_VALIDATION,
            CandidatureStates.CONFIRMED_HUMAN, CandidatureStates.UNIQUE_DATA,
            CandidatureStates.PENDING, CandidatureStates.REFUSED):
        raise admin.Refused("Approved or unrecognized candidature state.")
    # A reset to DRAFT must not make a former member removable. Normal
    # registration changes only candidature_state until approval.
    for event in obj.modifications:
        if (event.function_name == "member_state"
                or (event.function_name == "state" and "APPROVED" in
                    (event.value_before, event.value_after))):
            raise admin.Refused("Member history protects this record.")
    member_oid = getattr(obj, "existing_member_oid", None)
    member_revision = None
    if member_oid is not None:
        member = members.get(member_oid)
        if (not member_oid or member_oid == oid or obj.type is not MemberTypes.COOPERATOR
                or not isinstance(member, Member) or member.oid != member_oid
                or member.type is not MemberTypes.ORDINARY
                or (isinstance(member, Candidature)
                    and member.candidature_state is not CandidatureStates.APPROVED)):
            raise admin.Refused("Cannot confirm the linked ordinary member in ZODB.")
        member_revision = member._p_serial
    return Removal(oid, obj.candidature_state.name, obj._p_serial, member_oid, member_revision)


def _plan(root, oids):
    members = root["members"]
    plan = []
    for oid in oids:
        try:
            plan.append(_candidate(root, oid))
        except admin.Refused as exc:
            raise admin.Refused(f"{json.dumps(oid)}: {exc}") from exc
    # Scan each index only once, regardless of batch size.
    targets = {id(members[oid]): oid for oid in oids}
    for mapping in (members, members.monitored_members):
        for key, value in mapping.items():
            if id(value) in targets and targets[id(value)] != key:
                raise admin.Refused("Multiple keys reference this candidature.")
    return plan


def _delete(argv):
    parser = admin.command_parser(__doc__)
    parser.add_argument("--env-file", required=True, type=Path, help="deployment LDAP settings")
    parser.add_argument("--ldap-host", help="host-side LDAP address")
    parser.add_argument("--ldap-port", type=int, help="host-side LDAP port")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--oid", action="append", help="one exact candidature OID")
    selection.add_argument("--oid-file", type=Path, help="reviewed UTF-8 list, one OID per line")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="commit the removal")
    mode.add_argument("--dry-run", action="store_true", help="preview only (default)")
    args = parser.parse_args(argv)
    if args.oid is not None and (len(args.oid) != 1 or not args.oid[0].strip()):
        parser.error("provide exactly one non-empty --oid")
    oids = args.oid or args.oid_file.read_text(encoding="utf-8").splitlines()
    if (not oids or len(oids) != len(set(oids))
            or any(not oid or oid.strip() != oid for oid in oids)):
        raise admin.Refused("Expected distinct OIDs, one per line without surrounding spaces.")
    settings = _directory_settings(args)
    # Load the LDAP client and hostname codec before leaving a private checkout.
    importlib.import_module("ldap3.utils.conv")
    importlib.import_module("encodings.idna")
    with admin.storage_path(args.data_fs) as name:
        # A writable FileStorage immediately creates/truncates sidecars.
        # Finish every eligibility and directory check before opening it.
        with admin.database(name) as root:
            plan = _plan(root, oids)
            _check_directory(plan, settings)
        if args.apply:
            with admin.database(name, write=True) as root:
                if _plan(root, oids) != plan:
                    raise admin.Refused("Candidature or member changed. Preview again.")
                members = root["members"]
                for item in plan:
                    members.monitored_members.pop(item.oid, None)
                    del members[item.oid]
    action = "deleted" if args.apply else "dry run: would delete"
    for item in plan:
        kind = "upgrade" if item.member_oid else "registration"
        print(f"{action} {json.dumps(item.oid)} ({item.state}, {kind})")


def main(argv=None):
    return admin.run(_delete, argv)


if __name__ == "__main__":
    raise SystemExit(main())

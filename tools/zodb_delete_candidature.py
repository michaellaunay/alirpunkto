"""Preview removal of one unconverted candidature. Stop Pyramid and back up first."""
import argparse
import json
from pathlib import Path
import ssl
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import _zodb_admin as admin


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


def _require_absent_from_ldap(oid, settings):
    """Only a successful, empty subtree search establishes absence."""
    import ldap3
    from ldap3.utils.conv import escape_filter_chars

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
            # ldap3 returns False for both zero matches and failed searches.
            conn.search(base, f"(uid={escape_filter_chars(oid)})",
                        search_scope=ldap3.SUBTREE, attributes=[ldap3.NO_ATTRIBUTES])
            if (conn.result.get("type") != "searchResDone"
                    or conn.result.get("result") != 0 or conn.result.get("referrals")):
                raise admin.Refused("Incomplete LDAP search.")
            if conn.response != []:
                raise admin.Refused("LDAP account or referral found. Refusing deletion.")
    except admin.Refused:
        raise
    except Exception as exc:
        raise admin.Refused("Cannot verify absence of the UID in LDAP.") from exc


def _candidate(root, oid):
    from alirpunkto.constants_and_globals import MEMBERS_BEING_MODIFIED
    from alirpunkto.models.candidature import Candidature, CandidatureStates
    from alirpunkto.models.member import MemberRoles, MemberStates, MemberTypes

    members = root["members"]
    if oid not in members:
        raise admin.Refused("OID not found.")
    obj = members[oid]
    if type(obj) is not Candidature:
        raise admin.Refused("Only a Candidature can be removed.")
    monitored = members.monitored_members
    if obj.oid != oid or monitored.get(oid, obj) is not obj:
        raise admin.Refused("Inconsistent OID or reminder reference.")
    if any(key != oid and value is obj for mapping in (members, monitored)
           for key, value in mapping.items()):
        raise admin.Refused("Multiple keys reference this candidature.")
    if getattr(obj, "existing_member_oid", None) is not None or oid in root.get(
            MEMBERS_BEING_MODIFIED, {}):
        raise admin.Refused("Linked to an existing member or password reset.")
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
    return obj


def _delete(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--data-fs", required=True, type=Path, help="existing FileStorage")
    parser.add_argument("--env-file", required=True, type=Path, help="deployment LDAP settings")
    parser.add_argument("--ldap-host", help="host-side LDAP address")
    parser.add_argument("--ldap-port", type=int, help="host-side LDAP port")
    parser.add_argument("--oid", required=True, action="append", help="one exact candidature OID")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="commit the removal")
    mode.add_argument("--dry-run", action="store_true", help="preview only (default)")
    args = parser.parse_args(argv)
    if len(args.oid) != 1 or not args.oid[0].strip():
        parser.error("provide exactly one non-empty --oid")
    oid = args.oid[0]
    settings = _directory_settings(args)
    with admin.storage_path(args.data_fs) as name:
        # Preflight read-only: opening a damaged storage for writing can
        # truncate an unfinished transaction or initialize an empty root.
        with admin.database(name) as root:
            obj = _candidate(root, oid)
            revision = obj._p_serial
            state = obj.candidature_state.name
            if not args.apply:
                _require_absent_from_ldap(oid, settings)
        if args.apply:
            with admin.database(name, write=True) as root:
                obj = _candidate(root, oid)
                if obj._p_serial != revision:
                    raise admin.Refused("Candidature changed. Preview it again.")
                _require_absent_from_ldap(oid, settings)
                members = root["members"]
                members.monitored_members.pop(oid, None)
                del members[oid]
    action = "deleted" if args.apply else "dry run: would delete"
    print(f"{action} {json.dumps(oid)} ({state})")


def main(argv=None):
    return admin.run(_delete, argv)


if __name__ == "__main__":
    raise SystemExit(main())

"""Host maintenance commands against a real FileStorage and an in-memory directory."""
from contextlib import closing, contextmanager
import importlib
import json
import os
from pathlib import Path
from unittest.mock import Mock, patch

import ldap3
import pytest
from ZODB import DB
from ZODB.FileStorage import FileStorage
from zc.lockfile import LockFile

from alirpunkto.constants_and_globals import MEMBERS_BEING_MODIFIED
from alirpunkto.models.candidature import Candidature, CandidatureStates
from alirpunkto.models.member import (
    Member, MemberDatas, MemberRoles, Members, MemberStates, MemberTypes,
)

COMMANDS = ("tools.zodb_query", "tools.zodb_delete_candidature")
BASE = "dc=example,dc=com"
OID = "0ea54a84-10ea-49f9-ae8a-7090164c490d"


@contextmanager
def _database(path):
    with closing(DB(FileStorage(str(path)))) as db, db.transaction() as conn:
        yield conn.root()


@pytest.fixture
def store(tmp_path, members_mapping):
    path = tmp_path / "Data.fs"
    candidate = Candidature(MemberDatas(password="private-hash", iban="private-iban"))
    candidate._oid = OID
    candidate.email = "Applicant@example.org"
    candidate.pseudonym = "Applicant"
    candidate.type = MemberTypes.COOPERATOR
    candidate.candidature_state = CandidatureStates.PENDING
    members_mapping[OID] = candidate
    members_mapping.monitored_members[OID] = candidate
    members_mapping["member"] = Member(oid="member", type=MemberTypes.ORDINARY,
                                       member_state=MemberStates.REGISTRED)
    with _database(path) as root:
        root["members"] = members_mapping
    return path


@pytest.fixture
def directory(tmp_path, monkeypatch):
    (tmp_path / "settings").write_text(
        f"LDAP_BASE_DN={BASE}\nLDAP_LOGIN=cn=admin\nLDAP_PASSWORD=test-ldap-password\n"
        "LDAP_SERVER=alirpunkto-ldap\nLDAP_PORT=389\nLDAP_USE_SSL=false\n")
    conn = ldap3.Connection(ldap3.Server("test"), client_strategy=ldap3.MOCK_SYNC)
    conn.strategy.add_entry(BASE, {"objectClass": ["domain"]})
    monkeypatch.setattr(ldap3, "Connection", lambda *args, **kwargs: conn)
    return conn


def _run(command, path, *args):
    tool = importlib.import_module(command)
    with patch("tools._zodb_admin.require_host_root"), \
            patch("tools._zodb_admin._assume_owner"), \
            patch.dict(os.environ):
        return tool.main(["--data-fs", str(path), *args])


def _delete(path, *args, oid=OID):
    return _run(COMMANDS[1], path, "--env-file", str(path.parent / "settings"),
                "--oid", oid, *args)


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("real,effective", [(1000, 1000), (0, 1000), (1000, 0)])
def test_host_root_required_even_for_help(command, real, effective, capsys):
    tool = importlib.import_module(command)
    with patch("os.getuid", return_value=real), patch("os.geteuid", return_value=effective):
        assert tool.main(["--help"]) == 1
    assert "root" in capsys.readouterr().err


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("isolation", [
    "user", "pid", "mount", "chroot", "/.dockerenv", "/run/.containerenv",
    "unreadable", "host",
])
def test_root_must_be_on_the_host(command, isolation, monkeypatch, capsys):
    tool = importlib.import_module(command)
    monkeypatch.setattr(os, "getuid", lambda: 0)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.delenv("container", raising=False)

    def namespace(path):
        if isolation == "unreadable":
            raise PermissionError
        name = Path(path).name
        number = {"pid": 0xEFFFFFFC, "user": 0xEFFFFFFD}[name]
        return f"{name}:[{1 if name == isolation else number}]"

    def samefile(left, right):
        return isolation != ("mount" if "mnt" in str(left) + str(right) else "chroot")

    with patch.dict(os.environ), patch("os.readlink", namespace), \
            patch("os.path.samefile", samefile), \
            patch("os.path.exists", lambda name: name == isolation):
        if isolation == "host":
            with pytest.raises(SystemExit) as result:
                tool.main(["--help"])
            assert result.value.code == 0
        else:
            assert tool.main(["--help"]) == 1
            assert "host" in capsys.readouterr().err


def test_storage_runs_as_owner_after_discarding_extra_groups(store):
    from tools import _zodb_admin

    with patch("os.setgroups") as groups, patch("os.setgid") as gid, \
            patch("os.setuid") as uid:
        _zodb_admin._assume_owner(store.stat())
    groups.assert_called_once_with([])
    gid.assert_called_once_with(store.stat().st_gid)
    uid.assert_called_once_with(store.stat().st_uid)


def test_query_filters_and_output_do_not_expose_private_fields(store, capsys):
    before = store.read_bytes()
    assert _run(COMMANDS[0], store, "--kind", "candidature", "--state", "PENDING",
                "--type", "COOPERATOR", "--email", "applicant@EXAMPLE.ORG",
                "--pseudonym", "applicant") == 0
    out = capsys.readouterr().out
    row = json.loads(out)
    assert row["oid"] == OID and row["monitored"]
    assert row["kind"] == "candidature"
    assert row["member_state"] == "DRAFT" and row["candidature_state"] == "PENDING"
    assert row["type"] == "COOPERATOR" and row["last_modified_utc"]
    assert "Applicant" not in out
    assert _run(COMMANDS[0], store, "--oid", OID, "--show-contact") == 0
    detail = capsys.readouterr().out
    assert json.loads(detail)["email"] == "Applicant@example.org"
    assert json.loads(detail)["pseudonym"] == "Applicant"
    for secret in ("private-hash", "private-iban", "password", "seed", "modifications"):
        assert secret not in out + detail
    assert store.read_bytes() == before


@pytest.mark.parametrize("args,count", [
    ([], 2), (["--kind", "member"], 1), (["--oid", "absent"], 0),
    (["--type", "ORDINARY", "--state", "PENDING"], 0),
    (["--member-state", "REGISTRED"], 1),
    (["--kind", "candidature", "--member-state", "REGISTRED"], 0),
    (["--email", "applicant"], 0), (["--pseudonym", "other"], 0),
])
def test_query_count(store, args, count, capsys):
    assert _run(COMMANDS[0], store, "--count", *args) == 0
    assert int(capsys.readouterr().out) == count


@pytest.mark.parametrize("mode", [[], ["--dry-run"]])
def test_preview_is_read_only(store, directory, capsys, mode):
    before = {p.name: p.read_bytes() for p in store.parent.iterdir()}
    assert _delete(store, *mode) == 0
    out = capsys.readouterr().out
    assert "dry run" in out and OID in out and "PENDING" in out
    assert {p.name: p.read_bytes() for p in store.parent.iterdir()} == before


@pytest.mark.parametrize("state", [
    "DRAFT", "EMAIL_VALIDATION", "CONFIRMED_HUMAN", "UNIQUE_DATA", "PENDING", "REFUSED",
])
def test_remove_only_unconverted_candidature_and_its_reminder(store, directory, state):
    with _database(store) as root:
        members = root["members"]
        candidate = members[OID]
        candidate.candidature_state = CandidatureStates[state]
        if state == "DRAFT":
            candidate._type = None
            del members.monitored_members[OID]
        elif state == "EMAIL_VALIDATION":
            candidate.type = MemberTypes.ORDINARY
        other = Candidature()
        members[other.oid] = members.monitored_members[other.oid] = other
        other_oid = other.oid
    assert _delete(store, "--apply") == 0
    with _database(store) as root:
        members = root["members"]
        assert set(members) == {"member", other_oid}
        assert set(members.monitored_members) == {other_oid}
    assert _delete(store, "--apply") == 1


@pytest.mark.parametrize("protection", [
    "missing", "member", "APPROVED", "REGISTRED", "DATA_MODIFIED", "DELETED",
    "invalid-state", "upgrade", "wrong-oid", "wrong-monitor", "reset",
    "previous-approval", "role", "provider", "shares", "member-alias", "monitor-alias",
])
def test_protected_record_cannot_be_removed(store, directory, protection):
    oid = protection if protection in ("missing", "member") else OID
    with _database(store) as root:
        members = root["members"]
        obj = members[OID]
        if protection == "APPROVED":
            obj.candidature_state = CandidatureStates.APPROVED
            obj._member_state = MemberStates.DRAFT
        elif protection in MemberStates.__members__:
            obj.member_state = MemberStates[protection]
        elif protection == "invalid-state":
            obj._candidature_state = "PENDING"
        elif protection == "upgrade":
            obj.existing_member_oid = "member"
        elif protection == "wrong-oid":
            obj._oid = "someone-else"
        elif protection == "wrong-monitor":
            members.monitored_members[OID] = members["member"]
        elif protection == "monitor-alias":
            members.monitored_members["alias"] = obj
        elif protection == "member-alias":
            members["alias"] = obj
        elif protection == "reset":
            root[MEMBERS_BEING_MODIFIED] = {OID: obj}
        elif protection == "previous-approval":
            obj.candidature_state = CandidatureStates.APPROVED
            obj.member_state = MemberStates.DRAFT
            obj.candidature_state = CandidatureStates.PENDING
        elif protection == "role":
            obj.data = MemberDatas(role=MemberRoles.ORDINARY)
        elif protection == "shares":
            obj.data = MemberDatas(number_shares_owned=2)
        elif protection == "provider":
            obj.type = MemberTypes.PROVIDER
    before = store.read_bytes()
    assert _delete(store, "--apply", oid=oid) == 1
    assert store.read_bytes() == before


@pytest.mark.parametrize("mode", [[], ["--apply"]])
def test_ldap_account_protects_even_a_pending_record(store, directory, mode, capsys):
    directory.strategy.add_entry(f"uid={OID},{BASE}", {"uid": OID, "isActive": "FALSE"})
    before = store.read_bytes()
    assert _delete(store, *mode) == 1
    assert "LDAP" in capsys.readouterr().err
    assert store.read_bytes() == before


@pytest.mark.parametrize("problem", ["offline", "access", "referral", "missing-config"])
def test_ldap_uncertainty_blocks_deletion(store, directory, problem, capsys):
    def search(*args, **kwargs):
        if problem == "offline":
            raise OSError("private diagnostic")
        directory.result = {"result": 50 if problem == "access" else 0,
                            "type": "searchResDone"}
        directory.response = [{"type": "searchResRef"}] if problem == "referral" else []
        return False

    directory.search = search
    if problem == "missing-config":
        (store.parent / "settings").write_text(f"LDAP_BASE_DN={BASE}\n")
    before = store.read_bytes()
    assert _delete(store, "--apply") == 1
    assert store.read_bytes() == before
    err = capsys.readouterr().err
    assert "LDAP" in err and "private diagnostic" not in err


def test_ldap_target_and_filter(store, directory):
    with patch("ldap3.Connection", return_value=directory) as connect, \
            patch.object(directory, "search", wraps=directory.search) as search:
        assert _delete(store, "--ldap-host", "127.0.0.1", "--ldap-port", "8389") == 0
    server = connect.call_args.args[0]
    assert (server.host, server.port) == ("127.0.0.1", 8389)
    assert connect.call_args.kwargs["read_only"]
    assert not connect.call_args.kwargs["auto_referrals"]
    search.assert_called_once_with(BASE, f"(uid={OID})", search_scope=ldap3.SUBTREE,
                                   attributes=[ldap3.NO_ATTRIBUTES])


def test_ldap_tls_cannot_be_downgraded_by_a_host_override(store, directory):
    import ssl

    settings = store.parent / "settings"
    settings.write_text(settings.read_text().replace("SSL=false", "SSL=true"))
    with patch("ldap3.Connection", return_value=directory) as connect:
        assert _delete(store, "--ldap-host", "ldap://localhost", "--apply") == 1
        connect.assert_not_called()
        assert _delete(store, "--ldap-host", "localhost", "--ldap-port", "636") == 0
    server = connect.call_args.args[0]
    assert server.ssl and server.tls.validate == ssl.CERT_REQUIRED


def test_changed_record_is_rechecked_under_lock(store, directory, monkeypatch):
    from tools import _zodb_admin

    open_database = _zodb_admin.database

    def edit_between_opens(name, *, write=False):
        if write:
            with _database(store) as root:
                root["members"][OID].pseudonym = "Updated"
        return open_database(name, write=write)

    monkeypatch.setattr(_zodb_admin, "database", edit_between_opens)
    assert _delete(store, "--apply") == 1
    with _database(store) as root:
        assert root["members"][OID].pseudonym == "Updated"


def test_exclusive_lock_refuses_apply(store, directory):
    before = store.read_bytes()
    with closing(LockFile(str(store) + ".lock")):
        assert _delete(store, "--apply") == 1
    assert store.read_bytes() == before


def test_abort_after_mapping_mutation(store, directory, monkeypatch):
    removed = []

    def fail_after_removal(self, key):
        del self.data[key]
        self._p_changed = True
        removed.append(key)
        raise RuntimeError("interrupted")

    monkeypatch.setattr(Members, "__delitem__", fail_after_removal)
    assert _delete(store, "--apply") == 1
    assert removed == [OID]
    with _database(store) as root:
        members = root["members"]
        assert members[OID] is members.monitored_members[OID]


@pytest.mark.parametrize("case", ["missing", "empty", "wrong-root", "symlink", "trailing"])
def test_unusable_storage_is_never_created_or_repaired(store, directory, case):
    path = store.parent / "other.fs"
    if case == "empty":
        path.touch()
    elif case == "wrong-root":
        with _database(path) as root:
            root["other"] = {}
    elif case == "symlink":
        path.symlink_to(store)
    elif case == "trailing":
        path.write_bytes(store.read_bytes() + b"incomplete")
    before = path.read_bytes() if path.exists() else None
    assert _delete(path, "--apply") == 1
    if before is None:
        assert not path.exists()
    else:
        assert path.read_bytes() == before


def test_linked_temporary_file_is_refused(store, directory):
    target = store.parent / "target"
    target.write_bytes(b"untouched")
    temporary = Path(str(store) + ".tmp")
    temporary.unlink()
    temporary.symlink_to(target)
    assert _delete(store, "--apply") == 1
    assert target.read_bytes() == b"untouched"


@pytest.mark.parametrize("extra", [["--app"], ["--oid", "member", "--apply"],
                                    ["--dry-run", "--apply"]])
def test_no_abbreviated_apply_or_second_oid(store, directory, extra):
    before = store.read_bytes()
    with pytest.raises(SystemExit) as result:
        _delete(store, *extra)
    assert result.value.code == 2
    assert store.read_bytes() == before


def _snapshot(path):
    """Include sidecar content, metadata and identity, even after a refused apply."""
    return {
        item.name: (item.read_bytes(), item.stat().st_mode, item.stat().st_ino,
                    item.stat().st_mtime_ns)
        for item in path.parent.iterdir()
    }


@pytest.mark.parametrize("reason", ["present", "unavailable"])
def test_failed_ldap_preflight_preserves_every_file(store, directory, reason):
    if reason == "present":
        directory.strategy.add_entry(f"uid={OID},{BASE}", {"uid": OID})
    else:
        directory.search = Mock(side_effect=OSError("offline"))
    Path(str(store) + ".tmp").write_bytes(b"must survive")
    before = _snapshot(store)
    assert _delete(store, "--apply") == 1
    assert _snapshot(store) == before


def _upgrade(store, state="PENDING"):
    with _database(store) as root:
        obj = root["members"][OID]
        obj.existing_member_oid = "member"
        obj.candidature_state = CandidatureStates[state]


@pytest.mark.parametrize("state", ["UNIQUE_DATA", "PENDING", "REFUSED"])
@pytest.mark.parametrize("employee_type", ["ORDINARY", "ORDINARY_MEMBER"])
def test_remove_upgrade_only_if_member_still_ordinary(store, directory, state, employee_type):
    _upgrade(store, state)
    directory.strategy.add_entry(f"uid=member,{BASE}",
                                 {"uid": "member", "employeeType": employee_type})
    with _database(store) as root:
        serial = root["members"]["member"]._p_serial
    before = _snapshot(store)
    assert _delete(store) == 0
    assert _snapshot(store) == before
    assert _delete(store, "--apply") == 0
    with _database(store) as root:
        members = root["members"]
        assert set(members) == {"member"}
        assert members["member"]._p_serial == serial
        assert OID not in members.monitored_members


def test_upgrade_preserves_ordinary_member_still_stored_as_a_candidature(store, directory):
    _upgrade(store)
    with _database(store) as root:
        original = Candidature()
        original._oid = "member"
        original.type = MemberTypes.ORDINARY
        original.candidature_state = CandidatureStates.APPROVED
        root["members"]["member"] = original
    directory.strategy.add_entry(f"uid=member,{BASE}",
                                 {"uid": "member", "employeeType": "ORDINARY"})
    assert _delete(store, "--apply") == 0
    with _database(store) as root:
        assert set(root["members"]) == {"member"}
        assert root["members"]["member"].candidature_state is CandidatureStates.APPROVED


@pytest.mark.parametrize("reason", [
    "COOPERATOR", "invalid-type", "duplicate", "absent", "missing-type",
    "local-cooperator", "approved", "previous-approval", "own-uid", "self", "missing-member",
])
def test_ambiguous_or_completed_upgrade_is_refused(store, directory, reason):
    _upgrade(store)
    with _database(store) as root:
        obj = root["members"][OID]
        if reason == "self":
            obj.existing_member_oid = OID
        if reason == "missing-member":
            del root["members"]["member"]
        if reason == "local-cooperator":
            root["members"]["member"].type = MemberTypes.COOPERATOR
        if reason in ("approved", "previous-approval"):
            obj.candidature_state = CandidatureStates.APPROVED
        if reason == "previous-approval":
            obj.member_state = MemberStates.DRAFT
            obj.candidature_state = CandidatureStates.PENDING
    if reason == "own-uid":
        directory.strategy.add_entry(f"uid={OID},{BASE}", {"uid": OID})
    if reason == "duplicate":
        directory.strategy.add_entry(f"cn=another,{BASE}",
                                     {"uid": "member", "employeeType": "ORDINARY"})
    if reason != "absent":
        attrs = {"uid": "member"}
        if reason != "missing-type":
            attrs["employeeType"] = reason if reason in ("COOPERATOR", "invalid-type") else "ORDINARY"
        directory.strategy.add_entry(f"uid=member,{BASE}", attrs)
    before = _snapshot(store)
    assert _delete(store, "--apply") == 1
    assert _snapshot(store) == before


def test_batch_from_reviewed_list_is_atomic(store, directory, capsys):
    with _database(store) as root:
        other = Candidature()
        other_oid = other.oid
        members = root["members"]
        members[other_oid] = members.monitored_members[other_oid] = other
    assert _run(COMMANDS[0], store, "--kind", "candidature", "--oid-only") == 0
    selection = store.parent / "selection"
    selection.write_text(capsys.readouterr().out)
    assert set(selection.read_text().splitlines()) == {OID, other_oid}
    args = ("--env-file", str(store.parent / "settings"), "--oid-file", str(selection))
    before = _snapshot(store)
    assert _run(COMMANDS[1], store, *args) == 0
    assert _snapshot(store) == before
    directory.strategy.add_entry(f"uid={other_oid},{BASE}", {"uid": other_oid})
    assert _run(COMMANDS[1], store, *args, "--apply") == 1
    assert _snapshot(store) == before
    directory.strategy.remove_entry(f"uid={other_oid},{BASE}")
    assert _run(COMMANDS[1], store, *args, "--apply") == 0
    with _database(store) as root:
        assert set(root["members"]) == {"member"}
        assert not root["members"].monitored_members


@pytest.mark.parametrize("lines", ["", OID + "\n" + OID, OID + "\n\nmember"])
def test_invalid_list_fails_before_deletion(store, directory, lines):
    selection = store.parent / "selection"
    selection.write_text(lines)
    before = _snapshot(store)
    assert _run(COMMANDS[1], store, "--env-file", str(store.parent / "settings"),
                "--oid-file", str(selection), "--apply") == 1
    assert _snapshot(store) == before


def test_query_dates_and_search(store, capsys):
    from datetime import datetime, timedelta, timezone

    with _database(store) as root:
        stamp = root["members"][OID]._p_mtime
    day = datetime.fromtimestamp(stamp, timezone.utc).date()
    tomorrow = day + timedelta(days=1)
    args = ["--search", "PLIca", "--count"]
    assert _run(COMMANDS[0], store, *args, "--since", str(day), "--before", str(tomorrow)) == 0
    assert capsys.readouterr().out.strip() == "1"
    for flag, limit in [("--before", day), ("--since", tomorrow)]:
        assert _run(COMMANDS[0], store, *args, flag, str(limit)) == 0
        assert capsys.readouterr().out.strip() == "0"


@pytest.mark.parametrize("args", [
    ["--votes"], ["--history"], ["--oid", OID, "--votes", "--oid-only"],
    ["--oid", OID, "--history", "--count"],
])
def test_votes_and_history_require_one_json_record(store, args):
    with pytest.raises(SystemExit) as result:
        _run(COMMANDS[0], store, *args)
    assert result.value.code == 2


def test_votes_and_history_never_dump_raw_values(store, capsys):
    from alirpunkto.models.candidature import Voter, VotingChoice

    with _database(store) as root:
        obj = root["members"][OID]
        obj.voters = [Voter("one", "hidden@example.org", "Hidden", VotingChoice.YES),
                      Voter("two", "other@example.org", "Other", "NO"),
                      Voter("three", "third@example.org", "Third")]
        obj.challenge = {"private-challenge": ("unknown", 42)}
        seed = obj.seed
    assert _run(COMMANDS[0], store, "--oid", OID, "--votes", "--history") == 0
    out = capsys.readouterr().out
    row = json.loads(out)
    assert row["votes"] == [{"voter_oid": "one", "choice": "YES"},
                            {"voter_oid": "two", "choice": "NO"},
                            {"voter_oid": "three", "choice": None}]
    assert any(event.get("after") == "PENDING" for event in row["history"])
    assert all(event["at"] and event["action"] for event in row["history"])
    for private in (seed, "private-", "@example.org", "Hidden", "Applicant", "password"):
        assert private not in out


@pytest.mark.parametrize("command,entry", [(COMMANDS[0], "_query"), (COMMANDS[1], "_delete")])
def test_internal_entry_points_also_check_host_root(command, entry):
    from tools import _zodb_admin

    with patch("os.geteuid", return_value=1000), pytest.raises(_zodb_admin.Refused, match="root"):
        getattr(importlib.import_module(command), entry)(["--help"])


def test_diagnostics_identify_import_failure_without_echoing_secrets(store, capsys):
    with patch("tools._zodb_admin.database", side_effect=ModuleNotFoundError("sensitive value")):
        assert _run(COMMANDS[0], store, "--debug") == 1
    err = capsys.readouterr().err
    assert "ModuleNotFoundError" in err and "import" in err.lower()
    assert "zodb_query.py" in err
    assert "sensitive value" not in err


def test_debug_on_ldap_failure_redacts_original_message(store, directory, capsys):
    def offline(*args, **kwargs):
        raise OSError("sensitive value")

    directory.search = offline
    assert _delete(store, "--debug") == 1
    err = capsys.readouterr().err
    assert "LDAP" in err and "OSError" in err
    assert "sensitive value" not in err

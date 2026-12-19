"""Host maintenance commands against a real FileStorage and an in-memory directory."""
from contextlib import closing, contextmanager
import importlib
import json
import os
from pathlib import Path
from unittest.mock import patch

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

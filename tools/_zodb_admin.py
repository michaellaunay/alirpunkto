"""Common host and FileStorage boundary for the ZODB maintenance commands."""
import argparse
from contextlib import closing, contextmanager
import importlib
import os
from pathlib import Path
import stat
import sys


class Refused(Exception):
    """An operator-facing error containing no credentials or object data."""


def require_host_root():
    """Require the initial Linux user and PID namespaces, even with UID 0."""
    if sys.platform != "linux" or os.getuid() != 0 or os.geteuid() != 0:
        raise Refused("Run as root on the Linux host.")

    # USER_NS_INIT_INO and PID_NS_INIT_INO from linux/nsfs.h. Also reject
    # containers sharing host PIDs and chroots with a mounted host /proc.
    try:
        if (os.readlink("/proc/self/ns/user") == "user:[4026531837]"
                and os.readlink("/proc/self/ns/pid") == "pid:[4026531836]"
                and os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt")
                and os.path.samefile("/", "/proc/1/root")
                and not os.environ.get("container")
                and not any(os.path.exists(marker) for marker in (
                    "/.dockerenv", "/run/.containerenv", "/run/systemd/container"))):
            return
    except OSError as exc:
        raise Refused("Cannot verify the Linux host namespaces.") from exc
    raise Refused("Run on the Linux host, outside containers and chroots.")


def command_parser(description):
    """Guard the command itself, including direct calls from Python."""
    require_host_root()
    # Do not let the application import discover another deployment's .env.
    from cryptography.fernet import Fernet
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    os.environ["SECRET_KEY"] = Fernet.generate_key().decode()
    parser = argparse.ArgumentParser(description=description, allow_abbrev=False)
    parser.add_argument("--data-fs", required=True, type=Path, help="existing FileStorage")
    parser.add_argument("--debug", action="store_true", help="show redacted error locations")
    return parser


def _diagnostic(exc):
    if isinstance(exc, Refused):
        return str(exc)
    if isinstance(exc, ImportError):
        return "Cannot import a module. Check the code, virtual environment and access rights."
    if isinstance(exc, FileNotFoundError):
        return "File not found. Check the database and input paths."
    if isinstance(exc, PermissionError):
        return "Permission denied. Check directory access for the Data.fs owner."
    if type(exc).__name__ == "LockError":
        return "FileStorage is locked. Stop Pyramid and other writers."
    return "Could not process the FileStorage or input files."


def _debug_error(exc):
    # Never format exception text, source lines or locals. LDAP errors and
    # deserialization failures can contain personal data and passwords.
    print(f"debug: uid={os.geteuid()} gid={os.getegid()}", file=sys.stderr)
    while exc is not None:
        print(f"debug: {type(exc).__name__}", file=sys.stderr)
        frame = exc.__traceback__
        while frame is not None:
            code = frame.tb_frame.f_code
            print(f"  {os.path.basename(code.co_filename)}:{frame.tb_lineno} {code.co_name}",
                  file=sys.stderr)
            frame = frame.tb_next
        exc = exc.__cause__


def run(command, argv):
    argv = sys.argv[1:] if argv is None else argv
    try:
        command(argv)
        return 0
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {_diagnostic(exc)}", file=sys.stderr)
        if "--debug" in argv:
            _debug_error(exc)
        return 1


def _assume_owner(info):
    os.setgroups([])
    os.setgid(info.st_gid)
    os.setuid(info.st_uid)


@contextmanager
def storage_path(path: Path):
    require_host_root()
    # The checkout and virtual environment may be below a private home.
    # Load trusted code now, but never open the database as the launcher.
    for module in ("ZODB.FileStorage", "alirpunkto.models.candidature",
                   "alirpunkto.models.users", "BTrees.OOBTree"):
        importlib.import_module(module)
    # The Docker volume's ancestors may be traversable only by root. Keep
    # a directory descriptor, then permanently drop privileges before
    # reading any pickle or creating sidecars owned by the application.
    directory = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size <= 4:
            raise Refused("Expected an existing, non-empty regular Data.fs file.")
        _assume_owner(info)
        name = f"/proc/self/fd/{directory}/{path.name}"
        for suffix in (".lock", ".tmp", ".index", ".index_tmp"):
            try:
                sidecar = os.lstat(name + suffix)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(sidecar.st_mode) or sidecar.st_nlink != 1:
                raise Refused(f"Unsafe Data.fs{suffix} file.")
        previous_mask = os.umask(0o077)
        try:
            yield name
        finally:
            os.umask(previous_mask)
    finally:
        os.close(directory)


@contextmanager
def database(name, *, write=False):
    """Use a private transaction and never bootstrap a missing members mapping."""
    import transaction
    from ZODB import DB
    from ZODB.FileStorage import FileStorage
    from alirpunkto.models.member import Members

    storage = FileStorage(name, read_only=not write)
    try:
        if storage.getSize() != os.stat(name).st_size:
            raise Refused("Incomplete FileStorage. Check the backup and stop all writers.")
        db = DB(storage)
    except BaseException:
        storage.close()
        raise
    manager = transaction.TransactionManager()
    with closing(db), closing(db.open(transaction_manager=manager)) as connection:
        try:
            root = connection.root()
            if not isinstance(root.get("members"), Members):
                raise Refused("Missing or invalid AlirPunkto members mapping.")
            yield root
            if write:
                manager.commit()
        finally:
            manager.abort()

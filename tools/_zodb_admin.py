"""Common host and FileStorage boundary for the ZODB maintenance commands."""
from contextlib import closing, contextmanager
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


def run(command, argv):
    """Check privileges before parsing arguments or importing the application."""
    try:
        require_host_root()
        # The model import initializes the web app's secret cache. Offline
        # storage access needs no signing key or implicit discovery of .env.
        from cryptography.fernet import Fernet
        os.environ["PYTHON_DOTENV_DISABLED"] = "1"
        os.environ["SECRET_KEY"] = Fernet.generate_key().decode()
        command(argv)
        return 0
    except Refused as exc:
        print(f"error: {exc}", file=sys.stderr)
    except Exception as exc:
        # Deserialization and directory exceptions may include private data.
        print(f"error: {type(exc).__name__}. Check Data.fs, its lock and permissions.",
              file=sys.stderr)
    return 1


def _assume_owner(info):
    os.setgroups([])
    os.setgid(info.st_gid)
    os.setuid(info.st_uid)


@contextmanager
def storage_path(path: Path):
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

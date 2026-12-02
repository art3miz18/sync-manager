"""Descriptor-relative filesystem access for the Linux container and macOS dev server."""
import ctypes
import errno
import hashlib
import logging
import os
import stat
import sys
from contextlib import contextmanager
from pathlib import Path
from threading import RLock

from .policy import MAX_BYTES, MAX_ENTRIES, MAX_FILES, Problem, fold, ignored, parts, project_parts
from .storage import uid

DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


UNSUPPORTED = {errno.ENOSYS, errno.ENOTSUP, errno.EINVAL}


def publish_new(fd, stage, name):
    """Use atomic no-clobber rename where available, or publish with a hard link."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename = getattr(libc, "renameatx_np", None)
        flag = 0x4  # RENAME_EXCL
    else:
        rename = getattr(libc, "renameat2", None)
        flag = 1  # RENAME_NOREPLACE
    try:
        if rename is not None:
            rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            rename.restype = ctypes.c_int
            if rename(fd, os.fsencode(stage), fd, os.fsencode(name), flag) == 0:
                return
            failure = ctypes.get_errno()
            if failure not in UNSUPPORTED:
                raise OSError(failure, os.strerror(failure))
        os.link(stage, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
    except FileExistsError as exc:
        raise Problem(409, "Destination appeared during transfer.") from exc


def sync_directory(fd):
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in UNSUPPORTED:
            raise
        logging.getLogger(__name__).warning("The mounted filesystem does not support directory fsync.")


def sha(content):
    return hashlib.sha256(content).hexdigest()


def assert_hash(content, want):
    if sha(content) != want:
        raise Problem(409, "Content failed SHA-256 verification.")


def assert_destination(current, expected):
    if (None if current is None else sha(current)) != expected:
        raise Problem(409, "Destination changed after preview. Scan and preview again.")


def info_at(fd, name):
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def check_case(fd, name):
    key = fold(name)
    if any(other != name and fold(other) == key for other in os.listdir(fd)):
        raise Problem(409, "A Windows filename collision was detected.")


class ProjectFiles:
    def __init__(self, root: Path, store):
        self.root = root
        self.store = store
        self.lock = RLock()

    @contextmanager
    def directory(self, names, *, create=False, portable=False):
        fd = os.open("/", DIR)
        try:
            for name in (*self.root.parts[1:], *names):
                if portable:
                    check_case(fd, name)
                try:
                    next_fd = os.open(name, DIR, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(name, mode=0o755, dir_fd=fd)
                    except FileExistsError:
                        pass
                    next_fd = os.open(name, DIR, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            yield fd
        except OSError as exc:
            if isinstance(exc, FileNotFoundError):
                raise Problem(404, "Folder or file is missing.") from exc
            raise Problem(409, "A folder is inaccessible, linked, or no longer a directory.") from exc
        finally:
            os.close(fd)

    @contextmanager
    def child(self, root_fd, names, *, create=False):
        """Walk beneath an already opened project root, checking every component."""
        fd = os.dup(root_fd)
        try:
            for name in names:
                check_case(fd, name)
                try:
                    next_fd = os.open(name, DIR, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(name, mode=0o755, dir_fd=fd)
                    except FileExistsError:
                        pass
                    next_fd = os.open(name, DIR, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            yield fd
        finally:
            os.close(fd)

    @staticmethod
    def open_file(fd, name):
        info = info_at(fd, name)
        if info is None:
            return None
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Problem(409, "Links and special files are excluded.")
        raw = os.open(name, READ, dir_fd=fd)
        try:
            before = os.fstat(raw)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise Problem(409, "Links and special files are excluded.")
            if before.st_size > MAX_BYTES:
                raise Problem(413, "File exceeds the 64 MiB project limit.")
            with os.fdopen(os.dup(raw), "rb") as stream:
                content = stream.read(MAX_BYTES + 1)
            after = os.fstat(raw)
            if len(content) != before.st_size or (
                before.st_mtime_ns, before.st_ctime_ns, before.st_size
            ) != (after.st_mtime_ns, after.st_ctime_ns, after.st_size):
                raise Problem(409, "File changed while it was being read.")
            return content
        finally:
            os.close(raw)

    def manifest(self, folder):
        files, folders, blocked = {}, [], []
        visited = 0

        def walk(fd, prefix):
            nonlocal visited
            for name in sorted(os.listdir(fd)):
                visited += 1
                if visited > MAX_ENTRIES:
                    raise Problem(413, "Project has too many directory entries.")
                path = prefix + name
                try:
                    parts(path)
                except Problem:
                    continue
                if ignored(name):
                    blocked.append(path)
                    continue
                info = info_at(fd, name)
                if info is None:
                    raise Problem(409, "Directory changed during scan. Scan again.")
                if stat.S_ISDIR(info.st_mode):
                    folders.append(path)
                    sub = os.open(name, DIR, dir_fd=fd)
                    try:
                        walk(sub, path + "/")
                    finally:
                        os.close(sub)
                elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_BYTES:
                    blocked.append(path)
                else:
                    if len(files) >= MAX_FILES:
                        raise Problem(413, "Project exceeds the 5,000-file scan limit.")
                    content = self.open_file(fd, name)
                    if content is None:
                        raise Problem(409, "Directory changed during scan. Scan again.")
                    files[path] = {"sha": sha(content), "size": len(content)}

        with self.lock, self.directory(parts(folder)) as root:
            walk(root, "")
        return {"files": files, "folders": folders, "blocked": blocked}

    def read(self, folder, path):
        *parents, name = project_parts(path)
        with self.lock, self.directory(parts(folder)) as root, self.child(root, parents) as fd:
            check_case(fd, name)
            content = self.open_file(fd, name)
        if content is None:
            raise Problem(404, "File is missing.")
        return content

    def write(self, project, folder, path, content, expected, wanted):
        *parents, name = project_parts(path)
        assert_hash(content, wanted)
        with self.lock, self.directory(parts(folder)) as root, self.child(root, parents, create=expected is None) as fd:
            check_case(fd, name)
            current = self.open_file(fd, name)
            assert_destination(current, expected)
            stage = f".sync-manager-part-{uid()}"
            try:
                raw = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
                with os.fdopen(raw, "wb") as stream:
                    stream.write(content)
                    if current is not None:
                        os.fchmod(stream.fileno(), stat.S_IMODE(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode) & 0o777)
                    stream.flush()
                    os.fsync(stream.fileno())
                assert_hash(self.open_file(fd, stage), wanted)
                if current is not None:
                    self.store.snapshot(project, path, expected, current)
                check_case(fd, name)
                assert_destination(self.open_file(fd, name), expected)
                if expected is None:
                    publish_new(fd, stage, name)
                else:
                    os.replace(stage, name, src_dir_fd=fd, dst_dir_fd=fd)
            finally:
                try:
                    os.unlink(stage, dir_fd=fd)
                except FileNotFoundError:
                    pass
            sync_directory(fd)
            assert_hash(self.open_file(fd, name), wanted)
        return {"sha": wanted}

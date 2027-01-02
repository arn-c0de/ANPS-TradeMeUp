"""Open application diagnostics without following links or exposing them to other users."""
import errno
import os
import stat


def open_local_file(path: str, flags: int) -> int:
    """Opener for regular files. Apply truncation only after checking the file descriptor."""
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if not nofollow and os.path.islink(path):
        raise OSError(errno.ELOOP, "Symbolic links are not allowed", path)
    descriptor = os.open(path, (flags & ~os.O_TRUNC) | nofollow | getattr(os, "O_NONBLOCK", 0), 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise OSError(errno.EACCES, "Expected a regular file with no other links", path)
        if flags & (os.O_WRONLY | os.O_RDWR) and hasattr(os, "fchmod") and info.st_mode & 0o077:
            os.fchmod(descriptor, 0o600)
        if flags & os.O_TRUNC:
            os.ftruncate(descriptor, 0)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor

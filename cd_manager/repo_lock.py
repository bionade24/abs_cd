import fcntl
import os
from contextlib import contextmanager
from django.conf import settings


@contextmanager
def repo_lock():
    """Advisory lock for pacman repository operations.

    Uses fcntl.flock on a lock file in the repository directory.
    Coordinates repo-add/repo-remove + signing, and cache cleaning.
    Best-effort locking: if the repo directory doesn't exist or
    the lock cannot be acquired, the critical section runs without
    locking (degraded mode).
    """
    lock_path = os.path.join(settings.PACMANREPO_PATH, ".repo.lock")
    try:
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    except OSError:
        pass  # Directory may not exist yet; fall back to no-lock mode
    try:
        with open(lock_path, "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
    except (IOError, OSError):
        # Could not acquire lock; run critical section without protection
        try:
            yield
        finally:
            pass

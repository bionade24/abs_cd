import os
import re
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError


# Git remote URLs may use a number of transports. Some of them are dangerous:
# 'ext::' makes git run an arbitrary command, 'file://' reaches into the local
# filesystem and the scp like syntax 'user@host:path' is not a URL at all.
# Only the protocols meant for remote repositories are allowed here.
ALLOWED_REPO_URL_SCHEMES = ('http', 'https', 'ssh', 'git')


# A pkgname is used as a directory name below PKGBUILDREPOS_PATH and as the
# name of the AUR repository. According to `man PKGBUILD` a pkgname may only
# consist of lowercase letters, digits and the characters @ . _ + - and must
# not start with a hyphen or a dot. Keeping to that grammar guarantees that a
# pkgname is always a single, harmless path component.
PKGNAME_REGEX = re.compile(r'^[a-z0-9][a-z0-9@._+-]*$')
# Versions are read from .SRCINFO files of upstream repositories and end up in
# file name patterns, so they get their own whitelist.
PKGVER_REGEX = re.compile(r'^[A-Za-z0-9._+]+$')
PKGREL_REGEX = re.compile(r'^[0-9]+(\.[0-9]+)*$')
EPOCH_REGEX = re.compile(r'^[0-9]+$')


def validate_pkgname(value):
    """Model validator: reject package names that are unsafe as a path."""
    if not isinstance(value, str) or not PKGNAME_REGEX.match(value):
        raise ValidationError(
            'Invalid package name: %(value)s. A package name must consist of '
            'lowercase letters, digits and the characters @ . _ + - and must '
            'not start with a dot or a hyphen.',
            params={'value': value},
            code='invalid_pkgname')


def is_valid_pkgname(value):
    return isinstance(value, str) and bool(PKGNAME_REGEX.match(value))


def is_valid_pkgver(value):
    return isinstance(value, str) and bool(PKGVER_REGEX.match(value))


def is_valid_pkgrel(value):
    return isinstance(value, str) and bool(PKGREL_REGEX.match(value))


def is_valid_epoch(value):
    return isinstance(value, str) and bool(EPOCH_REGEX.match(value))


def _contained(base, target):
    try:
        return os.path.commonpath([base, target]) == base
    except ValueError:
        return False


def is_within(base_dir, path):
    """Return True if path resolves to a location inside base_dir."""
    base = os.path.realpath(base_dir)
    target = os.path.realpath(path)
    return _contained(base, target)


def is_safe_path_component(value):
    """Return True if value can be used as a single path component."""
    if not isinstance(value, str) or value in ('', '.', '..'):
        return False
    if os.sep in value:
        return False
    return os.altsep is None or os.altsep not in value


def safe_join(base_dir, *parts):
    """Join parts onto base_dir and refuse to leave base_dir.

    Both the lexically normalized path and the fully resolved path (which
    follows symlinks) have to stay inside base_dir, so neither a '..'
    sequence nor a symlink pointing outside of base_dir can be used to escape.

    Returns the joined path. Raises ValueError if the result would end up
    outside of base_dir.
    """
    base = os.path.abspath(base_dir)
    joined = os.path.normpath(os.path.join(base, *parts))
    if not _contained(base, joined):
        raise ValueError(f"Refusing to use path outside of {base}: {joined}")
    if not _contained(os.path.realpath(base), os.path.realpath(joined)):
        raise ValueError(f"Refusing to use path outside of {base}: {joined}")
    return joined


def package_dir(base_dir, name):
    """Return the directory of the package `name` below base_dir.

    The name has to be a single path component, so it can only ever address
    a direct child of base_dir, and the result has to stay inside base_dir.
    Raises ValueError otherwise.
    """
    if not is_safe_path_component(name):
        raise ValueError(f"Invalid package name: {name}")
    return safe_join(base_dir, name)


# The AUR is reached over SSH. The host and the user are pinned here on
# purpose: a git remote URL must never be derived from a user supplied value,
# because git supports transports like 'ext::' that run arbitrary commands.
AUR_HOST = 'aur.archlinux.org'
AUR_USER = 'aur'
AUR_REMOTE_NAME = 'aur'


def aur_remote_url(pkgname):
    """Return the git remote URL of the AUR repository of a package.

    The URL is built from a validated package name and the pinned AUR host,
    so it can only ever address the repository of that very package.
    Raises ValueError if the name is not a valid package name.
    """
    if not is_valid_pkgname(pkgname):
        raise ValueError(f"Invalid package name for AUR push: {pkgname}")
    return f"{AUR_USER}@{AUR_HOST}:{pkgname}.git"


class InvalidRepoUrlError(Exception):
    """A repository URL is not one that git can clone from.

    This is deliberately not a ValueError: the callers of the git helpers
    use ValueError to detect a broken clone and re-download it, and a URL that
    git must not be pointed at has to abort the operation instead.
    """


def repo_url_scheme(value):
    """Return the scheme of a git remote URL.

    Raises InvalidRepoUrlError if the URL is not one that git can clone from,
    that is if it does not use one of the allowed protocols or if it has no
    host.
    """
    if not isinstance(value, str) or not value.strip():
        raise InvalidRepoUrlError(f"Invalid repository URL: {value!r}")
    try:
        parsed = urlsplit(value.strip())
    except ValueError as e:
        raise InvalidRepoUrlError(f"Invalid repository URL: {value!r}") from e
    if parsed.scheme not in ALLOWED_REPO_URL_SCHEMES:
        raise InvalidRepoUrlError(
            f"Invalid repository URL: {value!r}. Only the protocols "
            f"{', '.join(ALLOWED_REPO_URL_SCHEMES)} are allowed.")
    if not parsed.netloc:
        raise InvalidRepoUrlError(f"Invalid repository URL: {value!r}. It has no host.")
    return parsed.scheme


def validate_repo_url(value):
    """Model validator: repo_url has to be a URL that git can clone from."""
    try:
        repo_url_scheme(value)
    except InvalidRepoUrlError as e:
        raise ValidationError(str(e), code='invalid_repo_url')

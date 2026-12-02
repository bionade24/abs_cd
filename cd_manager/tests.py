import logging
import os
import tempfile
from unittest import mock
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from cd_manager.alpm import ALPMHelper, PackageNotFoundError
from cd_manager.path_helper import (InvalidRepoUrlError, aur_remote_url,
                                   package_dir, repo_url_scheme, safe_join)
from cd_manager.recursion_helper import Recursionlimit
from cd_manager.models import Package

# Prototype implementation for Package.build() to check the visitor does the job


def print_deps(pkgname, level=0, visited=None):
    if not visited:
        visited = []
    if pkgname in visited:
        return True
    visited.append(pkgname)
    try:
        deps = ALPMHelper().get_deps(pkgname=pkgname, rundeps=True, makedeps=True)
    except PackageNotFoundError as err:
        print(" " * level + str(err))
        return False
    print(" " * level + pkgname + " has " + str(len(deps)) + " dependencies.")

    with Recursionlimit(2000):
        for dep in deps:
            dep = ALPMHelper.parse_dep_req(dep)
            print_deps(dep.name, level + 1, visited)
    return True if len(deps) > 0 else False


@override_settings(PACMAN_CONFIG_PATH="./tests/pacman.conf")
class TestALPMHelper(TestCase):

    def setUp(self):
        if not os.path.exists("./tests/testroot/"):
            os.mkdir("./tests/testroot/")
        pkgs = ["gazebo-10", "ignition-transport", "ignition-transport-4", "sdformat", "sdformat-6",
                "seafile-client", "seafile", "nheko", "mtxclient",
                "lmdbxx"]
        for package in pkgs:
            Package.objects.create(name=package,
                                   # Git clone file://path/to/repo.bundle doesn't work
                                   repo_url=f"{os.getcwd()}/tests/pkgbuild_remote/{package}.bundle",
                                   aur_push=False)
        print(Package.objects.all())

    # A ROS package with very minimal depencencies
    @override_settings(PKGBUILDREPOS_PATH="./tests/pkgbuild_local", PACMANREPO_PATH="./tests/repo")
    def test_ros_melodic_genmsg(self):
        logging.disable(logging.INFO)
        assert print_deps("ros-melodic-genmsg")

    # A ROS package with a lot of dependencies
    @override_settings(PKGBUILDREPOS_PATH="./tests/pkgbuild_local", PACMANREPO_PATH="./tests/repo")
    def test_ros_melodic_desktop_full(self):
        logging.disable(logging.INFO)
        assert print_deps("ros-melodic-desktop-full")

    def test_for_falsely_found_deps(self):
        deps = (ALPMHelper().get_deps(pkgname="ros-build-tools-py3", rundeps=True, makedeps=True))
        assert len(deps) == 1
        assert "bash" in deps

    @override_settings(PKGBUILDREPOS_PATH="./tests/pkgbuild_local", PACMANREPO_PATH="./tests/repo")
    def test_versioned_dependencies(self):
        alpm = ALPMHelper()

        def figure_out_local_deps(pkgname):
            pkgs = list()
            wanted_deps = alpm.get_deps(pkgname, rundeps=True, makedeps=True)
            print(wanted_deps)
            for wanted_dep in wanted_deps:
                wanted_dep = ALPMHelper.parse_dep_req(wanted_dep)
                query = Package.objects.filter(name__icontains=wanted_dep.name)
                if len(query) == 0:
                    continue
                for potdep in query:
                    if ALPMHelper.satifies_ver_req(wanted_dep, potdep.name):
                        pkgs.append(potdep.name)
                        break
            return pkgs

        gazebo_deps = figure_out_local_deps("gazebo-10")
        assert 'sdformat-6' in gazebo_deps
        assert 'ignition-transport-4' in gazebo_deps
        assert 'sdformat' not in gazebo_deps
        assert 'ignition-transport' not in gazebo_deps

        seafile_client_deps = figure_out_local_deps("seafile-client")
        assert 'seafile' in seafile_client_deps

        nheko_deps = figure_out_local_deps("nheko")
        assert 'mtxclient' in nheko_deps
        assert 'lmdbxx' in nheko_deps

        #if os.path.isdir("./tests"):
        #    shutil.rmtree("./tests")


class TestPackageNamePathSafety(TestCase):
    """A package name is used as a directory name and as a file name pattern,
    so it must never be able to point outside of the configured base dirs."""

    UNSAFE_NAMES = ['../../etc', '../../../root', 'foo/bar', '/etc/passwd', '..',
                    '.hidden', 'Foo', 'foo bar', '']

    def test_safe_join_rejects_traversal(self):
        for name in ['../../etc', '../../../root/.ssh']:
            with self.assertRaises(ValueError, msg=name):
                safe_join('/var/packages', name)

    def test_package_dir_rejects_traversal(self):
        for name in ['../../etc', '../../../root/.ssh', 'foo/bar', '/etc/passwd', '..', '']:
            with self.assertRaises(ValueError, msg=name):
                package_dir('/var/packages', name)

    def test_package_dir_allows_regular_names(self):
        self.assertEqual(package_dir('/var/packages', 'linux-akulm'),
                         os.path.join('/var/packages', 'linux-akulm'))

    def test_safe_join_allows_regular_names(self):
        self.assertEqual(safe_join('/var/packages', 'linux-akulm'),
                         os.path.join('/var/packages', 'linux-akulm'))

    def test_package_dir_rejects_symlink_escape(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = os.path.join(tmpdir, 'base')
            outside = os.path.join(tmpdir, 'outside')
            os.makedirs(base)
            os.makedirs(outside)
            os.symlink(outside, os.path.join(base, 'evil'))
            with self.assertRaises(ValueError):
                package_dir(base, 'evil')

    def test_model_validator_rejects_unsafe_names(self):
        for name in self.UNSAFE_NAMES:
            package = Package(name=name, repo_url='https://example.org/x.git')
            with self.assertRaises(ValidationError, msg=name):
                package.full_clean()

    def test_model_validator_accepts_regular_names(self):
        for name in ['linux-akulm', 'python-foo', 'gtk+', 'foo.bar', '2fa', 'a_b',
                     'gazebo-10', 'seafile-client']:
            package = Package(name=name, repo_url='https://example.org/x.git')
            package.full_clean()

    def test_admin_form_rejects_unsafe_name(self):
        from cd_manager.admin import PackageAdmin
        form = PackageAdmin(Package, None).get_form(None)(
            {'name': '../../etc', 'repo_url': 'https://example.org/x.git',
             'aur_push': 'on'})
        self.assertFalse(form.is_valid())
        self.assertIn('name', form.errors)

    def test_repo_status_check_refuses_traversal(self):
        # objects.create() bypasses model validators, so the path handling
        # has to refuse the name on its own.
        package = Package.objects.create(name='../../etc', repo_url='https://example.org/x.git')
        with self.assertRaises(ValueError):
            package.pkgbuild_repo_status_check()

    def test_delete_does_not_touch_paths_outside_base_dir(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            victim = os.path.join(tmpdir, 'victim')
            os.makedirs(victim)
            base = os.path.join(tmpdir, 'packages')
            os.makedirs(base)
            with override_settings(PKGBUILDREPOS_PATH=base):
                package = Package.objects.create(name='../../victim',
                                                 repo_url='https://example.org/x.git')
                with mock.patch('cd_manager.models.subprocess.run'):
                    package.delete()
            self.assertTrue(os.path.isdir(victim), "victim directory was removed")


class TestAURPush(TestCase):
    """The AUR remote URL has to be derived from a validated package name and
    a pinned host, and the remote that is persisted in the git config must not
    point anywhere else."""

    def test_remote_url_rejects_invalid_names(self):
        for name in ['../../etc', 'foo/bar', 'ext::sh -c id', '', 'Foo',
                     'aur@evil.com:x', 'aur.archlinux.org:other']:
            with self.assertRaises(ValueError, msg=name):
                aur_remote_url(name)

    def test_remote_url_pins_host_and_user(self):
        url = aur_remote_url('linux-akulm')
        self.assertEqual(url, 'aur@aur.archlinux.org:linux-akulm.git')
        self.assertNotIn('://', url)
        self.assertNotIn('/', url)
        self.assertEqual(url.count('@'), 1)
        self.assertEqual(url.split('@', 1)[1].split(':', 1)[0], 'aur.archlinux.org')

    def test_push_refuses_invalid_package_name(self):
        package = Package.objects.create(name='../../etc', repo_url='https://example.org/x.git')
        with mock.patch('cd_manager.models.Repo') as repo:
            package.push_to_aur()
        repo.assert_not_called()
        self.assertIn('Invalid package name', package.aur_push_output)

    def test_push_creates_the_remote_with_the_pinned_url(self):
        package = Package.objects.create(name='linux-akulm', repo_url='https://example.org/x.git')
        repo = mock.MagicMock()
        repo.remote.side_effect = ValueError("Remote named 'aur' didn't exist")
        remote = mock.MagicMock()
        remote.push.return_value = [mock.MagicMock(summary='pushed')]
        repo.create_remote.return_value = remote
        with mock.patch('cd_manager.models.Repo', return_value=repo):
            package.push_to_aur()
        repo.create_remote.assert_called_once_with('aur', 'aur@aur.archlinux.org:linux-akulm.git')
        remote.fetch.assert_called_once()
        remote.push.assert_called_once()
        self.assertEqual(package.aur_push_output, 'pushed')

    def test_push_resets_a_remote_pointing_elsewhere(self):
        package = Package.objects.create(name='linux-akulm', repo_url='https://example.org/x.git')
        stale = mock.MagicMock()
        stale.url = 'aur@aur.archlinux.org:somebody-elses-pkg.git'
        fresh = mock.MagicMock()
        fresh.push.return_value = [mock.MagicMock(summary='pushed')]
        repo = mock.MagicMock()
        repo.remote.return_value = stale
        repo.create_remote.return_value = fresh
        with mock.patch('cd_manager.models.Repo', return_value=repo):
            package.push_to_aur()
        repo.delete_remote.assert_called_once_with('aur')
        repo.create_remote.assert_called_once_with('aur', 'aur@aur.archlinux.org:linux-akulm.git')
        stale.fetch.assert_not_called()
        stale.push.assert_not_called()
        fresh.fetch.assert_called_once()
        fresh.push.assert_called_once()

    def test_push_keeps_a_correct_remote(self):
        package = Package.objects.create(name='linux-akulm', repo_url='https://example.org/x.git')
        remote = mock.MagicMock()
        remote.url = 'aur@aur.archlinux.org:linux-akulm.git'
        remote.push.return_value = [mock.MagicMock(summary='pushed')]
        repo = mock.MagicMock()
        repo.remote.return_value = remote
        with mock.patch('cd_manager.models.Repo', return_value=repo):
            package.push_to_aur()
        repo.delete_remote.assert_not_called()
        repo.create_remote.assert_not_called()
        remote.fetch.assert_called_once()
        remote.push.assert_called_once()


class TestRepoUrlValidation(TestCase):
    """repo_url has to be a URL that git can clone from."""

    ALLOWED = ['https://github.com/archlinux/svntogit-community.git',
               'http://github.com/foo/bar.git',
               'ssh://git@github.com/foo/bar.git',
               'git://github.com/foo/bar.git',
               'HTTPS://github.com/foo/bar.git']

    REJECTED = ['file:///etc/passwd',
                'ext::sh -c "id"',
                'ftp://github.com/foo/bar.git',
                'ftps://github.com/foo/bar.git',
                'javascript:alert(1)',
                'git@github.com:foo/bar.git',
                '/local/path/to/repo.bundle',
                './relative/path.git',
                'https:///no/host.git',
                '',
                None]

    def test_allowed_urls_pass(self):
        for url in self.ALLOWED:
            self.assertIn(repo_url_scheme(url), ('http', 'https', 'ssh', 'git'), url)

    def test_rejected_urls_raise(self):
        for url in self.REJECTED:
            with self.assertRaises(InvalidRepoUrlError, msg=repr(url)):
                repo_url_scheme(url)

    def test_model_validator_rejects_bad_urls(self):
        for url in self.REJECTED:
            package = Package(name='demo-pkg', repo_url=url)
            with self.assertRaises(ValidationError, msg=repr(url)):
                package.full_clean()

    def test_model_validator_accepts_good_urls(self):
        for url in self.ALLOWED:
            package = Package(name='demo-pkg', repo_url=url)
            package.full_clean()

    def test_admin_form_rejects_bad_url(self):
        from cd_manager.admin import PackageAdmin
        form = PackageAdmin(Package, None).get_form(None)(
            {'name': 'demo-pkg', 'repo_url': 'ext::sh -c id', 'aur_push': 'on'})
        self.assertFalse(form.is_valid())
        self.assertIn('repo_url', form.errors)

    def test_clone_refuses_a_url_git_cannot_clone_from(self):
        package = Package.objects.create(name='demo-pkg', repo_url='ext::sh -c id')
        with mock.patch('cd_manager.models.Repo') as repo:
            with self.assertRaises(InvalidRepoUrlError):
                package.pkgbuild_repo_status_check()
        repo.assert_not_called()

    def test_pull_refuses_a_remote_url_git_cannot_clone_from(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            # The package directory has to exist, otherwise the clone instead
            # of the pull would be checked.
            os.makedirs(os.path.join(tmpdir, 'demo-pkg'))
            package = Package.objects.create(name='demo-pkg', repo_url='https://example.org/x.git')
            with override_settings(PKGBUILDREPOS_PATH=tmpdir):
                with mock.patch('cd_manager.models.Repo') as repo:
                    remote = mock.MagicMock()
                    remote.exists.return_value = True
                    remote.urls = ['ext::sh -c id']
                    repo.return_value.bare = False
                    repo.return_value.remote.return_value = remote
                    with self.assertRaises(InvalidRepoUrlError):
                        package.pkgbuild_repo_status_check()
        remote.pull.assert_not_called()

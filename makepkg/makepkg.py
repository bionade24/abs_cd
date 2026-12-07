import docker
import gpg.errors
import json
import logging
import os
import subprocess
from datetime import datetime, timedelta
from django.utils import timezone
from django.conf import settings
from cd_manager import models
from cd_manager.path_helper import package_dir
from cd_manager.repo_lock import repo_lock
from .docker_conn import Connection


REPO_ADD_BIN = '/usr/bin/repo-add'
BUILDCONT_IMG = 'abs_cd/makepkg'
MAKEPKG_IMG_VERSION = '2'
logger = logging.getLogger(__name__)


def get_pacmanrepo_host_path():
    if settings.PACMANREPO_HOST_PATH == 'Docker-volume':
        return Connection().volumes.list(filters={"label": "com.docker.compose.volume=local-repo"})[0].name
    else:
        return settings.PACMANREPO_HOST_PATH


class PackageSystem:

    def __init__(self):
        if settings.PACMANDB_FILENAME not in os.listdir(settings.PACMANREPO_PATH):
            # 1st run or repo name changed
            with repo_lock():
                proc = subprocess.run([REPO_ADD_BIN, '-q', settings.PACMANDB_FILENAME],
                                      stderr=subprocess.PIPE, cwd=settings.PACMANREPO_PATH)
                if proc.returncode != 0:
                    logger.error("Creating the pacman repo failed:\n" + proc.stderr)
            self._generate_image()
            return
        try:
            image = Connection().images.get(BUILDCONT_IMG)
        except docker.errors.ImageNotFound:
            self._generate_image()
            return
        if (image.labels or {}).get('org.abs-cd.makepkg-version') != MAKEPKG_IMG_VERSION:
            logger.info(f"Makepkg image is outdated, regenerating {BUILDCONT_IMG}")
            self._generate_image()
            return
        one_week_ago = timezone.now() - timedelta(days=7)
        if datetime.utcfromtimestamp(image.history()[0]['Created']) < one_week_ago:
            self._generate_image()

    @staticmethod
    def _generate_image():
        logger.info(f"Generating new image of {BUILDCONT_IMG}, please wait")
        _, logs = Connection().images.build(
            tag=BUILDCONT_IMG, path=os.path.join(settings.ABS_CD_PROJECT_DIR, 'makepkg/docker'), rm=True, pull=True)
        kw = 'stream'
        logger.info("".join(map(lambda lobj: lobj[kw] if kw in lobj else '', logs)))

    # pkgbase should be type cd_manager.models.Package()
    def build(self, pkgbase, user, makepkg_args=""):
        pkgbase.build_status = 'BUILDING'
        pkgbase.build_output = None
        pkgbase.save()

        container_output = b""
        build_res = None
        try:
            # Use microseconds as a fake UUID for container names to
            # prevent name conflicts
            container_name = f'mkpkg_{pkgbase.name}_{datetime.now().microsecond}'
            build_command = f'--pkgname {pkgbase.name} {makepkg_args}'
            container_output = \
                Connection().containers.run(image=BUILDCONT_IMG, command=build_command,
                                            remove=False, mem_limit=settings.D_MEM_LIMIT, memswap_limit=settings.D_SWAP_LIMIT,
                                            cpu_shares=settings.D_CPU_SHARES,
                                            volumes={settings.PKGBUILDREPOS_HOST_PATH:
                                                     {'bind': '/src', 'mode': 'ro'},
                                                     get_pacmanrepo_host_path():
                                                     {'bind': settings.PACMANREPO_PATH, 'mode': 'rw'},
                                                     '/var/cache/pacman/pkg':
                                                     {'bind': '/var/cache/pacman/pkg', 'mode': 'rw'},
                                                     },
                                            name=container_name)
            pkgbase.build_status = 'SUCCESS'
            try:
                build_res = json.loads(container_output)
                built_pkgs = build_res['built_pkgs']
            except json.decoder.JSONDecodeError:
                logger.exception("Reading build_res after successful build failed:")

            if build_res and len(built_pkgs) > 0:
                key = models.GpgKey.get_most_appropriate_key(user)
                if key:
                    try:
                        for pkg in built_pkgs:
                            key.sign(os.path.join(settings.PACMANREPO_PATH, pkg))
                    except gpg.errors.GpgError:
                        logger.exception("Error while signing packages:")
                with repo_lock():
                    try:
                        repo_add_output = subprocess.run([REPO_ADD_BIN, '-q', '-R', settings.PACMANDB_FILENAME]
                                                         + built_pkgs, check=True, stderr=subprocess.PIPE,
                                                         cwd=settings.PACMANREPO_PATH) \
                                                        .stderr.decode('UTF-8').strip('\n')
                        if repo_add_output:
                            logger.warning(repo_add_output)
                        if key:
                            try:
                                key.sign(os.path.join(settings.PACMANREPO_PATH, settings.PACMANDB_FILENAME))
                                key.sign(os.path.join(settings.PACMANREPO_PATH, settings.PACMAN_FILESDB_FILENAME))
                            except gpg.errors.GpgError:
                                logger.exception("Error while signing repo databases:")
                    except subprocess.CalledProcessError:
                        logger.exception("Updating the repo database failed:")
            else:
                pkgbase.build_status = 'FAILURE'

        except docker.errors.ContainerError as e:
            # TODO: Use pkgbase.build_error() func here, but how to handle buildoutput?
            pkgbase.build_status = 'FAILURE'
            container_output = e.container.logs()
            try:
                build_res = json.loads(container_output)
            except json.decoder.JSONDecodeError:
                logger.exception("Reading build_res after failed build failed:")

        finally:
            Connection().containers.get(container_name).remove()
            container_output = container_output.decode('utf-8')
            logger.debug("Raw container output:\n" + container_output)

            if build_res:
                pkgbase.build_output = build_res['build_log']
            elif settings.DEBUG:
                pkgbase.build_output = container_output

        pkgbase.build_date = timezone.now().strftime("%Y-%m-%d %H:%M:%S")
        pkgbase.save()

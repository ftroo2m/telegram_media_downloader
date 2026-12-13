"""provide upload cloud drive"""
import asyncio
import importlib
import inspect
import os
import re
from asyncio import subprocess
from typing import Callable
from zipfile import ZipFile

from loguru import logger

from utils import platform

RCLONE_STALL_TIMEOUT = 15 * 60
RCLONE_PROGRESS = re.compile(
    r"^Transferred:\s+(.+?) / (.+?),\s+(\d+)%,\s+(.*?), ETA (.+)$"
)


# pylint: disable = R0902
class CloudDriveConfig:
    """Rclone Config"""

    def __init__(
        self,
        enable_upload_file: bool = False,
        before_upload_file_zip: bool = False,
        after_upload_file_delete: bool = True,
        rclone_path: str = os.path.join(
            os.path.abspath("."), "rclone", f"rclone{platform.get_exe_ext()}"
        ),
        remote_dir: str = "",
        upload_adapter: str = "rclone",
    ):
        self.enable_upload_file = enable_upload_file
        self.before_upload_file_zip = before_upload_file_zip
        self.after_upload_file_delete = after_upload_file_delete
        self.rclone_path = rclone_path
        self.remote_dir = remote_dir
        self.upload_adapter = upload_adapter
        self.dir_cache: dict = {}  # for remote mkdir
        self.total_upload_success_file_count = 0
        self.aligo = None

    def pre_run(self):
        """pre run init aligo"""
        if self.enable_upload_file and self.upload_adapter == "aligo":
            CloudDrive.init_upload_adapter(self)


class CloudDrive:
    """rclone support"""

    @staticmethod
    def init_upload_adapter(drive_config: CloudDriveConfig):
        """Initialize the upload adapter."""
        if drive_config.upload_adapter == "aligo":
            Aligo = importlib.import_module("aligo").Aligo
            drive_config.aligo = Aligo()

    @staticmethod
    def aligo_mkdir(drive_config: CloudDriveConfig, remote_dir: str):
        """mkdir in remote by aligo"""
        if drive_config.aligo and not drive_config.aligo.get_folder_by_path(remote_dir):
            drive_config.aligo.create_folder(name=remote_dir, check_name_mode="refuse")

    @staticmethod
    def zip_file(local_file_path: str) -> str:
        """
        Zip local file
        """

        file_path_without_extension = os.path.splitext(local_file_path)[0]
        zip_file_name = file_path_without_extension + ".zip"

        with ZipFile(zip_file_name, "w") as zip_writer:
            zip_writer.write(local_file_path)

        return zip_file_name

    # pylint: disable = R0914
    @staticmethod
    async def rclone_upload_file(
        drive_config: CloudDriveConfig,
        save_path: str,
        local_file_path: str,
        progress_callback: Callable = None,
        progress_args: tuple = (),
    ) -> bool:
        """Use Rclone upload file"""
        proc = None
        try:
            remote_dir = (
                drive_config.remote_dir
                + "/"
                + os.path.dirname(local_file_path).replace(save_path, "")
                + "/"
            ).replace("\\", "/")

            loop = asyncio.get_running_loop()
            zip_file_path = ""
            file_path = local_file_path
            if drive_config.before_upload_file_zip:
                zip_file_path = await loop.run_in_executor(
                    None, CloudDrive.zip_file, local_file_path
                )
                file_path = zip_file_path

            proc = await asyncio.create_subprocess_exec(
                drive_config.rclone_path,
                "copy",
                "--ignore-existing",
                "--error-on-no-transfer",
                "--stats",
                "5s",
                "--stats-log-level",
                "NOTICE",
                "--",
                file_path,
                remote_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            deadline = loop.time() + RCLONE_STALL_TIMEOUT
            last_transferred = "0 B"
            if proc.stdout is not None:
                while True:
                    output = await asyncio.wait_for(
                        proc.stdout.readline(), timeout=deadline - loop.time()
                    )
                    if not output:
                        break

                    line = output.decode(errors="replace").rstrip()
                    print(line)
                    progress = RCLONE_PROGRESS.match(line)
                    if progress:
                        transferred = progress.group(1)
                        if transferred != last_transferred:
                            last_transferred = transferred
                            deadline = loop.time() + RCLONE_STALL_TIMEOUT
                        if progress_callback:
                            result = progress_callback(
                                *progress.groups(), *progress_args
                            )
                            if inspect.isawaitable(result):
                                await asyncio.wait_for(
                                    result, timeout=deadline - loop.time()
                                )

            exit_code = await asyncio.wait_for(
                proc.wait(), timeout=deadline - loop.time()
            )
            if exit_code == 9:
                logger.info(f"rclone skipped existing file {local_file_path}")
                return False
            if exit_code != 0:
                logger.error(
                    f"rclone upload failed for {local_file_path} (exit {exit_code})"
                )
                return False

            if drive_config.after_upload_file_delete:
                os.remove(local_file_path)
            if zip_file_path:
                os.remove(zip_file_path)
            drive_config.total_upload_success_file_count += 1
            logger.info(f"upload file {local_file_path} success")
            return True
        except asyncio.TimeoutError:
            logger.error(
                f"rclone upload stalled for {RCLONE_STALL_TIMEOUT}s: {local_file_path}"
            )
            return False
        except Exception as e:
            logger.error(f"{e.__class__} {e}")
            return False
        finally:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.communicate()

    @staticmethod
    def aligo_upload_file(
        drive_config: CloudDriveConfig, save_path: str, local_file_path: str
    ):
        """aliyun upload file"""
        upload_status: bool = False
        if not drive_config.aligo:
            logger.warning("please config aligo! see README.md")
            return False

        try:
            remote_dir = (
                drive_config.remote_dir
                + "/"
                + os.path.dirname(local_file_path).replace(save_path, "")
                + "/"
            ).replace("\\", "/")

            if not drive_config.dir_cache.get(remote_dir):
                CloudDrive.aligo_mkdir(drive_config, remote_dir)
                aligo_dir = drive_config.aligo.get_folder_by_path(remote_dir)
                if aligo_dir:
                    drive_config.dir_cache[remote_dir] = aligo_dir.file_id

            zip_file_path: str = ""
            file_paths = []
            if drive_config.before_upload_file_zip:
                zip_file_path = CloudDrive.zip_file(local_file_path)
                file_paths.append(zip_file_path)
            else:
                file_paths.append(local_file_path)

            res = drive_config.aligo.upload_files(
                file_paths=file_paths,
                parent_file_id=drive_config.dir_cache[remote_dir],
                check_name_mode="refuse",
            )

            if len(res) > 0:
                drive_config.total_upload_success_file_count += len(res)
                if drive_config.after_upload_file_delete:
                    os.remove(local_file_path)

                if drive_config.before_upload_file_zip:
                    os.remove(zip_file_path)

                upload_status = True

        except Exception as e:
            logger.error(f"{e.__class__} {e}")
            return False

        return upload_status

    @staticmethod
    async def upload_file(
        drive_config: CloudDriveConfig, save_path: str, local_file_path: str
    ) -> bool:
        """Upload file
        Parameters
        ----------
        drive_config: CloudDriveConfig
            see @CloudDriveConfig

        save_path: str
            Local file save path config

        local_file_path: str
            Local file path

        Returns
        -------
        bool
            True or False
        """
        if not drive_config.enable_upload_file:
            return False

        ret: bool = False
        if drive_config.upload_adapter == "rclone":
            ret = await CloudDrive.rclone_upload_file(
                drive_config, save_path, local_file_path
            )
        elif drive_config.upload_adapter == "aligo":
            ret = CloudDrive.aligo_upload_file(drive_config, save_path, local_file_path)

        return ret

# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

"""Paramiko-based SSH/SFTP transport with streaming output, sudo wrapping, and LF normalization."""

from __future__ import annotations

import posixpath
import shlex
import stat
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import paramiko

from wizard.config import SSHConfig
from wizard.i18n import Translator

_SKIP_DIR_NAMES = frozenset({"__pycache__", ".git", ".venv", "venv", ".pytest_cache"})
_SKIP_FILE_SUFFIXES = frozenset({".log", ".pyc", ".pyo", ".pyd"})
_TEXT_SUFFIXES = frozenset(
    {
        ".sh",
        ".tpl",
        ".yml",
        ".yaml",
        ".json",
        ".py",
        ".txt",
        ".conf",
        ".cfg",
        ".md",
        ".service",
        ".example",
        ".snippet",
    }
)
_TEXT_EXACT_NAMES = frozenset({".env.example", ".gitkeep", "requirements.txt"})
_REMOTE_PATH_ENV = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


class SSHClientError(RuntimeError):
    """Raised when SSH connection, authentication, sudo, SFTP, or command execution fails."""


class SSHAuthError(SSHClientError):
    """Raised when SSH password, private key, or key passphrase authentication fails."""

    def __init__(self, message: str, host: str = "") -> None:
        super().__init__(message)
        self.host = host


@dataclass(slots=True)
class CommandResult:
    """Captured result from an executed remote command."""

    command: str
    exit_code: int
    stdout: str
    stderr: str


def should_skip_upload(rel_path: Path) -> bool:
    """Return True if a relative file path must be excluded from SFTP directory uploads."""
    parts = rel_path.parts
    if any(part in _SKIP_DIR_NAMES for part in parts):
        return True

    posix_rel = rel_path.as_posix()
    if posix_rel.startswith("deploy/rendered/") or "/deploy/rendered/" in posix_rel:
        return True

    name = rel_path.name
    if name == ".env":
        return True
    if rel_path.suffix.lower() in _SKIP_FILE_SUFFIXES:
        return True

    if name.lower().endswith(".json"):
        for idx in range(len(parts) - 2):
            if parts[idx] == "targets" and parts[idx + 1] in {"nodes", "projects"}:
                return True

    return False


def is_text_upload_file(path: Path) -> bool:
    """Return True when file content should have CRLF normalized to LF."""
    return path.name in _TEXT_EXACT_NAMES or path.suffix.lower() in _TEXT_SUFFIXES


def normalize_upload_bytes(raw: bytes, filename: str) -> bytes:
    """Normalize CRLF line endings to LF and strip UTF-8 BOM for text/script files."""
    text = raw.decode("utf-8-sig") if raw.startswith(b"\xef\xbb\xbf") else raw.decode("utf-8")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if filename.endswith(".sh") and text.startswith("\ufeff"):
        text = text.lstrip("\ufeff")
    return text.encode("utf-8")


def collect_upload_files(local_dir: Path) -> list[tuple[Path, str, bool, int]]:
    """Collect uploadable files under local_dir as (path, rel_posix, normalize_lf, mode)."""
    items: list[tuple[Path, str, bool, int]] = []
    for path in sorted(local_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(local_dir)
        if should_skip_upload(rel):
            continue
        mode = 0o755 if path.suffix.lower() == ".sh" else 0o644
        items.append((path, rel.as_posix(), is_text_upload_file(path), mode))
    return items


def _load_private_key(
    key_path: Path,
    passphrase: str,
    tr: Translator,
    host: str = "",
) -> paramiko.PKey:
    """Load an Ed25519, RSA, or ECDSA private key with optional passphrase."""
    secret = passphrase or None
    key_classes: tuple[type[paramiko.PKey], ...] = (
        paramiko.Ed25519Key,
        paramiko.RSAKey,
        paramiko.ECDSAKey,
    )
    last_exc: Exception | None = None
    for cls in key_classes:
        try:
            return cls.from_private_key_file(str(key_path), password=secret)
        except paramiko.PasswordRequiredException as exc:
            raise SSHAuthError(
                tr.t("wizard_ssh_bad_passphrase", path=str(key_path)),
                host=host,
            ) from exc
        except paramiko.SSHException as exc:
            last_exc = exc
            continue
        except OSError as exc:
            raise SSHClientError(
                tr.t("wizard_ssh_key_load_failed", path=str(key_path), error=str(exc))
            ) from exc

    msg = str(last_exc or "")
    if "password" in msg.lower() or "passphrase" in msg.lower() or "decrypt" in msg.lower():
        raise SSHAuthError(
            tr.t("wizard_ssh_bad_passphrase", path=str(key_path)),
            host=host,
        )
    raise SSHAuthError(
        tr.t("wizard_ssh_key_load_failed", path=str(key_path), error=msg),
        host=host,
    )


class SSHClientWrapper:
    """Managed SSH + SFTP connection with automatic uid check and sudo wrapping."""

    def __init__(
        self,
        config: SSHConfig,
        tr: Translator,
        log_fn: Callable[[str], None] | None = None,
        connect_timeout: float = 15.0,
    ) -> None:
        self.config = config
        self.tr = tr
        self._log_fn = log_fn
        self.connect_timeout = connect_timeout
        self._client: paramiko.SSHClient | None = None
        self._sftp: paramiko.SFTPClient | None = None
        self.uid: int = -1
        self.is_root: bool = False
        self.sudo_passwordless: bool = False

    def __enter__(self) -> SSHClientWrapper:
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _log(self, msg: str) -> None:
        if self._log_fn is not None:
            self._log_fn(msg)

    def connect(self) -> None:
        """Open SSH session, verify id -u, and probe passwordless sudo if non-root."""
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        pkey: paramiko.PKey | None = None
        if self.config.key_path:
            key_file = Path(self.config.key_path).expanduser()
            pkey = _load_private_key(
                key_file,
                self.config.key_passphrase,
                self.tr,
                host=self.config.host,
            )

        self._log(
            self.tr.t(
                "wizard_ssh_connecting",
                user=self.config.user,
                host=self.config.host,
                port=self.config.port,
            )
        )
        try:
            client.connect(
                hostname=self.config.host,
                port=self.config.port,
                username=self.config.user,
                password=self.config.password or None,
                pkey=pkey,
                timeout=self.connect_timeout,
                auth_timeout=self.connect_timeout,
                banner_timeout=self.connect_timeout,
                allow_agent=False,
                look_for_keys=False,
            )
        except paramiko.AuthenticationException as exc:
            client.close()
            raise SSHAuthError(
                self.tr.t(
                    "wizard_ssh_auth_failed",
                    host=self.config.host,
                    port=self.config.port,
                ),
                host=self.config.host,
            ) from exc
        except (paramiko.SSHException, OSError) as exc:
            client.close()
            raise SSHClientError(
                self.tr.t(
                    "wizard_ssh_connect_failed",
                    host=self.config.host,
                    port=self.config.port,
                    error=str(exc),
                )
            ) from exc

        self._client = client

        uid_res = self.run_stream("id -u", sudo=False, check=True)
        try:
            self.uid = int(uid_res.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError) as exc:
            raise SSHClientError(
                self.tr.t("wizard_ssh_command_failed", code=uid_res.exit_code, cmd="id -u")
            ) from exc

        self.is_root = self.uid == 0
        if self.is_root:
            self._log(self.tr.t("wizard_ssh_connected_root"))
        else:
            probe = self.run_stream("sudo -n true", sudo=False, check=False)
            self.sudo_passwordless = probe.exit_code == 0
            self._log(self.tr.t("wizard_ssh_connected_sudo", uid=self.uid))

    def close(self) -> None:
        """Close open SFTP and SSH channels cleanly."""
        if self._sftp is not None:
            try:
                self._sftp.close()
            except OSError:
                pass
            self._sftp = None
        if self._client is not None:
            try:
                self._client.close()
            except OSError:
                pass
            self._client = None

    @property
    def sftp(self) -> paramiko.SFTPClient:
        """Lazily open and return the SFTP client."""
        if self._client is None:
            raise SSHClientError("SSH client is not connected")
        if self._sftp is None:
            self._sftp = self._client.open_sftp()
        return self._sftp

    def _prepare_command(self, command: str, sudo: bool) -> tuple[str, str | None]:
        """Wrap command in sudo when sudo=True and current user is non-root."""
        if not sudo or self.is_root:
            return f"PATH={_REMOTE_PATH_ENV}:$PATH; {command}", None

        wrapped = f"env PATH={shlex.quote(_REMOTE_PATH_ENV)} bash -c {shlex.quote(command)}"
        if self.sudo_passwordless:
            return f"sudo -n {wrapped}", None

        if not self.config.sudo_password:
            raise SSHClientError(
                self.tr.t("wizard_ssh_sudo_password_required", user=self.config.user)
            )

        prompt_marker = f"__VHUB_SUDO_{uuid.uuid4().hex}__:"
        return f"sudo -S -p {shlex.quote(prompt_marker)} {wrapped}", prompt_marker

    def run_stream(
        self,
        command: str,
        on_line: Callable[[str], None] | None = None,
        sudo: bool = False,
        check: bool = False,
        timeout: float | None = None,
        log_label: str | None = None,
    ) -> CommandResult:
        """Execute a remote command and stream stdout/stderr lines in real time."""
        if self._client is None:
            raise SSHClientError("SSH client is not connected")

        remote_cmd, sudo_prompt = self._prepare_command(command, sudo=sudo)
        self._log(f"[CMD]{' (sudo)' if (sudo and not self.is_root) else ''} {log_label or command}")

        transport = self._client.get_transport()
        if transport is None or not transport.is_active():
            raise SSHClientError(
                self.tr.t(
                    "wizard_ssh_connect_failed",
                    host=self.config.host,
                    port=self.config.port,
                    error="transport closed",
                )
            )

        channel = transport.open_session()
        channel.exec_command(remote_cmd)

        stdout_chunks: list[str] = []
        stderr_chunks: list[str] = []
        stdout_buf = ""
        stderr_buf = ""
        sudo_sent_count = 0
        start = time.monotonic()

        def emit_complete_lines(buf: str, collector: list[str]) -> str:
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                collector.append(line + "\n")
                if on_line is not None:
                    on_line(line)
            return buf

        try:
            while True:
                did_work = False

                while channel.recv_ready():
                    chunk = channel.recv(4096).decode("utf-8", errors="replace")
                    if chunk:
                        stdout_buf += chunk
                        stdout_buf = emit_complete_lines(stdout_buf, stdout_chunks)
                        did_work = True

                while channel.recv_stderr_ready():
                    chunk = channel.recv_stderr(4096).decode("utf-8", errors="replace")
                    if chunk:
                        stderr_buf += chunk
                        if sudo_prompt and sudo_prompt in stderr_buf:
                            stderr_buf = stderr_buf.replace(sudo_prompt, "")
                            sudo_sent_count += 1
                            if sudo_sent_count > 1:
                                channel.close()
                                raise SSHClientError(
                                    self.tr.t("wizard_ssh_sudo_auth_failed", user=self.config.user)
                                )
                            channel.sendall(self.config.sudo_password + "\n")
                        if not sudo_prompt or not any(
                            sudo_prompt.startswith(stderr_buf[-k:])
                            for k in range(1, min(len(sudo_prompt), len(stderr_buf)) + 1)
                        ):
                            stderr_buf = emit_complete_lines(stderr_buf, stderr_chunks)
                        did_work = True

                if (
                    channel.exit_status_ready()
                    and not channel.recv_ready()
                    and not channel.recv_stderr_ready()
                ):
                    break

                if timeout is not None and (time.monotonic() - start) > timeout:
                    channel.close()
                    raise SSHClientError(self.tr.t("wizard_ssh_timeout"))

                if not did_work:
                    time.sleep(0.03)

            if stdout_buf:
                stdout_chunks.append(stdout_buf)
                if on_line is not None:
                    on_line(stdout_buf)

            if stderr_buf:
                if sudo_prompt:
                    stderr_buf = stderr_buf.replace(sudo_prompt, "")
                if stderr_buf:
                    stderr_chunks.append(stderr_buf)
                    if on_line is not None:
                        on_line(stderr_buf)

            exit_code = channel.recv_exit_status()
        finally:
            channel.close()

        stdout_text = "".join(stdout_chunks)
        stderr_text = "".join(stderr_chunks)
        if sudo_prompt and exit_code != 0 and (
            "incorrect password" in stderr_text.lower() or "sorry, try again" in stderr_text.lower()
        ):
            raise SSHClientError(self.tr.t("wizard_ssh_sudo_auth_failed", user=self.config.user))

        if check and exit_code != 0:
            raise SSHClientError(
                self.tr.t(
                    "wizard_ssh_command_failed",
                    code=exit_code,
                    cmd=log_label or command,
                )
            )

        return CommandResult(
            command=command,
            exit_code=exit_code,
            stdout=stdout_text,
            stderr=stderr_text,
        )

    def _sftp_mkdir_p(self, remote_dir: str, mode: int = 0o755) -> None:
        """Create remote directories recursively via SFTP."""
        parts = [p for p in remote_dir.split("/") if p]
        current = "/" if remote_dir.startswith("/") else ""
        for part in parts:
            current = posixpath.join(current, part) if current else part
            try:
                st = self.sftp.stat(current)
                if not stat.S_ISDIR(st.st_mode or 0):
                    raise SSHClientError(f"Remote path is not a directory: {current}")
            except FileNotFoundError:
                self.sftp.mkdir(current, mode=mode)

    def remote_exists(self, remote_path: str, sudo: bool = False) -> bool:
        """Return True if remote_path exists on the target server."""
        try:
            self.sftp.stat(remote_path)
            return True
        except FileNotFoundError:
            if not sudo or self.is_root:
                return False
        except PermissionError:
            if not sudo:
                return False
        res = self.run_stream(f"test -e {shlex.quote(remote_path)}", sudo=sudo, check=False)
        return res.exit_code == 0

    def read_remote_file(self, remote_path: str, sudo: bool = False) -> str | None:
        """Read UTF-8 text from remote_path; falls back to sudo cat on PermissionError."""
        try:
            with self.sftp.open(remote_path, "r") as rf:
                data = rf.read()
            if isinstance(data, bytes):
                return data.decode("utf-8", errors="replace")
            return str(data)
        except FileNotFoundError:
            return None
        except PermissionError:
            if not sudo or self.is_root:
                return None
            res = self.run_stream(f"cat {shlex.quote(remote_path)}", sudo=True, check=False)
            return res.stdout if res.exit_code == 0 else None

    def write_remote_file(
        self,
        remote_path: str,
        content: str,
        mode: int = 0o644,
        sudo: bool = False,
    ) -> None:
        """Write UTF-8 content to remote_path with requested permissions."""
        payload = content.replace("\r\n", "\n").encode("utf-8")
        if self.is_root or not sudo:
            parent = posixpath.dirname(remote_path)
            if parent:
                self._sftp_mkdir_p(parent)
            with self.sftp.open(remote_path, "wb") as wf:
                wf.write(payload)
            self.sftp.chmod(remote_path, mode)
            return

        stage_path = f"/tmp/.vhub_stage_{uuid.uuid4().hex}"
        try:
            with self.sftp.open(stage_path, "wb") as wf:
                wf.write(payload)
            self.sftp.chmod(stage_path, 0o600)
            mode_octal = format(mode, "04o")
            self.run_stream(
                f"install -D -m {mode_octal} {shlex.quote(stage_path)} {shlex.quote(remote_path)}",
                sudo=True,
                check=True,
                log_label=f"install -m {mode_octal} -> {remote_path}",
            )
        finally:
            try:
                self.sftp.remove(stage_path)
            except OSError:
                pass

    def upload_file(
        self,
        local_path: Path,
        remote_path: str,
        mode: int = 0o644,
        normalize_lf: bool = True,
        sudo: bool = False,
    ) -> None:
        """Upload a single local file to remote_path with optional LF normalization."""
        raw = local_path.read_bytes()
        data = normalize_upload_bytes(raw, local_path.name) if normalize_lf else raw
        if self.is_root or not sudo:
            parent = posixpath.dirname(remote_path)
            if parent:
                self._sftp_mkdir_p(parent)
            with self.sftp.open(remote_path, "wb") as wf:
                wf.write(data)
            self.sftp.chmod(remote_path, mode)
            return

        stage_path = f"/tmp/.vhub_stage_{uuid.uuid4().hex}"
        try:
            with self.sftp.open(stage_path, "wb") as wf:
                wf.write(data)
            self.sftp.chmod(stage_path, 0o600)
            mode_octal = format(mode, "04o")
            self.run_stream(
                f"install -D -m {mode_octal} {shlex.quote(stage_path)} {shlex.quote(remote_path)}",
                sudo=True,
                check=True,
                log_label=f"install -m {mode_octal} -> {remote_path}",
            )
        finally:
            try:
                self.sftp.remove(stage_path)
            except OSError:
                pass

    def upload_directory(
        self,
        local_dir: Path,
        remote_dir: str,
        on_line: Callable[[str], None] | None = None,
        sudo: bool = False,
    ) -> int:
        """Recursively upload local_dir over SFTP while skipping caches, logs, and secrets."""
        files = collect_upload_files(local_dir)
        msg = self.tr.t(
            "wizard_sftp_uploading",
            src=str(local_dir),
            dst=remote_dir,
            count=len(files),
        )
        self._log(msg)
        if on_line is not None:
            on_line(msg)

        direct_target = remote_dir
        stage_dir: str | None = None
        if sudo and not self.is_root:
            stage_dir = f"/tmp/.vhub_stage_{uuid.uuid4().hex}"
            direct_target = stage_dir

        try:
            self._sftp_mkdir_p(direct_target)
            created_dirs: set[str] = {direct_target}

            for local_file, rel_posix, normalize_lf, mode in files:
                remote_file = posixpath.join(direct_target, rel_posix)
                remote_parent = posixpath.dirname(remote_file)
                if remote_parent not in created_dirs:
                    self._sftp_mkdir_p(remote_parent)
                    created_dirs.add(remote_parent)

                raw = local_file.read_bytes()
                data = normalize_upload_bytes(raw, local_file.name) if normalize_lf else raw
                with self.sftp.open(remote_file, "wb") as wf:
                    wf.write(data)
                self.sftp.chmod(remote_file, mode)
                if on_line is not None:
                    on_line(self.tr.t("wizard_sftp_file_progress", rel_path=rel_posix))

            if stage_dir is not None:
                self.run_stream(
                    f"mkdir -p {shlex.quote(remote_dir)} && cp -a {shlex.quote(stage_dir)}/. {shlex.quote(remote_dir)}/",
                    sudo=True,
                    check=True,
                    on_line=on_line,
                    log_label=f"cp -a -> {remote_dir}",
                )
        finally:
            if stage_dir is not None:
                self.run_stream(
                    f"rm -rf {shlex.quote(stage_dir)}",
                    sudo=False,
                    check=False,
                    log_label=f"cleanup {stage_dir}",
                )

        return len(files)

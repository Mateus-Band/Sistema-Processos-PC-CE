from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


def carregar_env(env_path: Path | None = None) -> bool:
    """Carrega variáveis do arquivo .env local sem sobrescrever o ambiente já definido."""
    alvo = env_path if env_path is not None else Path.cwd() / ".env"
    if not alvo.is_file():
        return False
    return bool(load_dotenv(dotenv_path=alvo, override=False))


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "sim", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Configurações da aplicação carregadas via variáveis de ambiente."""

    data_dir: Path
    host: str = "0.0.0.0"
    port: int = 3000
    admin_username: str = "chefe"
    admin_initial_password: str = "trocar123"
    admin_nome_completo: str = "Chefe de Gabinete"
    session_ttl_hours: int = 12
    max_upload_mb: int = 50
    max_batch_upload_mb: int = 200
    max_batch_files: int = 50
    cookie_secure: bool = False
    login_max_attempts: int = 5
    login_window_seconds: int = 900
    login_lockout_seconds: int = 300
    force_password_change_first_login: bool = True
    ssl_certfile: str = ""
    ssl_keyfile: str = ""
    hsts_max_age: int = 31536000
    smtp_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_tls: bool = True
    alert_check_interval_seconds: int = 60

    @property
    def db_path(self) -> Path:
        return self.data_dir / "sistema.db"

    @property
    def pdfs_dir(self) -> Path:
        return self.data_dir / "pdfs"

    @property
    def concluidos_dir(self) -> Path:
        return self.data_dir / "concluidos"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def pendentes_dir(self) -> Path:
        return self.data_dir / "pendentes"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def max_batch_upload_bytes(self) -> int:
        return self.max_batch_upload_mb * 1024 * 1024

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.pdfs_dir.mkdir(parents=True, exist_ok=True)
        self.concluidos_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        self.pendentes_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls) -> Settings:
        data_dir = Path(os.getenv("SISTEMA_DATA_DIR", "./data")).resolve()
        return cls(
            data_dir=data_dir,
            host=os.getenv("SISTEMA_HOST", "0.0.0.0"),
            port=int(os.getenv("SISTEMA_PORT", "3000")),
            admin_username=os.getenv("ADMIN_USERNAME", "chefe"),
            admin_initial_password=os.getenv("ADMIN_INITIAL_PASSWORD", "trocar123"),
            admin_nome_completo=os.getenv("ADMIN_NOME_COMPLETO", "Chefe de Gabinete"),
            session_ttl_hours=int(os.getenv("SESSION_TTL_HOURS", "12")),
            max_upload_mb=int(os.getenv("MAX_UPLOAD_MB", "50")),
            max_batch_upload_mb=int(os.getenv("MAX_BATCH_UPLOAD_MB", "200")),
            max_batch_files=int(os.getenv("MAX_BATCH_FILES", "50")),
            cookie_secure=_env_bool("SESSION_COOKIE_SECURE", False),
            login_max_attempts=int(os.getenv("LOGIN_MAX_ATTEMPTS", "5")),
            login_window_seconds=int(os.getenv("LOGIN_WINDOW_SECONDS", "900")),
            login_lockout_seconds=int(os.getenv("LOGIN_LOCKOUT_SECONDS", "300")),
            force_password_change_first_login=_env_bool("FORCE_PASSWORD_CHANGE_FIRST_LOGIN", True),
            ssl_certfile=os.getenv("SSL_CERTFILE", "").strip(),
            ssl_keyfile=os.getenv("SSL_KEYFILE", "").strip(),
            hsts_max_age=int(os.getenv("HSTS_MAX_AGE", "31536000")),
            smtp_enabled=_env_bool("SMTP_ENABLED", False),
            smtp_host=os.getenv("SMTP_HOST", ""),
            smtp_port=int(os.getenv("SMTP_PORT", "587")),
            smtp_user=os.getenv("SMTP_USER", ""),
            smtp_password=os.getenv("SMTP_PASSWORD", ""),
            smtp_from=os.getenv("SMTP_FROM", ""),
            smtp_tls=_env_bool("SMTP_TLS", True),
            alert_check_interval_seconds=int(os.getenv("ALERT_CHECK_INTERVAL_SECONDS", "60")),
        )

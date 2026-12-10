from __future__ import annotations

import argparse
import sys
from pathlib import Path

import uvicorn

from sistema_policia.config import Settings, carregar_env
from sistema_policia.db import criar_backup_seguro
from sistema_policia.web.app import create_app


def main(argv: list[str] | None = None) -> None:
    """Ponto de entrada CLI: 'serve' (padrão) ou 'backup'."""
    parser = argparse.ArgumentParser(
        prog="sistema-policia",
        description="Catalogador e distribuidor interno de processos do Suite (PCCE/GABDG)",
    )
    sub = parser.add_subparsers(dest="comando")
    sub.add_parser("serve", help="Inicia o servidor web local")
    sub.add_parser("backup", help="Gera backup consistente do banco e dos PDFs em tar.gz")

    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    carregar_env()
    settings = Settings.from_env()

    if args.comando == "backup":
        destino = criar_backup_seguro(settings)
        print(f"Backup gerado com sucesso: {destino}")
        return

    uvicorn_kwargs: dict[str, object] = {
        "host": settings.host,
        "port": settings.port,
        "log_level": "info",
    }
    if settings.ssl_certfile or settings.ssl_keyfile:
        if not (settings.ssl_certfile and settings.ssl_keyfile):
            raise ValueError("Configure tanto SSL_CERTFILE quanto SSL_KEYFILE para habilitar HTTPS.")
        cert_path = Path(settings.ssl_certfile)
        key_path = Path(settings.ssl_keyfile)
        if not cert_path.is_file():
            raise FileNotFoundError(f"Certificado SSL não encontrado: {cert_path}")
        if not key_path.is_file():
            raise FileNotFoundError(f"Chave privada SSL não encontrada: {key_path}")
        uvicorn_kwargs["ssl_certfile"] = str(cert_path)
        uvicorn_kwargs["ssl_keyfile"] = str(key_path)

    app = create_app(settings)
    uvicorn.run(app, **uvicorn_kwargs)

#!/usr/bin/env python3
"""Generate local CDNTV PVR files using the configured account."""
import argparse
import shutil
import sys
import tempfile
from pathlib import Path

from smoke_api import load_credentials
from resources.lib import providers, pvr_export
from resources.lib.cdntv_api import CdntvClient


def main(argv=None):
    parser = argparse.ArgumentParser(description="Gerar a lista de canais e o guia CDNTV para o Kodi.")
    parser.add_argument("--host", required=True, help="Servidor CDNTV")
    parser.add_argument("--out", required=True, type=Path, help="Pasta de saída")
    parser.add_argument("--days", type=int, choices=range(1, 8), default=3, help="Dias de programação")
    parser.add_argument("--http", action="store_true", help="Usar HTTP (envia a senha sem criptografia)")
    args = parser.parse_args(argv)
    try:
        host = providers.normalize_host(args.host)
        username, password = load_credentials()
        directory = tempfile.mkdtemp(prefix="cdntv-pvr-")
        try:
            import requests

            with requests.Session() as http:
                client = CdntvClient(username, password, base_url=providers.base_url(host, args.http),
                                     state_path=Path(directory) / "session.json", http=http,
                                     allow_http=args.http)
                stats = pvr_export.refresh(client, args.out, host, days=args.days)
        finally:
            shutil.rmtree(directory)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        # HTTP and parsing exceptions can include request details.
        print("Falha ao gerar arquivos PVR ({}).".format(type(exc).__name__), file=sys.stderr)
        return 1
    print(stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())

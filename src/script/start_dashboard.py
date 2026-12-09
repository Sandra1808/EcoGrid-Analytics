#!/usr/bin/env python3
"""Sirve el frontend EcoGrid con la librería estándar de Python."""

import argparse
import errno
import sys
import webbrowser
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "127.0.0.1"
PORT = 5500
URL = f"http://localhost:{PORT}/index.html"


def find_dashboard_dir():
    """Encuentra src/dashboard sin depender del directorio de ejecución."""
    script_dir = Path(__file__).resolve().parent

    for candidate in [script_dir] + list(script_dir.parents):
        dashboard_dir = candidate / "src" / "dashboard"
        if (dashboard_dir / "index.html").is_file():
            return dashboard_dir

    return None


def main():
    parser = argparse.ArgumentParser(
        description="Arranca el frontend del dashboard EcoGrid."
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="No abrir el navegador (útil al invocarlo desde un orquestador).",
    )
    args = parser.parse_args()

    dashboard_dir = find_dashboard_dir()
    if dashboard_dir is None:
        print(
            "Error: no se encontró src/dashboard/index.html. "
            "Coloca este script en la raíz del proyecto o en una de sus subcarpetas.",
            file=sys.stderr,
        )
        return 1

    handler = partial(
        SimpleHTTPRequestHandler,
        directory=str(dashboard_dir),
    )

    try:
        server = ThreadingHTTPServer((HOST, PORT), handler)
    except OSError as error:
        if (
            error.errno == errno.EADDRINUSE
            or getattr(error, "winerror", None) == 10048
        ):
            print(
                f"Error: el puerto {PORT} ya está ocupado. "
                "Cierra el proceso que lo usa e inténtalo de nuevo.",
                file=sys.stderr,
            )
            return 1
        raise

    print(f"Dashboard disponible en {URL} (archivos: {dashboard_dir})")

    if not args.no_browser:
        try:
            opened = webbrowser.open(URL)
        except webbrowser.Error as error:
            print(f"Aviso: no se pudo abrir el navegador: {error}", file=sys.stderr)
        else:
            if not opened:
                print(
                    "Aviso: no se pudo abrir el navegador automáticamente.",
                    file=sys.stderr,
                )

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nCerrando el servidor del dashboard...")
    finally:
        server.server_close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
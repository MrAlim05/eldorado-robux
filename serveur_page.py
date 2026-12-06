"""Sert la page graphique sur http://localhost:8765 (lancé à l'ouverture de session).

pythonw n'a pas de console : les journaux de http.server sont coupés,
sinon chaque requête plante en écrivant sur un stderr inexistant.
"""

import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DOSSIER = Path(__file__).resolve().parent / "docs"
PORT = 8765


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")  # data.js toujours frais
        super().end_headers()


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), functools.partial(Handler, directory=str(DOSSIER))).serve_forever()

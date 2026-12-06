"""Suivi du prix unitaire des Robux sur Eldorado.

Un passage = un relevé :
  1. lit toutes les offres actives via l'API publique d'Eldorado ;
  2. ajoute une ligne à historique.csv (prix le plus bas + contexte) ;
  3. envoie une alerte Discord si le prix est proche du prix cible ;
  4. régénère docs/data.js pour la page graphique.

Usage :
  python monitor.py                 relevé normal (lancé par le Planificateur de tâches)
  python monitor.py --test-discord  envoie un message de test sur le webhook
  python monitor.py --annonce       envoie le message avec le lien du site (à épingler)
"""

from __future__ import annotations

import csv
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

DOSSIER = Path(__file__).resolve().parent
CONFIG = DOSSIER / "config.json"
CONFIG_LOCAL = DOSSIER / "config.local.json"  # secrets locaux, jamais publiés
CSV_PATH = DOSSIER / "historique.csv"
ETAT_PATH = DOSSIER / "etat.json"
LOG_PATH = DOSSIER / "monitor.log"
DATA_JS = DOSSIER / "docs" / "data.js"

API = "https://www.eldorado.gg/api/predefinedOffers/{id}/offers?pageIndex={page}&pageSize=150&useNewCurrencyScores=true"
UA_NAVIGATEUR = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)

COLONNES = [
    "horodatage", "prix_min", "devise", "prix_min_usd", "vendeur", "note_pct",
    "avis", "qte_min", "stock", "delai", "prix_2e", "mediane_top10", "nb_offres",
]

DELAIS = {
    "Minute20": "20 min", "Hour1": "1 h", "Hour2": "2 h", "Hour3": "3 h",
    "Hour5": "5 h", "Hour8": "8 h", "Hour12": "12 h", "Day1": "1 jour",
    "Day2": "2 jours", "Day3": "3 jours", "Day5": "5 jours", "Day7": "7 jours",
}


def journal(message: str) -> None:
    ligne = f"{datetime.now().astimezone().isoformat(timespec='seconds')} {message}\n"
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(ligne)
    print(ligne, end="")


def lire_json(chemin: Path, defaut: dict) -> dict:
    try:
        return json.loads(chemin.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return defaut


def http_json(url: str, tentatives: int = 3) -> dict:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA_NAVIGATEUR,
        "Accept": "application/json",
        "Accept-Language": "fr-FR,fr;q=0.9",
        # sans ce cookie, Eldorado choisit la devise selon le pays du serveur (USD sur GitHub)
        "Cookie": "eldoradogg_currencyPreference=EUR; eldoradogg_locale=fr-FR",
    })
    for essai in range(1, tentatives + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            if essai == tentatives:
                raise
            journal(f"essai {essai} échoué ({e}), nouvel essai")
            time.sleep(5 * essai)
    raise RuntimeError("inaccessible")


def lire_offres(offre_id: str) -> list[dict]:
    offres, page, pages = [], 1, 1
    while page <= pages:
        data = http_json(API.format(id=offre_id, page=page))
        pages = data.get("totalPages", 1)
        offres.extend(data.get("results", []))
        page += 1
    return offres


def prix_effectif(offre: dict) -> float:
    remise = offre.get("pricePerUnitWithDiscount")
    return (remise or offre["pricePerUnit"])["amount"]


def construire_releve(resultats: list[dict]) -> dict:
    actives = [r for r in resultats if r["offer"].get("offerState") == "Active"]
    if not actives:
        raise RuntimeError("aucune offre active renvoyée par l'API")
    actives.sort(key=lambda r: prix_effectif(r["offer"]))
    meilleur = actives[0]
    o, u, info = meilleur["offer"], meilleur["user"], meilleur.get("userOrderInfo") or {}
    prix = [prix_effectif(r["offer"]) for r in actives]
    usd = o.get("pricePerUnitInUSD") or {}
    return {
        "horodatage": datetime.now().astimezone().isoformat(timespec="seconds"),
        "prix_min": prix[0],
        "devise": o["pricePerUnit"]["currency"],
        "prix_min_usd": usd.get("amount", ""),
        "vendeur": u.get("username", ""),
        "note_pct": info.get("reviewScore", ""),
        "avis": info.get("ratingCount", ""),
        "qte_min": o.get("minQuantity", ""),
        "stock": o.get("quantity", ""),
        "delai": DELAIS.get(o.get("guaranteedDeliveryTime", ""), o.get("guaranteedDeliveryTime", "")),
        "prix_2e": prix[1] if len(prix) > 1 else "",
        "mediane_top10": round(statistics.median(prix[:10]), 6),
        "nb_offres": len(actives),
    }


def ecrire_csv(releve: dict) -> None:
    nouveau = not CSV_PATH.exists()
    with CSV_PATH.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLONNES)
        if nouveau:
            w.writeheader()
        w.writerow(releve)


def envoyer_discord(webhook: str, payload: dict) -> None:
    req = urllib.request.Request(
        webhook,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "EldoradoRobuxMonitor/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        if r.status >= 300:
            raise RuntimeError(f"Discord a répondu {r.status}")


def message_alerte(releve: dict, cfg: dict) -> dict:
    p = releve["prix_min"]
    return {
        "username": "Eldorado Robux",
        "content": f"Robux à **{p:.5f} {releve['devise']}/unité** sur Eldorado",
        "embeds": [{
            "title": "Prix proche de ta cible",
            "url": cfg["page_url"],
            "color": 0x00B894,
            "fields": [
                {"name": "Prix / unité", "value": f"{p:.5f} {releve['devise']}", "inline": True},
                {"name": "Cible", "value": f"{cfg['prix_cible']:.5f} ± {cfg['tolerance']:.5f}", "inline": True},
                {"name": "Prix pour 1 000 R$", "value": f"{p * 1000:.2f} {releve['devise']}", "inline": True},
                {"name": "Vendeur", "value": f"{releve['vendeur']} ({releve['note_pct']} %, {releve['avis']} avis)" if releve["avis"] else f"{releve['vendeur']} (aucun avis)", "inline": True},
                {"name": "Qté min. / stock", "value": f"{releve['qte_min']} / {releve['stock']}", "inline": True},
                {"name": "Délai garanti", "value": str(releve["delai"]), "inline": True},
                {"name": "Historique", "value": f"[Voir le graphique]({cfg.get('page_graphique', '')})", "inline": False},
            ],
            "timestamp": datetime.now().astimezone().isoformat(),
        }],
    }


def message_annonce(cfg: dict) -> dict:
    """Message à épingler : liens vers le graphique et vers les offres."""
    seuil = cfg["prix_cible"] + cfg["tolerance"]
    return {
        "username": "Eldorado Robux",
        "content": "📌 **Suivi du prix des Robux** (relevé toutes les 5 min, même PC éteint)",
        "embeds": [{
            "title": "📈 Ouvrir le graphique des prix",
            "url": cfg["page_graphique"],
            "color": 0x257DE0,
            "description": (
                f"[📈 Graphique et historique]({cfg['page_graphique']})\n"
                f"[🛒 Offres Eldorado, moins chères d'abord]({cfg['page_url']})\n\n"
                f"Alerte dans ce salon si le prix ≤ {seuil:.5f} €/unité."
            ),
        }],
    }


def gerer_alerte(releve: dict, cfg: dict) -> None:
    """Alerte à l'entrée dans la zone, si le prix baisse encore, puis un rappel par période."""
    p = releve["prix_min"]
    seuil = cfg["prix_cible"] + cfg["tolerance"]
    etat = lire_json(ETAT_PATH, {})
    if p > seuil:
        if etat.get("dans_zone"):
            ETAT_PATH.write_text(json.dumps({"dans_zone": False}), encoding="utf-8")
        return

    maintenant = datetime.now().astimezone()
    dernier = etat.get("derniere_alerte")
    rappel_du = dernier is None or maintenant - datetime.fromisoformat(dernier) >= timedelta(minutes=cfg["rappel_minutes"])
    baisse = p < etat.get("prix_alerte", float("inf")) - 1e-9
    if etat.get("dans_zone") and not (baisse or rappel_du):
        return

    if not cfg.get("discord_webhook"):
        journal(f"prix {p} dans la zone mais aucun webhook Discord configuré")
        return
    envoyer_discord(cfg["discord_webhook"], message_alerte(releve, cfg))
    ETAT_PATH.write_text(json.dumps({
        "dans_zone": True, "prix_alerte": p, "derniere_alerte": maintenant.isoformat(timespec="seconds"),
    }), encoding="utf-8")
    journal(f"alerte Discord envoyée ({p})")


def nombre(v: str):
    if v == "":
        return None
    try:
        return float(v) if any(c in v for c in ".e") else int(v)
    except ValueError:
        return v


def ecrire_data_js(cfg: dict) -> None:
    with CSV_PATH.open(encoding="utf-8") as f:
        lignes = [{k: (v if k in ("horodatage", "devise", "vendeur", "delai") else nombre(v))
                   for k, v in row.items()} for row in csv.DictReader(f)]
    contenu = {
        "genere": datetime.now().astimezone().isoformat(timespec="seconds"),
        "cible": cfg["prix_cible"],
        "tolerance": cfg["tolerance"],
        "page_url": cfg["page_url"],
        "releves": lignes,
    }
    DATA_JS.parent.mkdir(exist_ok=True)
    tmp = DATA_JS.with_suffix(".tmp")
    tmp.write_text("window.ELDORADO = " + json.dumps(contenu, ensure_ascii=False) + ";\n", encoding="utf-8")
    tmp.replace(DATA_JS)


def main() -> int:
    cfg = {**lire_json(CONFIG, {}), **lire_json(CONFIG_LOCAL, {})}
    # sur GitHub Actions, le webhook vient du secret DISCORD_WEBHOOK
    cfg["discord_webhook"] = os.environ.get("DISCORD_WEBHOOK") or cfg.get("discord_webhook", "")
    if "--test-discord" in sys.argv or "--annonce" in sys.argv:
        if not cfg.get("discord_webhook"):
            print("Renseigne discord_webhook dans config.local.json (ou la variable DISCORD_WEBHOOK).")
            return 1
        if "--annonce" in sys.argv:
            envoyer_discord(cfg["discord_webhook"], message_annonce(cfg))
            print("Message avec le lien du site envoyé.")
        else:
            envoyer_discord(cfg["discord_webhook"], {
                "username": "Eldorado Robux",
                "content": "Test : le suivi des prix Robux est bien relié à ce salon.",
            })
            print("Message de test envoyé.")
        return 0

    try:
        releve = construire_releve(lire_offres(cfg["offre_id"]))
    except Exception as e:  # réseau, API modifiée, Cloudflare...
        journal(f"ERREUR relevé : {e!r}")
        return 1
    ecrire_csv(releve)
    journal(f"relevé {releve['prix_min']} {releve['devise']} ({releve['vendeur']}, {releve['nb_offres']} offres)")
    try:
        gerer_alerte(releve, cfg)
    except Exception as e:
        journal(f"ERREUR Discord : {e!r}")
    ecrire_data_js(cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())

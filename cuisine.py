"""Cuisine : tickets confirmés et journal des appels dans SQLite.

Un appel ne peut produire qu'un seul ticket (contrainte UNIQUE sur appel_id) : un événement
reçu deux fois ou une double confirmation renvoie le ticket déjà écrit, sans doublon.

Commandes :
    python cuisine.py                 # tickets du jour
    python cuisine.py ticket 3        # détail du ticket de retrait n°3 (aujourd'hui)
    python cuisine.py appels          # derniers appels : durée, coût estimé, latence
    python cuisine.py pret 3          # marque le ticket n°3 « prêt »
    python cuisine.py reinitialiser --oui   # vide la base (avant une démo)
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

DOSSIER = Path(__file__).resolve().parent
_verrou = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    appel_id TEXT NOT NULL UNIQUE,
    jour TEXT NOT NULL,
    numero INTEGER NOT NULL,
    canal TEXT NOT NULL,
    cree_le TEXT NOT NULL,
    lignes TEXT NOT NULL,
    total INTEGER NOT NULL,
    carte TEXT,
    client TEXT,
    statut TEXT NOT NULL DEFAULT 'à préparer',
    confirmation TEXT,
    nom TEXT,
    mode TEXT,
    adresse TEXT,
    heure_prevue TEXT,
    UNIQUE(jour, numero)
);
CREATE TABLE IF NOT EXISTS appels (
    appel_id TEXT PRIMARY KEY,
    canal TEXT NOT NULL,
    debut TEXT NOT NULL,
    fin TEXT,
    statut TEXT NOT NULL,
    duree_s REAL,
    cout_usd REAL,
    usage TEXT,
    latences_ms TEXT,
    ticket_numero INTEGER,
    erreur TEXT,
    etape TEXT
);
CREATE TABLE IF NOT EXISTS reglages (
    cle TEXT PRIMARY KEY,
    valeur TEXT NOT NULL,
    modifie_le TEXT
);
CREATE TABLE IF NOT EXISTS utilisateurs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    identifiant TEXT NOT NULL UNIQUE COLLATE NOCASE,
    nom_affiche TEXT,
    role TEXT NOT NULL,
    mdp TEXT NOT NULL,
    cree_le TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    jeton TEXT PRIMARY KEY,
    utilisateur_id INTEGER NOT NULL,
    expire_le TEXT NOT NULL
);
"""
# Colonnes ajoutées après la première version : ajoutées à une base existante sans rien perdre.
COLONNES_AJOUTEES = {"tickets": ("nom", "mode", "adresse", "heure_prevue"), "appels": ("etape",),
                     "sessions": ("admin_jusqu_a",)}
_migrees: set[str] = set()


def _migrer(c: sqlite3.Connection, cle: str):
    if cle in _migrees:
        return
    for table, colonnes in COLONNES_AJOUTEES.items():
        presentes = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        for col in colonnes:
            if col not in presentes:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT")
    c.commit()
    _migrees.add(cle)


def chemin_base() -> Path:
    return Path(os.environ.get("BASE_SQLITE") or (DOSSIER / "commandes.db"))


def connexion(chemin: Path | None = None) -> sqlite3.Connection:
    cle = str(chemin or chemin_base())
    c = sqlite3.connect(cle, timeout=10)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    _migrer(c, cle)
    return c


def _ticket_dict(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["lignes"] = json.loads(d["lignes"])
    d["carte"] = json.loads(d["carte"]) if d.get("carte") else None
    return d


def enregistrer_ticket(appel_id: str, canal: str, lignes: list[dict], total: int, carte: dict | None = None,
                       client: str | None = None, confirmation: str | None = None,
                       chemin: Path | None = None, nom: str | None = None, mode: str | None = None,
                       adresse: str | None = None, heure_prevue: str | None = None) -> tuple[dict, bool]:
    """Écrit le ticket. Retourne (ticket, cree). Si l'appel a déjà un ticket, le renvoie (cree=False)."""
    if not lignes:
        raise ValueError("ticket vide")
    if total != sum(l["sous_total"] for l in lignes):
        raise ValueError("total incohérent")
    with _verrou:
        c = connexion(chemin)
        try:
            existant = c.execute("SELECT * FROM tickets WHERE appel_id=?", (appel_id,)).fetchone()
            if existant:
                return _ticket_dict(existant), False
            jour = datetime.now().strftime("%Y-%m-%d")
            with c:
                n = c.execute("SELECT COALESCE(MAX(numero),0)+1 FROM tickets WHERE jour=?", (jour,)).fetchone()[0]
                c.execute(
                    "INSERT INTO tickets(appel_id,jour,numero,canal,cree_le,lignes,total,carte,client,confirmation,"
                    "nom,mode,adresse,heure_prevue) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (appel_id, jour, n, canal, datetime.now().isoformat(timespec="seconds"),
                     json.dumps(lignes, ensure_ascii=False), total,
                     json.dumps(carte, ensure_ascii=False) if carte else None, client, confirmation,
                     nom, mode, adresse, heure_prevue))
                c.execute("UPDATE appels SET ticket_numero=? WHERE appel_id=?", (n, appel_id))
            r = c.execute("SELECT * FROM tickets WHERE appel_id=?", (appel_id,)).fetchone()
            return _ticket_dict(r), True
        finally:
            c.close()


def tickets(jour: str | None = None, limite: int = 50, chemin: Path | None = None) -> list[dict]:
    c = connexion(chemin)
    try:
        if jour:
            rows = c.execute("SELECT * FROM tickets WHERE jour=? ORDER BY id DESC LIMIT ?", (jour, limite))
        else:
            rows = c.execute("SELECT * FROM tickets ORDER BY id DESC LIMIT ?", (limite,))
        return [_ticket_dict(r) for r in rows]
    finally:
        c.close()


def ticket_par_appel(appel_id: str, chemin: Path | None = None) -> dict | None:
    c = connexion(chemin)
    try:
        r = c.execute("SELECT * FROM tickets WHERE appel_id=?", (appel_id,)).fetchone()
        return _ticket_dict(r) if r else None
    finally:
        c.close()


def changer_statut(ticket_id: int, statut: str, chemin: Path | None = None) -> bool:
    if statut not in ("à préparer", "prêt", "retiré"):
        raise ValueError("statut inconnu")
    with _verrou:
        c = connexion(chemin)
        try:
            with c:
                n = c.execute("UPDATE tickets SET statut=? WHERE id=?", (statut, ticket_id)).rowcount
            return n == 1
        finally:
            c.close()


def debut_appel(appel_id: str, canal: str, chemin: Path | None = None):
    with _verrou:
        c = connexion(chemin)
        try:
            with c:
                c.execute("INSERT OR IGNORE INTO appels(appel_id,canal,debut,statut) VALUES(?,?,?,?)",
                          (appel_id, canal, datetime.now().isoformat(timespec="seconds"), "en cours"))
        finally:
            c.close()


def maj_appel(appel_id: str, chemin: Path | None = None, **champs):
    if not champs:
        return
    autorises = {"fin", "statut", "duree_s", "cout_usd", "usage", "latences_ms", "erreur", "etape"}
    champs = {k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
              for k, v in champs.items() if k in autorises}
    with _verrou:
        c = connexion(chemin)
        try:
            with c:
                c.execute(f"UPDATE appels SET {', '.join(k + '=?' for k in champs)} WHERE appel_id=?",
                          (*champs.values(), appel_id))
        finally:
            c.close()


def appels(limite: int = 20, chemin: Path | None = None) -> list[dict]:
    c = connexion(chemin)
    try:
        out = []
        for r in c.execute("SELECT * FROM appels ORDER BY debut DESC LIMIT ?", (limite,)):
            d = dict(r)
            for k in ("usage", "latences_ms"):
                d[k] = json.loads(d[k]) if d.get(k) else None
            out.append(d)
        return out
    finally:
        c.close()


ETAPES = {
    "commande": "Commande envoyée en cuisine",
    "sans_parole": "Raccroché sans parler",
    "panier_vide": "Raccroché sans rien commander",
    "en_commande": "Abandon pendant la commande",
    "infos_client": "Abandon au nom / à l'adresse",
    "phrase_de_fin": "Raccroché pendant la phrase de fin",
    "abus": "Raccroché (insultes, hors sujet)",
    "transfert": "Passé à l'équipe",
    "erreur": "Erreur technique",
    "ferme": "Restaurant fermé (annoncé)",
    "occupe": "Lignes occupées, passé au restaurant",
    "inconnue": "Non renseigné (ancien appel)",
}


def _etape(a: dict) -> str:
    if a.get("ticket_numero"):
        return "commande"
    if a.get("statut") == "erreur":
        return "erreur"
    if a.get("etape"):
        return a["etape"]
    return {"commande confirmée": "commande", "transféré à l'équipe": "transfert"}.get(a.get("statut"), "inconnue")


def statistiques(jours: int = 1, chemin: Path | None = None, maintenant: datetime | None = None) -> dict:
    """Tableau de bord : appels, commandes, abandons, coûts et ventes sur les `jours` derniers jours."""
    maintenant = maintenant or datetime.now()
    jours = max(1, min(366, int(jours)))
    debut = (maintenant - timedelta(days=jours - 1)).strftime("%Y-%m-%d")
    c = connexion(chemin)
    try:
        ap = [dict(r) for r in c.execute("SELECT * FROM appels WHERE debut >= ? ORDER BY debut", (debut,))]
        tk = [_ticket_dict(r) for r in c.execute("SELECT * FROM tickets WHERE jour >= ? ORDER BY id", (debut,))]
    finally:
        c.close()
    en_cours = [a for a in ap if a["statut"] == "en cours" and not a.get("fin")]
    finis = [a for a in ap if a not in en_cours]
    for a in finis:
        a["etape"] = _etape(a)
    commandes = [a for a in finis if a["etape"] == "commande"]
    ca = sum(t["total"] for t in tk)
    cout = sum(a["cout_usd"] or 0 for a in ap)
    duree = [a["duree_s"] for a in finis if a.get("duree_s")]
    duree_cmd = [a["duree_s"] for a in commandes if a.get("duree_s")]
    lat = sorted(x for a in ap if a.get("latences_ms") for x in json.loads(a["latences_ms"]))
    etapes: dict[str, int] = {}
    for a in finis:
        etapes[a["etape"]] = etapes.get(a["etape"], 0) + 1
    articles: dict[str, dict] = {}
    for t in tk:
        for l in t["lignes"]:
            nom = l.get("nom") or l.get("designation") or "?"
            x = articles.setdefault(nom, {"nom": nom, "quantite": 0, "ventes": 0})
            x["quantite"] += l.get("quantite") or 0
            x["ventes"] += l.get("sous_total") or 0
    heures = [{"heure": h, "appels": 0, "commandes": 0} for h in range(24)]
    for a in ap:
        try:
            h = int(a["debut"][11:13])
        except (TypeError, ValueError):
            continue
        heures[h]["appels"] += 1
        heures[h]["commandes"] += a in commandes
    tickets_par_appel = {t["appel_id"]: t for t in tk}
    derniers = []
    for a in reversed(ap[-15:]):
        t = tickets_par_appel.get(a["appel_id"])
        derniers.append({"debut": a["debut"], "canal": a["canal"], "duree_s": a.get("duree_s"),
                         "cout_usd": a.get("cout_usd"), "etape": a.get("etape") or "en_cours",
                         "etape_libelle": ETAPES.get(a.get("etape"), "En cours"),
                         "ticket": t["numero"] if t else None, "total": t["total"] if t else None,
                         "nom": t.get("nom") if t else None, "mode": t.get("mode") if t else None})
    moyenne = lambda xs: round(sum(xs) / len(xs), 1) if xs else None  # noqa: E731
    return {
        "periode": {"jours": jours, "depuis": debut, "jusqu_a": maintenant.strftime("%Y-%m-%d")},
        "appels": len(ap), "en_cours": len(en_cours), "termines": len(finis),
        "commandes": len(commandes), "tickets": len(tk),
        "taux_commande": round(len(commandes) / len(finis), 3) if finis else None,
        "chiffre_affaires": ca, "panier_moyen": round(ca / len(tk)) if tk else None,
        "duree_moyenne_s": moyenne(duree), "duree_moyenne_commande_s": moyenne(duree_cmd),
        "cout_total_usd": round(cout, 4), "cout_par_appel_usd": round(cout / len(ap), 4) if ap else None,
        "cout_par_commande_usd": round(cout / len(commandes), 4) if commandes else None,
        "latence_mediane_ms": lat[len(lat) // 2] if lat else None,
        "canaux": {k: sum(a["canal"] == k for a in ap) for k in ("telephone", "navigateur")},
        "modes": {k: sum((t.get("mode") or "emporter") == k for t in tk) for k in ("emporter", "livraison")},
        "etapes": sorted(({"etape": k, "libelle": ETAPES.get(k, k), "nombre": n} for k, n in etapes.items()),
                         key=lambda e: -e["nombre"]),
        "articles": sorted(articles.values(), key=lambda x: (-x["quantite"], -x["ventes"]))[:10],
        "heures": heures,
        "derniers": derniers,
    }


def purger_donnees_personnelles(jours: int, chemin: Path | None = None, maintenant: datetime | None = None) -> int:
    """RGPD : efface nom, téléphone, adresse et dernière phrase du client des tickets de plus de `jours` jours.
    Les articles et montants restent (statistiques). Retourne le nombre de tickets anonymisés."""
    limite = ((maintenant or datetime.now()) - timedelta(days=max(1, int(jours)))).strftime("%Y-%m-%d")
    with _verrou:
        c = connexion(chemin)
        try:
            with c:
                return c.execute(
                    "UPDATE tickets SET nom=NULL, adresse=NULL, client=NULL, confirmation=NULL WHERE jour < ? AND "
                    "(nom IS NOT NULL OR adresse IS NOT NULL OR client IS NOT NULL OR confirmation IS NOT NULL)",
                    (limite,)).rowcount
        finally:
            c.close()


def reinitialiser(chemin: Path | None = None):
    with _verrou:
        c = connexion(chemin)
        try:
            with c:
                c.execute("DELETE FROM tickets")
                c.execute("DELETE FROM appels")
        finally:
            c.close()


# --------------------------------------------------------------------------- CLI
def _euros(c):
    return f"{c // 100},{c % 100:02d} €"


def _afficher_ticket(t):
    print(f"#{t['numero']:>3}  {t['cree_le']}  [{t['canal']}]  {t['statut']}  total {_euros(t['total'])}"
          + (f"  client {t['client']}" if t.get("client") else ""))
    for l in t["lignes"]:
        print(f"      {l['quantite']} x {l['designation']:<40} {_euros(l['sous_total']):>10}   ({l.get('sources', '')})")


def main(argv):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    cmd = argv[1] if len(argv) > 1 else "tickets"
    if cmd == "tickets":
        ts = tickets(jour=datetime.now().strftime("%Y-%m-%d"))
        if not ts:
            print("Aucun ticket aujourd'hui.")
        for t in reversed(ts):
            _afficher_ticket(t)
    elif cmd == "ticket" and len(argv) > 2:
        jour = datetime.now().strftime("%Y-%m-%d")
        for t in tickets(jour=jour, limite=1000):
            if t["numero"] == int(argv[2]):
                _afficher_ticket(t)
                return 0
        print("Ticket introuvable.")
        return 1
    elif cmd == "pret" and len(argv) > 2:
        jour = datetime.now().strftime("%Y-%m-%d")
        for t in tickets(jour=jour, limite=1000):
            if t["numero"] == int(argv[2]):
                changer_statut(t["id"], "prêt")
                print(f"Ticket {argv[2]} prêt.")
                return 0
        print("Ticket introuvable.")
        return 1
    elif cmd == "appels":
        for a in appels():
            lat = a["latences_ms"] or []
            med = sorted(lat)[len(lat) // 2] if lat else None
            print(f"{a['debut']}  {a['canal']:<11} {a['statut']:<22} {a['duree_s'] or 0:6.0f} s  "
                  f"{(a['cout_usd'] or 0):.4f} $  latence médiane {med if med is not None else '—'} ms"
                  + (f"  ticket #{a['ticket_numero']}" if a.get("ticket_numero") else "")
                  + (f"  erreur : {a['erreur']}" if a.get("erreur") else ""))
    elif cmd == "reinitialiser":
        if "--oui" not in argv:
            print("Ajoutez --oui pour confirmer la suppression de tous les tickets et appels.")
            return 1
        reinitialiser()
        print("Base vidée.")
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

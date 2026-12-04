"""Réglages du restaurant, modifiables depuis la page (onglet « Réglages ») et gardés dans SQLite.

Les valeurs du fichier .env servent de valeurs de départ ; ce qui est enregistré depuis la page
les remplace, sans redémarrage (le prochain appel en tient compte).
"""
from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import cuisine
from commande import MODES, Service, heure_parlee

JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
_HEURE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

# Champs du Service réglables depuis la page.
CHAMPS_SERVICE = ("demander_nom", "delai_retrait_min", "modes", "delai_livraison_min", "horaires",
                  "commandes_actives", "conservation_jours")
AUTRES = ("nom_restaurant", "source_carte", "ruptures", "carte_maison")


# --------------------------------------------------------------------------- stockage
def lire_tout(chemin: Path | None = None) -> dict:
    c = cuisine.connexion(chemin)
    try:
        return {r["cle"]: json.loads(r["valeur"]) for r in c.execute("SELECT cle, valeur FROM reglages")}
    finally:
        c.close()


def lire(cle: str, defaut=None, chemin: Path | None = None):
    return lire_tout(chemin).get(cle, defaut)


def _ecrire(valeurs: dict, chemin: Path | None = None):
    with cuisine._verrou:
        c = cuisine.connexion(chemin)
        try:
            with c:
                for k, v in valeurs.items():
                    if v is None:
                        c.execute("DELETE FROM reglages WHERE cle=?", (k,))
                    else:
                        c.execute("INSERT INTO reglages(cle, valeur, modifie_le) VALUES(?,?,?) "
                                  "ON CONFLICT(cle) DO UPDATE SET valeur=excluded.valeur, modifie_le=excluded.modifie_le",
                                  (k, json.dumps(v, ensure_ascii=False), datetime.now().isoformat(timespec="seconds")))
        finally:
            c.close()


def version(chemin: Path | None = None) -> str:
    """Change à chaque enregistrement : la carte sait qu'elle doit se recharger."""
    c = cuisine.connexion(chemin)
    try:
        r = c.execute("SELECT COUNT(*), MAX(modifie_le) FROM reglages").fetchone()
        return f"{r[0]}-{r[1]}"
    finally:
        c.close()


# --------------------------------------------------------------------------- validation
def _horaires(v) -> dict:
    if not isinstance(v, dict):
        raise ValueError("Horaires illisibles.")
    res = {}
    for jour, plages in v.items():
        if jour not in JOURS:
            raise ValueError(f"Jour inconnu : {jour}.")
        if not isinstance(plages, list) or len(plages) > 4:
            raise ValueError(f"{jour} : 4 plages au maximum.")
        propres = []
        for p in plages:
            if not (isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(x, str) and _HEURE.match(x) for x in p)):
                raise ValueError(f"{jour} : heure illisible (format 11:30).")
            if p[0] == p[1]:
                raise ValueError(f"{jour} : une plage ne peut pas commencer et finir à la même heure.")
            propres.append([p[0], p[1]])
        res[jour] = sorted(propres)
    return res


def valider(maj: dict) -> dict:
    """Contrôle ce qui vient de la page. Lève ValueError avec un message en français."""
    if not isinstance(maj, dict):
        raise ValueError("Réglages illisibles.")
    res = {}
    for k, v in maj.items():
        if k == "nom_restaurant":
            v = re.sub(r"\s+", " ", str(v or "")).strip()
            if len(v) > 60:
                raise ValueError("Nom du restaurant : 60 caractères au maximum.")
            res[k] = v or None
        elif k in ("demander_nom", "commandes_actives"):
            res[k] = bool(v)
        elif k in ("delai_retrait_min", "delai_livraison_min"):
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 240:
                raise ValueError("Les délais vont de 0 à 240 minutes.")
            res[k] = v
        elif k == "conservation_jours":
            if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= 365:
                raise ValueError("Conservation des données : de 1 à 365 jours.")
            res[k] = v
        elif k == "modes":
            if not isinstance(v, list) or not v or any(m not in MODES for m in v):
                raise ValueError("Choisissez au moins un mode : sur place, à emporter ou livraison.")
            res[k] = [m for m in MODES if m in v]
        elif k == "horaires":
            res[k] = _horaires(v)
        elif k == "source_carte":
            if v not in ("excel", "maison"):
                raise ValueError("Source de carte inconnue.")
            res[k] = v
        elif k == "ruptures":
            if not isinstance(v, list) or not all(isinstance(x, str) and len(x) < 80 for x in v):
                raise ValueError("Ruptures illisibles.")
            res[k] = sorted(set(v))
        else:
            raise ValueError(f"Réglage inconnu : {k}.")
    return res


def enregistrer(maj: dict, chemin: Path | None = None) -> dict:
    propres = valider(maj)
    _ecrire(propres, chemin)
    return propres


def enregistrer_carte_maison(carte: dict | None, chemin: Path | None = None):
    _ecrire({"carte_maison": carte}, chemin)


# --------------------------------------------------------------------------- service courant
def service(base: Service, chemin: Path | None = None, valeurs: dict | None = None) -> Service:
    """Service du restaurant : valeurs de départ (.env), puis ce qui a été enregistré depuis la page."""
    r = lire_tout(chemin) if valeurs is None else valeurs
    champs = {k: r[k] for k in CHAMPS_SERVICE if k in r}
    if "modes" in champs:
        champs["modes"] = tuple(champs["modes"])
    return replace(base, **champs)


def public(base: Service, resto: str | None = None, chemin: Path | None = None) -> dict:
    """Réglages affichés sur la page (sans la carte maison, servie à part)."""
    r = lire_tout(chemin)
    sv = service(base, valeurs=r)
    return {"nom_restaurant": r.get("nom_restaurant"), "source_carte": r.get("source_carte", "excel"),
            "ruptures": r.get("ruptures", []), "carte_maison": bool(r.get("carte_maison")),
            "demander_nom": sv.demander_nom, "delai_retrait_min": sv.delai_retrait_min, "modes": list(sv.modes),
            "delai_livraison_min": sv.delai_livraison_min, "horaires": sv.horaires,
            "commandes_actives": sv.commandes_actives, "conservation_jours": sv.conservation_jours,
            **etat_ouverture(sv, resto)}


def etat_ouverture(sv: Service, resto: str | None = None, maintenant: datetime | None = None) -> dict:
    """Ouvert ou non, et sinon : pourquoi, quand ça rouvre, et la phrase dite au téléphone."""
    m = maintenant or datetime.now()
    if est_ouvert(sv, m):
        return {"ouvert": True, "pause": False, "reouverture": None, "message_fermeture": None}
    p = prochaine_ouverture(sv, m) if sv.commandes_actives else None
    reouverture = None
    if p:
        ecart = (p.date() - m.date()).days
        quand = "aujourd'hui" if ecart == 0 else "demain" if ecart == 1 else JOURS[p.weekday()]
        reouverture = f"{quand} à {p:%H:%M}"
    return {"ouvert": False, "pause": not sv.commandes_actives, "reouverture": reouverture,
            "message_fermeture": phrase_fermeture(sv, resto, m)}


# --------------------------------------------------------------------------- horaires
def _plages(sv: Service, jour: datetime):
    """Plages (début, fin) du jour donné ; une plage 18:00-01:00 finit le lendemain."""
    out = []
    for debut, fin in sv.horaires.get(JOURS[jour.weekday()], []):
        d = jour.replace(hour=int(debut[:2]), minute=int(debut[3:]), second=0, microsecond=0)
        f = jour.replace(hour=int(fin[:2]), minute=int(fin[3:]), second=0, microsecond=0)
        if f <= d:
            f += timedelta(days=1)
        out.append((d, f))
    return out


def est_ouvert(sv: Service, maintenant: datetime | None = None) -> bool:
    """Ouvert si les commandes sont actives et (aucun horaire saisi ou une plage en cours)."""
    if not sv.commandes_actives:
        return False
    if not sv.horaires or not any(sv.horaires.values()):
        return True
    m = maintenant or datetime.now()
    return any(d <= m < f for jour in (m - timedelta(days=1), m) for d, f in _plages(sv, jour))


def prochaine_ouverture(sv: Service, maintenant: datetime | None = None) -> datetime | None:
    m = maintenant or datetime.now()
    for i in range(8):
        for d, _ in _plages(sv, m + timedelta(days=i)):
            if d > m:
                return d
    return None


def phrase_fermeture(sv: Service, resto: str | None, maintenant: datetime | None = None) -> str:
    """Ce que dit l'assistante quand le restaurant ne prend pas de commandes (puis elle raccroche)."""
    debut = f"Bonjour, ici l'assistante IA de {resto}. " if resto else ""
    if not sv.commandes_actives:
        return debut + "Nous ne prenons pas de commandes par téléphone pour le moment. À bientôt !"
    m = maintenant or datetime.now()
    p = prochaine_ouverture(sv, m)
    if p is None:
        return debut + "Nous sommes fermés pour le moment. À bientôt !"
    ecart = (p.date() - m.date()).days
    quand = ("aujourd'hui" if ecart == 0 else "demain" if ecart == 1 else JOURS[p.weekday()])
    quand = "" if ecart == 0 else quand + " "
    return debut + f"Nous sommes fermés pour le moment. Nous ouvrons {quand}à {heure_parlee(p)}. À bientôt !"

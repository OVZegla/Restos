"""Comptes du restaurant : connexion par identifiant et mot de passe.

Deux rôles :
  * admin        : tout, y compris les infos techniques (coûts IA, vérification Excel, diagnostic, comptes) ;
  * restaurateur : la vue du client (commandes, carte, ruptures, réglages, tableau de bord sans coûts).
Les mots de passe sont stockés hachés (PBKDF2-SHA256, sel aléatoire), jamais en clair.
Les sessions sont des jetons aléatoires ; la base n'en garde que l'empreinte.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from datetime import datetime, timedelta
from pathlib import Path

import cuisine

ROLES = ("admin", "restaurateur")
ITERATIONS = 310_000
DUREE_SESSION = timedelta(days=30)
DUREE_MODE_ADMIN = timedelta(hours=12)
_echecs: dict[str, list[float]] = {}


def hacher(mdp: str, sel: bytes | None = None, iterations: int = ITERATIONS) -> str:
    sel = sel or secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", mdp.encode("utf-8"), sel, iterations)
    return f"pbkdf2_sha256${iterations}${sel.hex()}${h.hex()}"


def _verifier_hash(mdp: str, stocke: str) -> bool:
    try:
        _, it, sel, h = stocke.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", mdp.encode("utf-8"), bytes.fromhex(sel), int(it))
        return hmac.compare_digest(calc.hex(), h)
    except (ValueError, TypeError):
        return False


def _empreinte(jeton: str) -> str:
    return hashlib.sha256(jeton.encode()).hexdigest()


def _public(r) -> dict:
    return {"id": r["id"], "identifiant": r["identifiant"], "nom_affiche": r["nom_affiche"] or r["identifiant"],
            "role": r["role"]}


def verifier_mot_de_passe(mdp) -> str:
    if not isinstance(mdp, str) or len(mdp) < 8:
        raise ValueError("Le mot de passe doit faire au moins 8 caractères.")
    if len(mdp) > 200:
        raise ValueError("Mot de passe trop long.")
    return mdp


def nombre(chemin: Path | None = None) -> int:
    c = cuisine.connexion(chemin)
    try:
        return c.execute("SELECT COUNT(*) FROM utilisateurs").fetchone()[0]
    finally:
        c.close()


def creer(identifiant: str, mdp: str, role: str, nom_affiche: str | None = None, chemin: Path | None = None) -> dict:
    identifiant = (identifiant or "").strip()
    if not identifiant or len(identifiant) > 40 or not all(ch.isalnum() or ch in "._-@" for ch in identifiant):
        raise ValueError("Identifiant : lettres, chiffres, point, tiret ou @ (40 caractères au maximum).")
    if role not in ROLES:
        raise ValueError("Rôle inconnu.")
    verifier_mot_de_passe(mdp)
    with cuisine._verrou:
        c = cuisine.connexion(chemin)
        try:
            if c.execute("SELECT 1 FROM utilisateurs WHERE identifiant=?", (identifiant,)).fetchone():
                raise ValueError("Cet identifiant existe déjà.")
            with c:
                c.execute("INSERT INTO utilisateurs(identifiant,nom_affiche,role,mdp,cree_le) VALUES(?,?,?,?,?)",
                          (identifiant, (nom_affiche or "").strip()[:60] or None, role, hacher(mdp),
                           datetime.now().isoformat(timespec="seconds")))
            return _public(c.execute("SELECT * FROM utilisateurs WHERE identifiant=?", (identifiant,)).fetchone())
        finally:
            c.close()


def liste(chemin: Path | None = None) -> list[dict]:
    c = cuisine.connexion(chemin)
    try:
        return [_public(r) for r in c.execute("SELECT * FROM utilisateurs ORDER BY id")]
    finally:
        c.close()


def supprimer(uid: int, chemin: Path | None = None):
    with cuisine._verrou:
        c = cuisine.connexion(chemin)
        try:
            r = c.execute("SELECT role FROM utilisateurs WHERE id=?", (uid,)).fetchone()
            if not r:
                raise ValueError("Compte introuvable.")
            if r["role"] == "admin" and c.execute("SELECT COUNT(*) FROM utilisateurs WHERE role='admin'").fetchone()[0] <= 1:
                raise ValueError("Impossible de supprimer le dernier compte admin.")
            with c:
                c.execute("DELETE FROM sessions WHERE utilisateur_id=?", (uid,))
                c.execute("DELETE FROM utilisateurs WHERE id=?", (uid,))
        finally:
            c.close()


def changer_mot_de_passe(uid: int, mdp: str, chemin: Path | None = None):
    verifier_mot_de_passe(mdp)
    with cuisine._verrou:
        c = cuisine.connexion(chemin)
        try:
            with c:
                n = c.execute("UPDATE utilisateurs SET mdp=? WHERE id=?", (hacher(mdp), uid)).rowcount
                c.execute("DELETE FROM sessions WHERE utilisateur_id=?", (uid,))
            if not n:
                raise ValueError("Compte introuvable.")
        finally:
            c.close()


# --------------------------------------------------------------------------- connexion
def trop_d_echecs(cle: str) -> bool:
    maintenant = time.monotonic()
    recents = [t for t in _echecs.get(cle, []) if maintenant - t < 300]
    _echecs[cle] = recents
    return len(recents) >= 5


def connecter(identifiant: str, mdp: str, cle_limite: str = "", chemin: Path | None = None) -> tuple[dict, str] | None:
    """Retourne (utilisateur, jeton de session) ou None. 5 échecs en 5 minutes : bloqué 5 minutes."""
    cle = f"{cle_limite}|{(identifiant or '').lower()}"
    if trop_d_echecs(cle):
        raise PermissionError("Trop d'essais. Réessayez dans 5 minutes.")
    c = cuisine.connexion(chemin)
    try:
        r = c.execute("SELECT * FROM utilisateurs WHERE identifiant=?", ((identifiant or "").strip(),)).fetchone()
    finally:
        c.close()
    if not r or not _verifier_hash(mdp or "", r["mdp"]):
        if not r:
            hacher(mdp or "x")  # même durée de calcul que pour un identifiant existant
        _echecs.setdefault(cle, []).append(time.monotonic())
        return None
    _echecs.pop(cle, None)
    jeton = secrets.token_urlsafe(32)
    with cuisine._verrou:
        c = cuisine.connexion(chemin)
        try:
            with c:
                c.execute("DELETE FROM sessions WHERE expire_le < ?", (datetime.now().isoformat(),))
                c.execute("INSERT INTO sessions(jeton,utilisateur_id,expire_le) VALUES(?,?,?)",
                          (_empreinte(jeton), r["id"], (datetime.now() + DUREE_SESSION).isoformat(timespec="seconds")))
        finally:
            c.close()
    return _public(r), jeton


def utilisateur(jeton: str | None, chemin: Path | None = None) -> dict | None:
    if not jeton or len(jeton) > 100:
        return None
    c = cuisine.connexion(chemin)
    try:
        r = c.execute("SELECT u.*, s.expire_le, s.admin_jusqu_a FROM sessions s JOIN utilisateurs u ON u.id = s.utilisateur_id "
                      "WHERE s.jeton=?", (_empreinte(jeton),)).fetchone()
    finally:
        c.close()
    if not r or r["expire_le"] < datetime.now().isoformat():
        return None
    u = _public(r)
    if u["role"] != "admin" and (r["admin_jusqu_a"] or "") > datetime.now().isoformat():
        u.update(role="admin", role_compte=u["role"], mode_admin=True)  # compte démo passé en mode admin
    return u


def passer_admin(jeton: str, mdp: str, cle_limite: str = "", chemin: Path | None = None) -> bool:
    """Depuis un compte restaurateur (démo) : le mot de passe d'un compte admin débloque la vue admin
    pour cette session (12 h au plus, ou jusqu'à « Quitter le mode admin »)."""
    cle = f"{cle_limite}|mode-admin"
    if trop_d_echecs(cle):
        raise PermissionError("Trop d'essais. Réessayez dans 5 minutes.")
    c = cuisine.connexion(chemin)
    try:
        admins = [r["mdp"] for r in c.execute("SELECT mdp FROM utilisateurs WHERE role='admin'")]
    finally:
        c.close()
    if not any(_verifier_hash(mdp or "", h) for h in admins):
        _echecs.setdefault(cle, []).append(time.monotonic())
        return False
    _echecs.pop(cle, None)
    _mode_admin(jeton, (datetime.now() + DUREE_MODE_ADMIN).isoformat(timespec="seconds"), chemin)
    return True


def quitter_admin(jeton: str, chemin: Path | None = None):
    _mode_admin(jeton, None, chemin)


def _mode_admin(jeton: str, jusqu_a: str | None, chemin: Path | None):
    with cuisine._verrou:
        c = cuisine.connexion(chemin)
        try:
            with c:
                c.execute("UPDATE sessions SET admin_jusqu_a=? WHERE jeton=?", (jusqu_a, _empreinte(jeton)))
        finally:
            c.close()


def deconnecter(jeton: str | None, chemin: Path | None = None):
    if not jeton:
        return
    with cuisine._verrou:
        c = cuisine.connexion(chemin)
        try:
            with c:
                c.execute("DELETE FROM sessions WHERE jeton=?", (_empreinte(jeton),))
        finally:
            c.close()

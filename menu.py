"""Chargement de la carte : classeur Excel du restaurant (prioritaire) ou carte fictive.

Le classeur est lu en lecture seule, converti en catalogue (prix en centimes) et chaque
prix garde sa feuille et son adresse de cellule. Une ligne dont le prix est vide, illisible,
nul ou issu d'une formule sans valeur fiable n'est jamais vendue : elle part dans
« à vérifier ».

Usage en ligne de commande (après un changement de prix dans l'Excel) :

    python menu.py            # recharge et affiche le rapport d'import
    python menu.py --json     # affiche le catalogue complet en JSON
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sys
import unicodedata
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

DOSSIER = Path(__file__).resolve().parent
MENU_FICTIF = DOSSIER / "menu.json"


# --------------------------------------------------------------------------- outils texte
def normaliser(texte) -> str:
    """minuscules, sans accents, espaces simples (pour comparer des libellés)."""
    if texte is None:
        return ""
    t = unicodedata.normalize("NFKD", str(texte))
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = t.lower().replace("’", "'")
    t = re.sub(r"[^a-z0-9+'€,.\- ]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def euros(centimes: int) -> str:
    """1230 -> '12,30 €'"""
    signe = "-" if centimes < 0 else ""
    c = abs(int(centimes))
    return f"{signe}{c // 100},{c % 100:02d} €"


def euros_parle(centimes: int) -> str:
    """Forme facile à prononcer : 1200 -> '12 euros', 1230 -> '12 euros 30'."""
    c = int(centimes)
    e, r = divmod(c, 100)
    mot = "euro" if e in (0, 1) else "euros"
    if r == 0:
        return f"{e} {mot}"
    return f"{e} {mot} {r:02d}"


# --------------------------------------------------------------------------- prix
class PrixIllisible(ValueError):
    pass


def prix_en_centimes(valeur) -> int:
    """Convertit une cellule (nombre, '4,50 €', '4.5', '4€50') en centimes.

    Lève PrixIllisible si la valeur est vide, non numérique, négative, nulle ou
    non exprimable au centime près. Aucun prix nul n'est attribué par défaut.
    """
    if valeur is None or (isinstance(valeur, str) and not valeur.strip()):
        raise PrixIllisible("cellule vide")
    if isinstance(valeur, bool):
        raise PrixIllisible(f"valeur non numérique ({valeur!r})")
    if isinstance(valeur, (int, float)):
        d = Decimal(repr(float(valeur))) if isinstance(valeur, float) else Decimal(valeur)
    elif isinstance(valeur, str):
        s = valeur.strip()
        if s.startswith("="):
            raise PrixIllisible("formule sans valeur calculée")
        s = s.replace(" ", " ").replace("EUR", "€").replace("eur", "€")
        m = re.fullmatch(r"(\d+)\s*€\s*(\d{1,2})", s)  # 4€50
        if m:
            s = f"{m.group(1)}.{m.group(2).ljust(2, '0')}"
        s = s.replace("€", "").replace(" ", "").replace(",", ".")
        if not re.fullmatch(r"\d+(\.\d+)?", s):
            raise PrixIllisible(f"prix illisible ({valeur!r})")
        d = Decimal(s)
    else:
        raise PrixIllisible(f"type inattendu ({type(valeur).__name__})")
    try:
        c = d * 100
    except InvalidOperation as exc:  # pragma: no cover
        raise PrixIllisible(str(exc))
    if c != c.to_integral_value():
        raise PrixIllisible(f"prix non exprimable au centime ({valeur!r})")
    c = int(c)
    if c <= 0:
        raise PrixIllisible(f"prix nul ou négatif ({valeur!r})")
    return c


# --------------------------------------------------------------------------- recherche du fichier
def trouver_classeur(dossier: Path = DOSSIER, env: dict | None = None) -> tuple[Path | None, str | None]:
    """Retourne (chemin, erreur). Ignore les fichiers temporaires ~$."""
    env = os.environ if env is None else env
    choix = (env.get("MENU_XLSX") or "").strip()
    if choix:
        p = Path(choix)
        if not p.is_absolute():
            p = dossier / p
        if not p.exists():
            return None, f"MENU_XLSX désigne « {choix} », introuvable à côté de serveur.py."
        return p, None
    candidats = sorted(
        p for p in dossier.iterdir()
        if p.is_file() and p.suffix.lower() in (".xlsx", ".xlsm") and not p.name.startswith("~$")
    )
    if not candidats:
        return None, None
    if len(candidats) > 1:
        noms = ", ".join(p.name for p in candidats)
        return None, (f"Plusieurs classeurs trouvés ({noms}). Indiquez celui du menu dans .env, "
                      f"par exemple : MENU_XLSX={candidats[0].name}")
    return candidats[0], None


# --------------------------------------------------------------------------- import Excel
ENTETES = {
    "id": [r"^id$", r"^ref", r"^code"],
    "categorie": [r"^categorie", r"^rubrique", r"^famille"],
    "produit": [r"^produit", r"^article", r"^libelle", r"^designation", r"^nom"],
    "suppl_americain": [r"suppl.*americain"],
    "prix_americain": [r"prix en americain", r"^americain"],
    "prix_frites": [r"\+ ?frites", r"avec frites"],
    "prix_menu": [r"prix menu", r"^menu", r"formule"],
    "viande_seule": [r"viande seule"],
    "prix": [r"^prix affiche", r"^prix( \(.*\))?$", r"^tarif", r"^prix unitaire", r"^prix"],
    "remarque": [r"composition", r"remarque", r"commentaire"],
    "statut": [r"^statut", r"disponib", r"^etat"],
    "source": [r"photo", r"^source"],
}
ORDRE_ENTETES = ["id", "categorie", "produit", "suppl_americain", "prix_americain", "prix_frites",
                 "prix_menu", "viande_seule", "prix", "remarque", "statut", "source"]

STATUT_RUPTURE = re.compile(r"rupture|epuise|indisponible|plus disponible")
STATUT_RESERVE = re.compile(r"a valider|a confirmer|incertain|illisible|non visible|non lisible|a verifier|douteux")
STATUT_RESERVE_PRIX = re.compile(r"prix incertain|tarif|illisible|non visible")


def _mapper_entetes(ligne) -> dict:
    cols = {}
    for idx, val in enumerate(ligne):
        n = normaliser(val)
        if not n:
            continue
        for cle in ORDRE_ENTETES:
            if cle in cols:
                continue
            if any(re.search(motif, n) for motif in ENTETES[cle]):
                cols[cle] = idx
                break
    return cols


def _choisir_feuille(wb_formules, env) -> tuple[str, int, dict, list[str]]:
    """Choisit la feuille de menu. Retourne (nom, index_ligne_entete, colonnes, remarques)."""
    voulu = (env.get("MENU_FEUILLE") or "").strip()
    candidates = []
    for ws in wb_formules.worksheets:
        if voulu and ws.title != voulu:
            continue
        for i, ligne in enumerate(ws.iter_rows(min_row=1, max_row=15, values_only=True)):
            cols = _mapper_entetes(ligne)
            if "produit" in cols and ("prix" in cols or "prix_menu" in cols):
                candidates.append((ws.title, i + 1, cols))
                break
    if voulu and not candidates:
        raise ValueError(f"MENU_FEUILLE=« {voulu} » : feuille absente ou sans colonnes Produit/Prix.")
    if not candidates:
        raise ValueError("Aucune feuille ne contient d'en-têtes « Produit » et « Prix ».")
    remarques = []
    if len(candidates) > 1:
        # La feuille consolidée « Menu … » / « … POC » est prioritaire, sinon la première.
        pref = [c for c in candidates if re.search(r"menu|poc|carte active", normaliser(c[0]))]
        choisie = pref[0] if pref else candidates[0]
        autres = [c[0] for c in candidates if c is not choisie]
        remarques.append(f"Feuille utilisée : « {choisie[0]} ». Feuilles ignorées (sources) : "
                         + ", ".join(f"« {a} »" for a in autres)
                         + ". Pour en choisir une autre : MENU_FEUILLE=… dans .env.")
        return choisie[0], choisie[1], choisie[2], remarques
    return candidates[0][0], candidates[0][1], candidates[0][2], remarques


def _singulier(categorie: str) -> str:
    c = (categorie or "").strip()
    mots = c.split()
    if mots and mots[0].lower().endswith("s") and len(mots[0]) > 3 and not mots[0].lower().endswith("os"):
        mots[0] = mots[0][:-1]
    return " ".join(mots)


def _parse_composition(remarque: str):
    """'Hamburger OU nuggets OU saucisse + frites + Caprisun + jouet (…)' -> (choix, inclus)."""
    if not remarque or "+" not in remarque:
        return None, []
    texte = re.sub(r"\(.*?\)", "", remarque).strip().rstrip(".")
    morceaux = [m.strip() for m in texte.split("+") if m.strip()]
    if any(re.search(r"\d|€", m) for m in morceaux):
        return None, []
    premier = re.split(r"\s+(?:OU|ou)\s+", morceaux[0])
    if len(premier) < 2:
        return None, []
    return [p.strip() for p in premier if p.strip()], morceaux[1:]


def importer_classeur(chemin: Path, env: dict | None = None) -> dict:
    """Lit le classeur (lecture seule) et retourne un catalogue. Lève une exception si illisible."""
    import openpyxl  # dépendance déclarée dans requirements.txt

    env = os.environ if env is None else env
    accepter_a_valider = (env.get("MENU_ACCEPTER_A_VALIDER") or "0").strip() in ("1", "oui", "true")
    # Rubriques vendues même au statut « À valider » (prix lisible, jamais « prix incertain ») :
    # par défaut les desserts, pour que l'assistante puisse en proposer. Vide = aucune.
    brut_cat = env.get("MENU_VENDRE_A_VALIDER")
    cats_a_valider = {normaliser(c.strip()) for c in ("Desserts" if brut_cat is None else brut_cat).split(",") if c.strip()}
    contenu = Path(chemin).read_bytes()  # copie en mémoire : le fichier n'est jamais modifié
    wb_f = openpyxl.load_workbook(io.BytesIO(contenu), read_only=True, data_only=False)
    wb_v = openpyxl.load_workbook(io.BytesIO(contenu), read_only=True, data_only=True)
    feuille, ligne_entete, cols, remarques = _choisir_feuille(wb_f, env)
    ws_f, ws_v = wb_f[feuille], wb_v[feuille]
    lettres = {}

    def lettre(idx):
        if idx not in lettres:
            from openpyxl.utils import get_column_letter
            lettres[idx] = get_column_letter(idx + 1)
        return lettres[idx]

    lignes_f = list(ws_f.iter_rows(min_row=ligne_entete + 1, values_only=True))
    lignes_v = list(ws_v.iter_rows(min_row=ligne_entete + 1, values_only=True))
    bruts, a_verifier, avertissements = [], [], []
    categorie_courante = ""

    for n, (lf, lv) in enumerate(zip(lignes_f, lignes_v)):
        num = ligne_entete + 1 + n

        def cell(cle, _lf=lf, _lv=lv):
            idx = cols.get(cle)
            if idx is None or idx >= len(_lf):
                return None, None, None
            return _lf[idx], _lv[idx] if idx < len(_lv) else None, f"{feuille}!{lettre(idx)}{num}"

        produit = cell("produit")[0]
        if produit is None or not str(produit).strip():
            continue
        produit = str(produit).strip()
        cat = cell("categorie")[0]
        if cat is not None and str(cat).strip():
            categorie_courante = str(cat).strip()
        ident = cell("id")[0]
        ident = str(ident).strip() if ident is not None and str(ident).strip() else f"L{num}"
        statut = str(cell("statut")[0] or "").strip()
        remarque = str(cell("remarque")[0] or "").strip()
        st = normaliser(statut)
        base = {"id": ident, "categorie": categorie_courante, "libelle": produit, "statut": statut,
                "remarque": remarque, "ligne": f"{feuille}!{num}"}

        def lire_prix(cle):
            """Retourne (centimes|None, cellule, probleme|None)."""
            formule, valeur, adresse = cell(cle)
            if adresse is None:
                return None, None, None
            if formule is None or (isinstance(formule, str) and not formule.strip()):
                return None, adresse, "vide"
            if isinstance(formule, str) and formule.startswith("="):
                if valeur is None or valeur == "":
                    return None, adresse, "formule sans valeur calculée (ouvrir et enregistrer dans Excel)"
                try:
                    return prix_en_centimes(valeur), adresse, None
                except PrixIllisible as e:
                    return None, adresse, f"formule : {e}"
            try:
                return prix_en_centimes(formule), adresse, None
            except PrixIllisible as e:
                return None, adresse, str(e)

        p_base, c_base, pb_base = lire_prix("prix")
        p_sup, c_sup, pb_sup = lire_prix("suppl_americain")
        p_am, c_am, pb_am = lire_prix("prix_americain")
        p_fr, c_fr, pb_fr = lire_prix("prix_frites")
        p_menu, c_menu, pb_menu = lire_prix("prix_menu")
        p_vs, c_vs, pb_vs = lire_prix("viande_seule")

        variantes, options, notes = [], [], []
        est_americain = "americain" in normaliser(categorie_courante)
        if p_base is not None:
            variantes.append({"id": "standard", "libelle": "en américain" if est_americain else "",
                              "prix": p_base, "cellule": c_base})
        elif pb_base not in (None, "vide"):
            notes.append(f"{c_base} : {pb_base}")
        if p_fr is not None:
            variantes.append({"id": "avec_frites", "libelle": "avec frites", "prix": p_fr, "cellule": c_fr})
        elif pb_fr not in (None, "vide"):
            notes.append(f"{c_fr} : {pb_fr}")
        if p_menu is not None:
            variantes.append({"id": "menu", "libelle": "en menu", "prix": p_menu, "cellule": c_menu})
        elif pb_menu not in (None, "vide"):
            notes.append(f"{c_menu} : {pb_menu}")
        if p_vs is not None:
            variantes.append({"id": "viande_seule", "libelle": "viande seule", "prix": p_vs, "cellule": c_vs})
        elif pb_vs not in (None, "vide"):
            notes.append(f"{c_vs} : {pb_vs}")

        # Supplément « américain » : prix = cellule de base + cellule supplément.
        if p_sup is not None and p_base is not None and not est_americain:
            if p_am is not None and p_am != p_base + p_sup:
                notes.append(f"{c_am} ({euros(p_am)}) ≠ {c_base} + {c_sup} ({euros(p_base + p_sup)}) : "
                             "supplément américain non proposé")
            else:
                options.append({"id": "americain", "libelle": "en américain", "prix": p_sup,
                                "cellule": c_sup, "controle": c_am})
                if pb_am and pb_am != "vide":
                    avertissements.append(f"{c_am} : {pb_am} — prix américain calculé {c_base} + {c_sup}.")
        elif p_sup is None and p_am is not None and p_base is not None and not est_americain:
            variantes.append({"id": "americain", "libelle": "en américain", "prix": p_am, "cellule": c_am})
        elif pb_sup not in (None, "vide"):
            notes.append(f"{c_sup} : {pb_sup}")

        choix, inclus = _parse_composition(remarque)
        article = dict(base, variantes=variantes, options=options, inclus=inclus,
                       choix=[{"id": "plat", "libelle": "au choix", "valeurs": choix, "obligatoire": True}]
                       if choix else [],
                       disponible=not STATUT_RUPTURE.search(st))

        raison = None
        if not variantes:
            vide = c_base or "colonne prix"
            raison = f"aucun prix lisible ({vide} vide)" if pb_base in (None, "vide") else f"{c_base} : {pb_base}"
        elif STATUT_RESERVE.search(st) and not STATUT_RUPTURE.search(st):
            ok_rubrique = accepter_a_valider or normaliser(categorie_courante) in cats_a_valider
            if not ok_rubrique or STATUT_RESERVE_PRIX.search(st):
                raison = f"statut « {statut} »"
        if notes and raison is None and not variantes:
            raison = "; ".join(notes)
        if raison:
            a_verifier.append(dict(base, raison=raison, cellules=[v["cellule"] for v in variantes]))
            continue
        if notes:
            avertissements.extend(f"{ident} {produit} : {n_}" for n_ in notes)
        bruts.append(article)

    _nommer(bruts)
    _nommer(a_verifier)
    vendables = [a for a in bruts if a["disponible"]]
    ruptures = [a for a in bruts if not a["disponible"]]
    st_fichier = Path(chemin).stat()
    return {
        "source": {
            "type": "excel",
            "fichier": Path(chemin).name,
            "feuille": feuille,
            "sha256": hashlib.sha256(contenu).hexdigest(),
            "modifie_le": datetime.fromtimestamp(st_fichier.st_mtime).isoformat(timespec="seconds"),
            "mtime": st_fichier.st_mtime,
            "accepter_a_valider": accepter_a_valider,
        },
        "restaurant": env.get("NOM_RESTAURANT") or nom_depuis_fichier(Path(chemin).name),
        "articles": bruts,
        "nb_vendables": len(vendables),
        "ruptures": [a["id"] for a in ruptures],
        "a_verifier": a_verifier,
        "remarques": remarques,
        "avertissements": avertissements,
    } | {"regles_comptoir": appliquer_regles_comptoir(bruts, a_verifier, env)}


def _nommer(articles: list[dict]):
    """Ajoute 'nom' : libellé exact, préfixé par la catégorie quand il serait ambigu.

    Ex. « Thon » existe en sandwich, panini et salade -> « Sandwich Thon », « Panini Thon »…
    """
    compte = {}
    for a in articles:
        compte[normaliser(a["libelle"])] = compte.get(normaliser(a["libelle"]), 0) + 1
    tous = [normaliser(a["libelle"]) for a in articles]
    cats_prefixees = set()
    for a in articles:
        lib = normaliser(a["libelle"])
        mots_autres = any(lib != t and re.search(rf"(^| ){re.escape(lib)}( |$)", t) for t in tous)
        if compte[lib] > 1 or mots_autres:
            cats_prefixees.add(a["categorie"])
    for a in articles:
        cat = _singulier(a["categorie"])
        stem = normaliser(cat)[:5]
        lib = a["libelle"]
        if a["categorie"] in cats_prefixees and stem and stem not in normaliser(lib):
            a["nom"] = f"{cat} {lib}"
        else:
            a["nom"] = lib


def nom_depuis_fichier(nom: str) -> str:
    base = Path(nom).stem
    base = re.sub(r"^(menu|carte)[ _\-]*", "", base, flags=re.I)
    base = re.sub(r"[_\-]+", " ", base).strip()
    return base or "le restaurant"


# --------------------------------------------------------------------------- règles de comptoir
# Choix sans effet sur le prix, ajoutés après l'import (le classeur n'est jamais modifié) :
#  * sauce comprise pour les sandwichs, burgers, tacos… (liste lue dans la rubrique « Sauces ») ;
#    une deuxième sauce passe par l'article « Sauce supplémentaire » de la carte, payant ;
#  * boisson à choisir quand un article est pris « en menu » (colonne Prix menu remplie).
SAUCE_CATEGORIES_DEFAUT = "Sandwichs,Hamburgers,Burgers,Tacos,Kebabs,Américains,Naans"
CANETTES_DEFAUT = "Coca,Fanta,Sprite,Eau"  # parfums demandés pour l'article « Canettes » (variable CANETTES)
SAUCE_EXCLURE_DEFAUT = "nutella|chocolat|confiture|sucre"


def _est_categorie(article: dict, *racines: str) -> bool:
    c = normaliser(article.get("categorie"))
    return any(c.startswith(r) for r in racines)


def appliquer_regles_comptoir(articles: list[dict], a_verifier: list[dict], env: dict | None,
                              sauces_fixes: list[str] | None = None) -> dict:
    env = env or {}
    brut = env.get("SAUCE_CATEGORIES")
    categories = [c.strip() for c in (SAUCE_CATEGORIES_DEFAUT if brut is None else brut).split(",") if c.strip()]
    cats = {normaliser(c) for c in categories}
    exclure = re.compile(env.get("SAUCE_EXCLURE") or SAUCE_EXCLURE_DEFAUT)

    brut_c = env.get("CANETTES")
    parfums = [c.strip() for c in (CANETTES_DEFAUT if brut_c is None else brut_c).split(",") if c.strip()]
    avec_parfum = []
    for a in articles:
        if parfums and not a.get("choix") and _est_categorie(a, "boisson") and normaliser(a["nom"]).startswith("canette"):
            a["choix"].append({"id": "parfum", "libelle": "parfum", "valeurs": list(parfums), "obligatoire": True})
            avec_parfum.append(a["id"])

    sauces: list[str] = list(sauces_fixes or [])
    for a in ([] if sauces_fixes is not None else list(articles) + list(a_verifier)):
        if not _est_categorie(a, "sauce"):
            continue
        noms = a["choix"][0]["valeurs"] if a.get("choix") else [a["libelle"]]
        for n in noms:
            if n and normaliser(n) not in map(normaliser, sauces):
                sauces.append(n)
    boissons: list[str] = []
    for a in articles:
        if _est_categorie(a, "boisson") and a.get("disponible", True):
            if a.get("choix"):
                boissons += [f"{a['libelle']} {v}" for v in a["choix"][0]["valeurs"]]
            else:
                boissons.append(a["libelle"])

    avec_sauce, avec_boisson = [], []
    for a in articles:
        ids = {c["id"] for c in a["choix"]}
        nom = normaliser(a["nom"])
        if sauces and "sauce" not in ids:
            if normaliser(a["categorie"]) in cats and not exclure.search(nom):
                a["choix"].append({"id": "sauce", "libelle": "sauce", "valeurs": sauces + ["sans sauce"],
                                   "obligatoire": True, "comprise": True})
                avec_sauce.append(a["id"])
            elif _est_categorie(a, "supplement") and "sauce" in nom:
                a["choix"].append({"id": "sauce", "libelle": "sauce", "valeurs": list(sauces), "obligatoire": True})
        if boissons and "boisson" not in ids and any(v["id"] == "menu" for v in a["variantes"]):
            a["choix"].append({"id": "boisson", "libelle": "boisson du menu", "valeurs": list(boissons),
                               "obligatoire": True, "variantes": ["menu"]})
            avec_boisson.append(a["id"])
    return {"sauces": sauces, "boissons": boissons, "categories_sauce": categories,
            "articles_avec_sauce": avec_sauce, "articles_menu_boisson": avec_boisson,
            "parfums_canettes": parfums if avec_parfum else [], "articles_avec_parfum": avec_parfum}


# --------------------------------------------------------------------------- carte fictive
def charger_menu_fictif(chemin: Path = MENU_FICTIF, env: dict | None = None) -> dict:
    env = {} if env is None else env
    data = json.loads(Path(chemin).read_text(encoding="utf-8"))
    for a in data["articles"]:
        a.setdefault("options", [])
        a.setdefault("choix", [])
        a.setdefault("inclus", [])
        a.setdefault("remarque", "")
        a.setdefault("statut", "")
        a.setdefault("disponible", True)
        for v in a["variantes"]:
            v.setdefault("cellule", f"menu.json:{a['id']}/{v['id']}")
        for o in a["options"]:
            o.setdefault("cellule", f"menu.json:{a['id']}/{o['id']}")
        a.setdefault("nom", a["libelle"])
    return {
        "source": {"type": "fictif", "fichier": Path(chemin).name, "feuille": None, "sha256": None,
                   "modifie_le": None, "mtime": Path(chemin).stat().st_mtime},
        "restaurant": data.get("restaurant", "Friterie de la Place"),
        "articles": data["articles"],
        "nb_vendables": sum(1 for a in data["articles"] if a["disponible"]),
        "ruptures": [a["id"] for a in data["articles"] if not a["disponible"]],
        "a_verifier": [],
        "remarques": ["Carte fictive : aucun classeur Excel trouvé à côté de serveur.py."],
        "avertissements": [],
        "regles_comptoir": appliquer_regles_comptoir(data["articles"], [], env),
    }


# --------------------------------------------------------------------------- carte modifiable depuis la page
_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def _slug(texte: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", normaliser(texte)).strip("-")[:30] or "x"


def _prix_saisi(v, quoi: str) -> int:
    """Prix en centimes saisi sur la page : obligatoire et strictement positif (jamais 0 par défaut)."""
    if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 100_000:
        raise ValueError(f"{quoi} : prix manquant ou invalide (entre 0,01 € et 1 000 €).")
    return v


def valider_carte_maison(data: dict) -> dict:
    """Contrôle la carte envoyée par l'éditeur. Lève ValueError avec un message en français."""
    if not isinstance(data, dict) or not isinstance(data.get("articles"), list):
        raise ValueError("Carte illisible.")
    if len(data["articles"]) > 300:
        raise ValueError("300 articles au maximum.")
    sauces = [re.sub(r"\s+", " ", str(x)).strip()[:30] for x in data.get("sauces") or [] if str(x).strip()]
    if len(sauces) > 30:
        raise ValueError("30 sauces au maximum.")
    vus, articles = set(), []
    for n, a in enumerate(data["articles"], 1):
        if not isinstance(a, dict):
            raise ValueError(f"Article {n} illisible.")
        nom = re.sub(r"\s+", " ", str(a.get("nom") or "")).strip()
        cat = re.sub(r"\s+", " ", str(a.get("categorie") or "")).strip()
        quoi = nom or f"Article {n}"
        if not nom or len(nom) > 60:
            raise ValueError(f"Article {n} : nom obligatoire (60 caractères au maximum).")
        if not cat or len(cat) > 40:
            raise ValueError(f"{quoi} : rubrique obligatoire (40 caractères au maximum).")
        aid = str(a.get("id") or "")
        if not _ID.match(aid) or aid in vus:
            aid = next(f"A{i:03d}" for i in range(1, 10_000) if f"A{i:03d}" not in vus and
                       all(str(x.get("id")) != f"A{i:03d}" for x in data["articles"]))
        vus.add(aid)
        brutes = a.get("variantes") or []
        if not 1 <= len(brutes) <= 6:
            raise ValueError(f"{quoi} : de 1 à 6 tailles ou formules, chacune avec son prix.")
        variantes, ids = [], set()
        for v in brutes:
            lib = re.sub(r"\s+", " ", str(v.get("libelle") or "")).strip()[:30]
            if len(brutes) > 1 and not lib and any("menu" in normaliser(x.get("libelle")) for x in brutes):
                lib = "seul"  # « 7 € / en menu 9,50 € » : la version sans menu s'appelle « seul »
            if len(brutes) > 1 and not lib:
                raise ValueError(f"{quoi} : donnez un nom à chaque taille (ex. petite, grande, en menu).")
            vid = str(v.get("id") or "")
            if not _ID.match(vid) or vid in ids:
                vid = "menu" if "menu" in normaliser(lib) else ("standard" if not lib else _slug(lib))
            if vid in ids:
                raise ValueError(f"{quoi} : deux tailles portent le même nom.")
            ids.add(vid)
            variantes.append({"id": vid, "libelle": lib, "prix": _prix_saisi(v.get("prix"), f"{quoi} {lib}".strip())})
        options, ids = [], set()
        for o in (a.get("options") or [])[:10]:
            lib = re.sub(r"\s+", " ", str(o.get("libelle") or "")).strip()[:40]
            if not lib:
                raise ValueError(f"{quoi} : chaque supplément doit avoir un nom.")
            oid = str(o.get("id") or "")
            if not _ID.match(oid) or oid in ids:
                oid = "americain" if "americain" in normaliser(lib) else _slug(lib)
            if oid in ids:
                raise ValueError(f"{quoi} : deux suppléments portent le même nom.")
            ids.add(oid)
            options.append({"id": oid, "libelle": lib, "prix": _prix_saisi(o.get("prix"), f"{quoi}, supplément {lib}")})
        choix = []
        for ch in (a.get("choix") or [])[:3]:
            lib = re.sub(r"\s+", " ", str(ch.get("libelle") or "")).strip()[:30]
            valeurs = [re.sub(r"\s+", " ", str(x)).strip()[:30] for x in ch.get("valeurs") or [] if str(x).strip()][:20]
            if not lib and not valeurs:
                continue
            if not lib or not valeurs:
                raise ValueError(f"{quoi} : un choix demandé au client a besoin d'un nom et d'au moins une valeur.")
            if normaliser(lib) in ("sauce", "sauces", "boisson"):
                raise ValueError(f"{quoi} : pour la sauce, cochez « Demander la sauce » ; la boisson du menu est demandée automatiquement.")
            choix.append({"id": _slug(lib), "libelle": lib, "valeurs": valeurs, "obligatoire": True})
        inclus = a.get("inclus") or []
        if isinstance(inclus, str):
            inclus = inclus.split(",")
        articles.append({
            "id": aid, "categorie": cat, "nom": nom, "libelle": nom, "variantes": variantes, "options": options,
            "choix": choix, "sauce": bool(a.get("sauce")),
            "inclus": [x.strip()[:30] for x in inclus if str(x).strip()][:6],
            "remarque": str(a.get("remarque") or "").strip()[:200],
            "disponible": a.get("disponible", True) is not False,
        })
    if any(a["sauce"] for a in articles) and not sauces:
        raise ValueError("Des articles demandent la sauce : renseignez la liste des sauces proposées.")
    return {"articles": articles, "sauces": sauces, "modifie_le": datetime.now().isoformat(timespec="seconds")}


def depuis_catalogue(cat: dict) -> dict:
    """Carte active (Excel ou fictive) -> carte modifiable : point de départ de l'éditeur."""
    articles = []
    for a in cat["articles"]:
        sauce = any(c["id"] == "sauce" and c.get("comprise") for c in a["choix"])
        articles.append({
            "id": a["id"], "categorie": a["categorie"], "nom": a["nom"],
            "variantes": [{"id": v["id"], "libelle": v["libelle"], "prix": v["prix"]} for v in a["variantes"]],
            "options": [{"id": o["id"], "libelle": o["libelle"], "prix": o["prix"]} for o in a["options"]],
            "choix": [{"libelle": c.get("libelle") or c["id"], "valeurs": c["valeurs"]} for c in a["choix"]
                      if c["id"] not in ("sauce", "boisson")],
            "sauce": sauce, "inclus": a.get("inclus", []), "remarque": a.get("remarque", ""),
            "disponible": a.get("disponible", True),
        })
    return valider_carte_maison({"articles": articles, "sauces": cat.get("regles_comptoir", {}).get("sauces", [])})


def charger_carte_maison(data: dict, env: dict | None = None) -> dict:
    """Catalogue construit depuis la carte éditée sur la page (même format que l'Excel importé)."""
    articles = json.loads(json.dumps(data["articles"]))
    for a in articles:
        a.setdefault("statut", "")
        for v in a["variantes"]:
            v["cellule"] = f"carte:{a['id']}/{v['id']}"
        for o in a["options"]:
            o["cellule"] = f"carte:{a['id']}/{o['id']}"
    env2 = dict(env or {}, SAUCE_CATEGORIES="", CANETTES="")  # les règles sont explicites dans la carte
    regles = appliquer_regles_comptoir(articles, [], env2, sauces_fixes=data.get("sauces") or [])
    for a in articles:
        if a.pop("sauce", False) and regles["sauces"] and not any(c["id"] == "sauce" for c in a["choix"]):
            a["choix"].insert(0, {"id": "sauce", "libelle": "sauce", "valeurs": regles["sauces"] + ["sans sauce"],
                                  "obligatoire": True, "comprise": True})
            regles["articles_avec_sauce"].append(a["id"])
    empreinte = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {
        "source": {"type": "maison", "fichier": "Carte Symp's", "feuille": None, "sha256": empreinte,
                   "modifie_le": data.get("modifie_le"), "mtime": None},
        "restaurant": "",
        "articles": articles,
        "nb_vendables": sum(1 for a in articles if a["disponible"]),
        "ruptures": [a["id"] for a in articles if not a["disponible"]],
        "a_verifier": [],
        "remarques": ["Carte modifiée depuis la page (onglet Carte)."],
        "avertissements": [],
        "regles_comptoir": regles,
    }


# --------------------------------------------------------------------------- point d'entrée
class Carte:
    """Carte active, rechargée automatiquement quand le fichier change."""

    def __init__(self, dossier: Path = DOSSIER, env: dict | None = None, reglages=None):
        """reglages : fonction qui renvoie les réglages de la page (nom, source de carte, carte maison,
        ruptures) ; None = carte du fichier seulement (tests, ligne de commande)."""
        self.dossier = Path(dossier)
        self.env = os.environ if env is None else env
        self.reglages = reglages
        self.catalogue_fichier: dict | None = None
        self.catalogue: dict | None = None
        self.erreur: str | None = None
        self._empreinte = None

    def _empreinte_actuelle(self):
        chemin, err = trouver_classeur(self.dossier, self.env)
        if chemin is None:
            return ("aucun", err, None, None)
        try:
            st = chemin.stat()
            return ("excel", err, str(chemin), (st.st_mtime_ns, st.st_size))
        except OSError as e:
            return ("excel", str(e), str(chemin), None)

    def charger(self, forcer: bool = False) -> dict | None:
        r = self.reglages() if self.reglages else {}
        maison = r.get("carte_maison") if r.get("source_carte") == "maison" else None
        emp = (self._empreinte_actuelle(), json.dumps([r.get("nom_restaurant"), r.get("ruptures"),
                                                       r.get("source_carte"), r.get("carte_maison")], sort_keys=True))
        if not forcer and emp == self._empreinte and (self.catalogue or self.erreur):
            return self.catalogue
        self._empreinte = emp
        self._charger_fichier()
        if maison:
            try:
                self.catalogue, self.erreur = charger_carte_maison(maison, self.env), None
                self.catalogue["restaurant"] = (self.catalogue_fichier or {}).get("restaurant") or "Restaurant"
            except Exception as e:
                self.catalogue, self.erreur = None, f"Carte modifiée illisible : {type(e).__name__} : {e}"
        if self.catalogue is not None:
            if r.get("nom_restaurant"):
                self.catalogue["restaurant"] = r["nom_restaurant"]
            ruptures = set(r.get("ruptures") or [])
            for a in self.catalogue["articles"]:
                if a["id"] in ruptures:
                    a["disponible"] = False
            self.catalogue["nb_vendables"] = sum(1 for a in self.catalogue["articles"] if a.get("disponible", True))
            self.catalogue["ruptures"] = [a["id"] for a in self.catalogue["articles"] if not a.get("disponible", True)]
        return self.catalogue

    def _charger_fichier(self):
        emp = self._empreinte_actuelle()
        genre, err, chemin, _ = emp
        self.erreur = None
        if err:
            self.catalogue, self.erreur = None, err
            return None
        if genre == "aucun":
            self.catalogue = charger_menu_fictif(self.dossier / "menu.json" if (self.dossier / "menu.json").exists()
                                                 else MENU_FICTIF, self.env)
            self.catalogue_fichier = self.catalogue
            return self.catalogue
        try:
            self.catalogue = importer_classeur(Path(chemin), self.env)
            if self.catalogue["nb_vendables"] == 0:
                self.erreur = (f"Le classeur {Path(chemin).name} a été lu mais aucune ligne n'est vendable "
                               "(voir « à vérifier »).")
            self.catalogue_fichier = self.catalogue
        except Exception as e:  # erreur visible sur la page et en console
            self.catalogue = None
            self.erreur = f"Lecture impossible de {Path(chemin).name} : {type(e).__name__} : {e}"
        return self.catalogue

    def resume(self) -> dict:
        c = self.catalogue
        if c is None:
            return {"ok": False, "erreur": self.erreur, "type": None}
        src = c["source"]
        return {
            "ok": self.erreur is None,
            "erreur": self.erreur,
            "type": src["type"],
            "fictive": src["type"] == "fictif",
            "fichier": src["fichier"],
            "feuille": src["feuille"],
            "modifie_le": src.get("modifie_le"),
            "sha256": src.get("sha256"),
            "restaurant": c["restaurant"],
            "nb_articles": c["nb_vendables"],
            "nb_ruptures": len(c["ruptures"]),
            "nb_a_verifier": len(c["a_verifier"]),
            "remarques": c["remarques"],
            "avertissements": c["avertissements"],
        }


def rapport(carte: Carte) -> str:
    c = carte.charger(forcer=True)
    lignes = []
    if c is None:
        return f"ERREUR : {carte.erreur}"
    src = c["source"]
    if src["type"] == "fictif":
        lignes.append("*** Carte fictive *** (aucun classeur .xlsx à côté de serveur.py)")
    else:
        lignes.append(f"Classeur actif : {src['fichier']}  (feuille « {src['feuille']} », modifié le {src['modifie_le']})")
        lignes.append(f"Empreinte SHA-256 : {src['sha256']}")
    lignes.append(f"Restaurant : {c['restaurant']}")
    lignes.append(f"Articles importés et vendables : {c['nb_vendables']}")
    if carte.erreur:
        lignes.append(f"ERREUR : {carte.erreur}")
    for r in c["remarques"]:
        lignes.append(f"Note : {r}")
    cat = None
    for a in c["articles"]:
        if a["categorie"] != cat:
            cat = a["categorie"]
            lignes.append(f"\n  [{cat}]")
        prix = " / ".join(f"{(v['libelle'] or 'prix')} {euros(v['prix'])} ({v['cellule']})" for v in a["variantes"])
        opts = "".join(f" ; option {o['libelle']} +{euros(o['prix'])} ({o['cellule']})" for o in a["options"])
        ch = "".join(f" ; choix {c_['libelle']} : {', '.join(c_['valeurs'])}" for c_ in a["choix"])
        inc = f" ; inclus : {', '.join(a['inclus'])}" if a["inclus"] else ""
        rupt = "  [RUPTURE]" if not a["disponible"] else ""
        lignes.append(f"  {a['id']:<9} {a['nom']:<28} {prix}{opts}{ch}{inc}{rupt}")
    if c["a_verifier"]:
        lignes.append(f"\nÀ vérifier (non proposés à la vente) : {len(c['a_verifier'])}")
        for a in c["a_verifier"]:
            lignes.append(f"  {a['id']:<9} {a['nom']:<28} {a['raison']}")
    if c["avertissements"]:
        lignes.append("\nAvertissements :")
        lignes.extend(f"  - {w}" for w in c["avertissements"])
    return "\n".join(lignes)


def charger_env(chemin: Path = DOSSIER / ".env") -> None:
    """Charge un fichier .env simple (CLE=valeur) sans écraser l'environnement existant."""
    if not chemin.exists():
        return
    for ligne in chemin.read_text(encoding="utf-8-sig").splitlines():
        ligne = ligne.strip()
        if not ligne or ligne.startswith("#") or "=" not in ligne:
            continue
        cle, val = ligne.split("=", 1)
        cle, val = cle.strip(), val.strip().strip('"').strip("'")
        if cle and cle not in os.environ:
            os.environ[cle] = val


if __name__ == "__main__":
    charger_env()
    carte = Carte()
    if "--json" in sys.argv:
        carte.charger(forcer=True)
        print(json.dumps(carte.catalogue, ensure_ascii=False, indent=2))
    else:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        print(rapport(carte))
        sys.exit(1 if carte.erreur else 0)

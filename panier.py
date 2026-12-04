"""Règles du panier : validation des articles, variantes, options, choix, quantités et calcul en centimes.

Le panier ne fait confiance à rien de ce que dit le modèle : chaque identifiant est vérifié
contre le catalogue de l'appel (instantané figé au début de l'appel).
"""
from __future__ import annotations

import re

from menu import euros, euros_parle, normaliser

QTE_MAX_LIGNE = 20
LIGNES_MAX = 30


class ErreurPanier(Exception):
    def __init__(self, message: str, **details):
        super().__init__(message)
        self.message = message
        self.details = details

    def en_dict(self):
        return {"ok": False, "erreur": self.message, **self.details}


def _trouver(liste, valeur, quoi):
    """Retrouve un élément par id ou par libellé (insensible aux accents)."""
    if valeur is None:
        return None
    n = normaliser(valeur)
    for e in liste:
        if normaliser(e["id"]) == n or (e.get("libelle") and normaliser(e["libelle"]) == n):
            return e
    for e in liste:  # « americain » pour « en américain »
        if e.get("libelle") and normaliser(e["libelle"]).endswith(" " + n):
            return e
    possibles = [e["libelle"] or e["id"] for e in liste]
    raise ErreurPanier(f"{quoi} inconnu(e) : « {valeur} ».", possibles=possibles)


class Panier:
    def __init__(self, catalogue: dict, exiger_choix: bool = True):
        self.catalogue = catalogue
        self.exiger_choix = exiger_choix  # False pour « Vérifier une commande » : les choix ne changent pas le prix
        self.index = {a["id"]: a for a in catalogue["articles"]}
        self.lignes: list[dict] = []
        self._prochain = 1
        self.version = 0

    # ------------------------------------------------------------------ construction d'une ligne
    def _article(self, article_id):
        a = self.index.get(str(article_id).strip()) if article_id is not None else None
        if a is None:
            # tolérance : nom exact
            n = normaliser(article_id)
            trouves = [x for x in self.catalogue["articles"]
                       if normaliser(x["nom"]) == n or normaliser(x["libelle"]) == n]
            if len(trouves) == 1:
                a = trouves[0]
            elif len(trouves) > 1:
                raise ErreurPanier(f"« {article_id} » est ambigu : précisez lequel.",
                                   candidats=[f"{x['id']} {x['nom']}" for x in trouves])
        if a is None:
            raise ErreurPanier(f"Article « {article_id} » absent de la carte. Ne l'ajoutez pas ; "
                               "proposez un article de la carte.")
        if not a.get("disponible", True):
            raise ErreurPanier(f"{a['nom']} est en rupture aujourd'hui.")
        return a

    def _construire(self, article_id, quantite, variante, options, choix):
        a = self._article(article_id)
        q = self._quantite(quantite)
        if len(a["variantes"]) == 1 and variante in (None, "", a["variantes"][0]["id"]):
            v = a["variantes"][0]
        elif variante in (None, ""):
            # plusieurs variantes (taille, seul / menu, américain / viande seule) : faire préciser
            libs = [x["libelle"] for x in a["variantes"]]
            q = (", ".join(libs[:-1]) + " ou " + libs[-1]).capitalize() + " ?" if all(libs) and len(libs) <= 4 else None
            raise ErreurPanier(f"Demandez au client quelle version de {a['nom']} il veut.",
                               choix_manquant="variante", question=q, article=a["nom"],
                               possibles=[f"{x['id']} ({x['libelle'] or 'prix de base'} {euros(x['prix'])})"
                                          for x in a["variantes"]])
        elif "menu" in normaliser(variante) and not any("menu" in normaliser(x["id"]) for x in a["variantes"]):
            raise ErreurPanier(f"Pas de formule menu pour {a['nom']} sur cette carte. Dites-le simplement et "
                               "proposez une frite et une boisson à l'unité.")
        else:
            v = _trouver(a["variantes"], variante, "Variante")
        opts = []
        for o in options or []:
            ob = _trouver(a["options"], o, "Option") if a["options"] else None
            if ob is None:
                raise ErreurPanier(f"{a['nom']} n'a pas d'option « {o} ».")
            if self._deja_inclus(a, ob["libelle"]):
                raise ErreurPanier(f"« {ob['libelle']} » est déjà inclus dans {a['nom']} : "
                                   "ne pas le facturer une seconde fois.")
            if ob["id"] not in [x["id"] for x in opts]:
                opts.append(ob)
        ch = {}
        applicables = [c for c in a["choix"] if not c.get("variantes") or v["id"] in c["variantes"]]
        donnes = self._ranger_choix(a, applicables, choix)
        for c in applicables:
            val = donnes.get(c["id"])
            if val is None:
                if c.get("obligatoire") and self.exiger_choix:
                    if c["id"] == "sauce":
                        msg, question = f"Il faut demander quelle sauce pour {a['nom']}.", "Et la sauce ?"
                    elif c["id"] == "boisson":
                        msg, question = (f"Il faut demander quelle boisson pour {a['nom']} en menu.",
                                         "Et la boisson du menu ?")
                    else:
                        vals = c["valeurs"]
                        liste = (", ".join(vals[:-1]) + " ou " + vals[-1].lower()) if 1 < len(vals) <= 5 else None
                        liste = liste and liste[0].upper() + liste[1:]
                        msg = f"Il faut demander le choix ({c['libelle']}) pour {a['nom']}."
                        question = f"{liste} ?" if liste else f"Quel {c['libelle']} ?"
                    raise ErreurPanier(msg, choix_manquant=c["id"], question=question, article=a["nom"],
                                       possibles=c["valeurs"])
                continue
            trouve = _valeur_choix(c, val)
            if trouve is None:
                raise ErreurPanier(f"« {val} » n'est pas proposé pour {a['nom']} ({c['libelle']}).",
                                   possibles=c["valeurs"])
            ch[c["id"]] = trouve
        return {
            "article_id": a["id"], "nom": a["nom"], "libelle": a["libelle"], "categorie": a["categorie"],
            "variante": v["id"], "variante_libelle": v["libelle"],
            "options": [o["id"] for o in opts], "options_libelles": [o["libelle"] for o in opts],
            "choix": ch, "quantite": q,
            "prix_variante": v["prix"], "cellule_variante": v["cellule"],
            "prix_options": [{"id": o["id"], "prix": o["prix"], "cellule": o["cellule"]} for o in opts],
            "inclus": a.get("inclus", []),
        }

    @staticmethod
    def _ranger_choix(a, applicables, choix) -> dict:
        """Accepte {"sauce": "andalouse"}, {"au choix": "nuggets"} ou une simple chaîne."""
        if not choix:
            return {}
        if isinstance(choix, str):
            for c in applicables:
                if _valeur_choix(c, choix) is not None:
                    return {c["id"]: choix}
            if applicables:
                return {applicables[0]["id"]: choix}
            raise ErreurPanier(f"{a['nom']} ne propose pas de choix à préciser.")
        if not isinstance(choix, dict):
            raise ErreurPanier(f"Choix illisible pour {a['nom']}.")
        r = {}
        for k, val in choix.items():
            if val in (None, ""):
                continue
            if k == "*":  # valeur sans nom de choix (ex. « poulet » pour la viande), à côté de sauce=…
                libres = [c for c in applicables if c["id"] not in choix]
                c = next((c for c in libres if _valeur_choix(c, val) is not None), libres[0] if libres else None)
                if c is None:
                    raise ErreurPanier(f"{a['nom']} ne propose pas de choix « {val} ».")
                r[c["id"]] = val
                continue
            c = next((c for c in a["choix"] if normaliser(k) in (normaliser(c["id"]), normaliser(c["libelle"]))), None)
            if c is None and len(applicables) == 1 and len(choix) == 1:
                c = applicables[0]
            if c is None:
                if not a["choix"]:
                    raise ErreurPanier(f"{a['nom']} ne propose pas de choix à préciser.")
                raise ErreurPanier(f"{a['nom']} n'a pas de choix « {k} ».",
                                   possibles=[x["id"] for x in a["choix"]])
            r[c["id"]] = val  # un choix réservé au menu est ignoré pour une autre version
        return r

    @staticmethod
    def _deja_inclus(article, libelle):
        n = normaliser(libelle)
        return any(normaliser(i) and (normaliser(i) in n or n in normaliser(i)) for i in article.get("inclus", []))

    @staticmethod
    def _quantite(q):
        try:
            if isinstance(q, bool):
                raise ValueError
            qf = float(q if q is not None else 1)
            if qf != int(qf):
                raise ValueError
            q = int(qf)
        except (TypeError, ValueError):
            raise ErreurPanier(f"Quantité invalide : {q!r}.")
        if q < 1 or q > QTE_MAX_LIGNE:
            raise ErreurPanier(f"Quantité hors limites ({q}) : entre 1 et {QTE_MAX_LIGNE}.")
        return q

    @staticmethod
    def _cle(l):
        return (l["article_id"], l["variante"], tuple(sorted(l["options"])), tuple(sorted(l["choix"].items())))

    def _calculer(self, l):
        l["prix_unitaire"] = l["prix_variante"] + sum(o["prix"] for o in l["prix_options"])
        l["sous_total"] = l["prix_unitaire"] * l["quantite"]
        l["designation"] = designation(l)
        return l

    def _modifie(self):
        self.version += 1

    # ------------------------------------------------------------------ opérations
    def ajouter(self, article_id, quantite=1, variante=None, options=None, choix=None,
                en_plus_du_menu=False) -> dict:
        nouvelle = self._construire(article_id, quantite, variante, options, choix)
        if not en_plus_du_menu:
            mots_nouveau = _mots(nouvelle["nom"])
            for l in self.lignes:
                for inc in l["inclus"]:
                    mi = _mots(inc)
                    if mi and mi <= mots_nouveau:
                        raise ErreurPanier(
                            f"{l['nom']} inclut déjà « {inc} ». N'ajoutez {nouvelle['nom']} que si le client "
                            "le veut en plus (rappeler avec en_plus_du_menu=true).")
        for l in self.lignes:
            if self._cle(l) == self._cle(nouvelle):
                total_q = l["quantite"] + nouvelle["quantite"]
                self._quantite(total_q)
                l["quantite"] = total_q
                self._calculer(l)
                self._modifie()
                return l
        if len(self.lignes) >= LIGNES_MAX:
            raise ErreurPanier("Panier plein.")
        nouvelle["ligne"] = self._prochain
        self._prochain += 1
        self.lignes.append(self._calculer(nouvelle))
        self._modifie()
        return nouvelle

    def ligne(self, ligne_id) -> dict:
        try:
            n = int(ligne_id)
        except (TypeError, ValueError):
            raise ErreurPanier(f"Numéro de ligne invalide : {ligne_id!r}.")
        for l in self.lignes:
            if l["ligne"] == n:
                return l
        raise ErreurPanier(f"La ligne {n} n'existe pas.", lignes=[l["ligne"] for l in self.lignes])

    def modifier(self, ligne_id, quantite=None, variante=None, ajouter_options=None, retirer_options=None,
                 choix=None) -> dict | None:
        l = self.ligne(ligne_id)
        if quantite is not None:
            try:
                if int(float(quantite)) == 0 and float(quantite) == 0:
                    self.retirer(ligne_id)
                    return None
            except (TypeError, ValueError):
                pass
        opts = list(l["options"])
        for o in retirer_options or []:
            a = self.index[l["article_id"]]
            ob = _trouver(a["options"], o, "Option") if a["options"] else None
            if ob is None or ob["id"] not in opts:
                raise ErreurPanier(f"La ligne {l['ligne']} n'a pas l'option « {o} ».")
            opts.remove(ob["id"])
        opts += list(ajouter_options or [])
        nouvelle = self._construire(l["article_id"], l["quantite"] if quantite is None else quantite,
                                    l["variante"] if variante is None else variante, opts,
                                    self._fusionner_choix(l, choix))
        nouvelle["ligne"] = l["ligne"]
        idx = self.lignes.index(l)
        self.lignes[idx] = self._calculer(nouvelle)
        self._modifie()
        return self.lignes[idx]

    def _fusionner_choix(self, l, choix):
        """Changer la sauce ne doit pas effacer la boisson du menu (et inversement)."""
        if choix is None:
            return l["choix"]
        a = self.index[l["article_id"]]
        nouveaux = self._ranger_choix(a, a["choix"], choix)
        return {**l["choix"], **nouveaux}

    def retirer(self, ligne_id) -> dict:
        l = self.ligne(ligne_id)
        self.lignes.remove(l)
        self._modifie()
        return l

    def vider(self):
        self.lignes.clear()
        self._modifie()

    # ------------------------------------------------------------------ lecture
    def total(self) -> int:
        return sum(l["sous_total"] for l in self.lignes)

    def resume(self) -> dict:
        return {
            "lignes": [{
                "ligne": l["ligne"], "article_id": l["article_id"], "designation": l["designation"],
                "nom": l["nom"], "variante": l["variante"], "options": l["options"], "choix": l["choix"],
                **lecture_cuisine(l),
                "quantite": l["quantite"], "prix_unitaire": l["prix_unitaire"], "sous_total": l["sous_total"],
                "prix_unitaire_texte": euros(l["prix_unitaire"]), "sous_total_texte": euros(l["sous_total"]),
                "sources": sources_ligne(l),
            } for l in self.lignes],
            "total": self.total(),
            "total_texte": euros(self.total()),
            "total_a_dire": euros_parle(self.total()),
            "version": self.version,
        }

    def texte_recapitulatif(self) -> str:
        if not self.lignes:
            return "Le panier est vide."
        morceaux = [f"{l['quantite']} {l['designation']}" for l in self.lignes]
        if len(morceaux) > 1:
            corps = ", ".join(morceaux[:-1]) + " et " + morceaux[-1]
        else:
            corps = morceaux[0]
        return f"{corps}. Total : {euros_parle(self.total())}."


def _cle_txt(t) -> str:
    return "".join(ch for ch in normaliser(t) if ch.isalnum())


def _valeur_choix(c: dict, val) -> str | None:
    """« Andalouse », « sauce andalouse », « canette » pour « Canettes »… -> valeur exacte de la carte."""
    k = _cle_txt(val)
    if not k:
        return None
    variantes_k = {k, k.removeprefix(_cle_txt(c["id"])), k.removeprefix("sauce"), k.removeprefix("une"), k.removeprefix("un")}
    for x in c["valeurs"]:
        kx = _cle_txt(x)
        if kx in variantes_k or kx.rstrip("s") in {v.rstrip("s") for v in variantes_k if v}:
            return x
    return None


def _mots(texte) -> set:
    """Mots significatifs au singulier : « Frites » et « Moyenne frite » partagent « frite »."""
    return {m[:-1] if m.endswith("s") and len(m) > 4 else m
            for m in re.findall(r"[a-z0-9]+", normaliser(texte)) if len(m) > 3}


def designation(l: dict) -> str:
    d = l["nom"]
    if l.get("variante_libelle"):
        d += f" {l['variante_libelle']}"
    for o in l.get("options_libelles", []):
        if o not in d:
            d += f" {o}" if o.startswith("en ") else f" + {o}"
    if l.get("choix"):
        d += " (" + ", ".join(f"sauce {v}" if k == "sauce" and not normaliser(v).startswith("sans")
                              and "sauce" not in normaliser(l["nom"]) else
                              f"boisson : {v}" if k == "boisson" else v
                              for k, v in l["choix"].items()) + ")"
    return re.sub(r"\s+", " ", d).strip()


def lecture_cuisine(l: dict) -> dict:
    """Pour l'écran cuisine : l'article en gros, puis une précision par ligne (« Sauce Andalouse »)."""
    titre = l["nom"]
    if l.get("variante_libelle") and normaliser(l["variante_libelle"]) not in normaliser(titre):
        titre += f" {l['variante_libelle']}"
    details = [o if o.startswith("en ") else f"+ {o}" for o in l.get("options_libelles", [])]
    for k, v in (l.get("choix") or {}).items():
        details.append(f"Sauce {v}" if k == "sauce" and not normaliser(v).startswith("sans") else
                       f"Boisson : {v}" if k == "boisson" else v[:1].upper() + v[1:])
    return {"titre": re.sub(r"\s+", " ", titre).strip(), "details": [d[:1].upper() + d[1:] for d in details]}


def sources_ligne(l: dict) -> str:
    """Ex. 'Menu POC!D3 4,50 € + Menu POC!E3 1,80 €'"""
    parts = [f"{l['cellule_variante']} {euros(l['prix_variante'])}"]
    parts += [f"{o['cellule']} {euros(o['prix'])}" for o in l["prix_options"]]
    return " + ".join(parts)


def chiffrer(catalogue: dict, demandes: list[dict]) -> dict:
    """Chiffre une liste de lignes sans état (outil « Vérifier une commande »)."""
    p = Panier(catalogue, exiger_choix=False)
    erreurs = []
    for i, d in enumerate(demandes or []):
        try:
            p.ajouter(d.get("article_id"), d.get("quantite", 1), d.get("variante"), d.get("options"),
                      d.get("choix"), en_plus_du_menu=True)
        except ErreurPanier as e:
            erreurs.append({"index": i, **e.en_dict()})
    r = p.resume()
    r["erreurs"] = erreurs
    return r

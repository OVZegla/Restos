"""Contrôles du classeur Excel réel et de l'import (séparés des tests sur la carte fictive).

    python -m pytest -q test_menu_excel.py

* Les commandes de référence (references_excel.json) ont des montants FIGÉS, relevés à la
  main dans les cellules. Le test relit ces cellules avec openpyxl, sans passer par menu.py,
  refait l'addition en Decimal, puis compare au moteur de panier : une erreur d'import ou
  d'addition fait échouer le contrôle.
* Si le classeur a changé (empreinte SHA-256), un avertissement liste les références à
  revérifier ; si une cellule de référence a changé de valeur, le test échoue en la nommant.
* Des classeurs synthétiques vérifient virgules, signe €, cellules vides, formules sans
  valeur, prix nul, rupture, fichiers temporaires ~$ et classeurs multiples.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import warnings
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from menu import Carte, importer_classeur, trouver_classeur
from panier import ErreurPanier, Panier

ICI = Path(__file__).resolve().parent
REFS = json.loads((ICI / "references_excel.json").read_text(encoding="utf-8"))
CLASSEUR = ICI / REFS["classeur"]

pytestmark = pytest.mark.skipif(not CLASSEUR.exists(), reason=f"{REFS['classeur']} absent")


@pytest.fixture(scope="module")
def catalogue():
    return importer_classeur(CLASSEUR, env={})


@pytest.fixture(scope="module")
def valeurs():
    """Lecture indépendante des cellules (valeurs calculées), sans menu.py."""
    wb = openpyxl.load_workbook(CLASSEUR, data_only=True, read_only=True)
    cache = {}

    def lire(ref):
        if ref not in cache:
            feuille, cellule = ref.split("!")
            cache[ref] = wb[feuille][cellule].value
        return cache[ref]

    return lire


def test_empreinte_du_classeur():
    sha = hashlib.sha256(CLASSEUR.read_bytes()).hexdigest()
    if sha != REFS["sha256"]:
        noms = ", ".join(r["nom"].split(" —")[0] for r in REFS["references"])
        warnings.warn(f"{CLASSEUR.name} a changé depuis le relevé du {REFS['releve_le']} : "
                      f"références à revérifier : {noms} (les cellules sont recontrôlées ci-dessous).")


@pytest.mark.parametrize("ref", REFS["references"], ids=lambda r: r["nom"].split(" —")[0])
def test_reference_cellules_et_total(ref, valeurs, catalogue):
    # 1. les cellules sources ont toujours la valeur relevée
    for l in ref["lignes"]:
        for cellule, attendu in l["cellules"].items():
            lu = valeurs(cellule)
            assert lu is not None and Decimal(str(lu)) == Decimal(str(attendu)), \
                f"{ref['nom']} : {cellule} vaut {lu!r} au lieu de {attendu} — référence à revérifier"
    # 2. calcul indépendant (Decimal) = montant figé
    total = sum(Decimal(str(valeurs(c))) * l["quantite"] for l in ref["lignes"] for c in l["cellules"])
    assert int(total * 100) == ref["total_centimes"], f"{ref['nom']} : calcul indépendant {total} €"
    # 3. le moteur de panier, alimenté par l'import, donne le même total et cite les mêmes cellules
    p = Panier(catalogue)
    for l in ref["lignes"]:
        ligne = p.ajouter(l["article_id"], l["quantite"], options=l.get("options"), choix=l.get("choix"),
                          en_plus_du_menu=True)
        assert ligne["libelle"] == l["libelle"]
        cellules_moteur = {ligne["cellule_variante"], *[o["cellule"] for o in ligne["prix_options"]]}
        assert cellules_moteur == set(l["cellules"]), f"{l['libelle']} : cellules {cellules_moteur}"
    assert p.total() == ref["total_centimes"]


def test_import_feuille_et_compte(catalogue):
    assert catalogue["source"]["feuille"] == "Menu POC"
    assert catalogue["restaurant"] == "Chez Toto"
    # 34 lignes validées + 5 desserts « À valider » vendus par défaut (MENU_VENDRE_A_VALIDER=Desserts) ;
    # le Tiramisu au « prix incertain » reste à vérifier
    assert catalogue["nb_vendables"] == 39
    assert len(catalogue["a_verifier"]) == 31
    assert "Tiramisu" in {a["nom"] for a in catalogue["a_verifier"]}
    assert any("Carte noire" in r for r in catalogue["remarques"])


def test_aucun_prix_nul_et_cellule_partout(catalogue):
    for a in catalogue["articles"]:
        assert a["variantes"], a["id"]
        for v in a["variantes"] + a["options"]:
            assert v["prix"] > 0 and "!" in v["cellule"], (a["id"], v)


def test_lignes_a_verifier(catalogue):
    raisons = {a["id"]: a["raison"] for a in catalogue["a_verifier"]}
    assert "vide" in raisons["POC-062"]  # sauce Ch'ti : pas de prix
    assert "vide" in raisons["POC-070"]  # Gratiné : tarif illisible
    assert "À valider" in raisons["POC-042"]  # Lasagne, carte noire
    assert "prix incertain" in raisons["POC-061"]  # Tiramisu
    ids = {a["id"] for a in catalogue["articles"]}
    assert not ids & set(raisons)


def test_option_americain_seulement_si_cellule_remplie(catalogue):
    p = Panier(catalogue)
    with pytest.raises(ErreurPanier):
        p.ajouter("POC-012", 1, options=["americain"])  # E13 vide : Panini Nutella
    with pytest.raises(ErreurPanier):
        p.ajouter("POC-033", 1, options=["americain"])  # E34 vide : Kebab barquette
    l = p.ajouter("POC-006", 1, options=["en américain"], choix="ketchup")
    assert l["prix_unitaire"] == 880


def test_menu_enfant_choix_et_inclus(catalogue):
    p = Panier(catalogue)
    with pytest.raises(ErreurPanier, match="choix"):
        p.ajouter("POC-052", 1)
    p.ajouter("POC-052", 1, choix="saucisse")
    with pytest.raises(ErreurPanier, match="inclut déjà"):
        p.ajouter("POC-055", 1)  # Caprisun inclus dans le menu enfant
    with pytest.raises(ErreurPanier, match="inclut déjà"):
        p.ajouter("POC-050", 1)  # frites incluses
    assert p.total() == 600


def test_meme_prix_articles_distincts(catalogue):
    p = Panier(catalogue)
    a = p.ajouter("POC-002", 1, choix="Andalouse")
    b = p.ajouter("POC-003", 1, choix="Andalouse")
    assert a["prix_unitaire"] == b["prix_unitaire"] == 450 and a["article_id"] != b["article_id"]
    assert len(p.lignes) == 2


def test_ambiguite_nom_court(catalogue):
    p = Panier(catalogue)
    with pytest.raises(ErreurPanier, match="ambigu"):
        p.ajouter("Thon", 1, choix="ketchup")
    assert p.ajouter("Sandwich Thon", 1, choix="ketchup")["article_id"] == "POC-002"


def test_lecture_seule_fichier_inchange(tmp_path):
    copie = tmp_path / CLASSEUR.name
    shutil.copy(CLASSEUR, copie)
    avant = copie.read_bytes()
    importer_classeur(copie, env={})
    assert copie.read_bytes() == avant


# --------------------------------------------------------------------------- classeurs synthétiques
def _classeur(chemin, lignes, statut=True):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Carte"
    ws.append(["Catégorie", "Produit", "Prix (€)"] + (["Statut"] if statut else []))
    for l in lignes:
        ws.append(l)
    wb.save(chemin)
    return chemin


def test_formats_de_prix_et_lignes_a_verifier(tmp_path):
    c = _classeur(tmp_path / "carte.xlsx", [
        ["Frites", "Petite frite", "2,50 €", ""],
        ["Frites", "Grande frite", "3€50", "Validé"],
        ["Boissons", "Coca", 1.8, ""],
        ["Boissons", "Eau", None, ""],
        ["Boissons", "Jus", "?", ""],
        ["Boissons", "Offert", 0, ""],
        ["Desserts", "Gaufre", 3, "Rupture"],
        ["Desserts", "Crêpe", "=1+2", ""],
    ])
    cat = importer_classeur(c, env={})
    prix = {a["libelle"]: a["variantes"][0]["prix"] for a in cat["articles"]}
    assert prix == {"Petite frite": 250, "Grande frite": 350, "Coca": 180, "Gaufre": 300}
    assert cat["ruptures"] == [next(a["id"] for a in cat["articles"] if a["libelle"] == "Gaufre")]
    raisons = {a["libelle"]: a["raison"] for a in cat["a_verifier"]}
    assert set(raisons) == {"Eau", "Jus", "Offert", "Crêpe"}
    assert "formule sans valeur" in raisons["Crêpe"] and "nul" in raisons["Offert"]
    with pytest.raises(ErreurPanier, match="rupture"):
        Panier(cat).ajouter(next(a["id"] for a in cat["articles"] if a["libelle"] == "Gaufre"), 1)


def test_fichiers_temporaires_et_multiples(tmp_path):
    (tmp_path / "~$carte.xlsx").write_bytes(b"verrou Excel")
    _classeur(tmp_path / "carte.xlsx", [["Frites", "Frite", 3, ""]])
    p, err = trouver_classeur(tmp_path, env={})
    assert p.name == "carte.xlsx" and err is None
    _classeur(tmp_path / "autre.xlsx", [["Frites", "Frite", 3, ""]])
    p, err = trouver_classeur(tmp_path, env={})
    assert p is None and "MENU_XLSX=" in err
    p, err = trouver_classeur(tmp_path, env={"MENU_XLSX": "autre.xlsx"})
    assert p.name == "autre.xlsx"
    carte = Carte(tmp_path, env={})
    carte.charger(forcer=True)
    assert carte.catalogue is None and "Plusieurs classeurs" in carte.resume()["erreur"]


def test_classeur_illisible_erreur_visible(tmp_path):
    (tmp_path / "menu.xlsx").write_bytes(b"pas un classeur")
    carte = Carte(tmp_path, env={})
    carte.charger(forcer=True)
    r = carte.resume()
    assert r["ok"] is False and "Lecture impossible de menu.xlsx" in r["erreur"]


def test_rechargement_automatique_apres_changement_de_prix(tmp_path):
    import os
    import time
    c = _classeur(tmp_path / "carte.xlsx", [["Frites", "Frite", 3, ""]])
    carte = Carte(tmp_path, env={})
    assert carte.charger()["articles"][0]["variantes"][0]["prix"] == 300
    _classeur(c, [["Frites", "Frite", "3,20", ""]])
    os.utime(c, (time.time() + 5, time.time() + 5))
    assert carte.charger()["articles"][0]["variantes"][0]["prix"] == 320


def test_variantes_americains_si_lignes_a_valider_acceptees():
    cat = importer_classeur(CLASSEUR, env={"MENU_ACCEPTER_A_VALIDER": "1"})
    assert cat["nb_vendables"] == 61
    assert "POC-061" in {a["id"] for a in cat["a_verifier"]}  # « prix incertain » reste exclu
    p = Panier(cat)
    with pytest.raises(ErreurPanier, match="quelle version"):
        p.ajouter("POC-023", 1)  # Merguez : américain ou viande seule ?
    a = p.ajouter("POC-023", 1, "standard", choix="Andalouse")
    b = p.ajouter("POC-023", 1, "viande_seule", choix="sans sauce")
    assert (a["prix_unitaire"], a["cellule_variante"]) == (500, "Menu POC!D24")
    assert (b["prix_unitaire"], b["cellule_variante"]) == (250, "Menu POC!I24")


def test_sauce_comprise_carte_reelle(catalogue):
    regles = catalogue["regles_comptoir"]
    # noms lus dans la rubrique « Sauces » (Menu POC!C63:C69), sans prix individuel
    assert regles["sauces"] == ["Ch’ti", "Oignon", "Cocktail halal", "Andalouse", "Ketchup", "Poivre", "Américaine"]
    assert regles["articles_menu_boisson"] == []  # aucune colonne « Prix menu » remplie : pas de menu adulte
    p = Panier(catalogue)
    with pytest.raises(ErreurPanier, match="quelle sauce"):
        p.ajouter("POC-013", 1)  # Cheese Burger
    with pytest.raises(ErreurPanier, match="quelle sauce"):
        p.ajouter("POC-034", 1)  # Kebab sandwich
    assert p.ajouter("POC-013", 1, choix="ch'ti")["designation"] == "Cheese Burger (sauce Ch’ti)"
    p.ajouter("POC-012", 1)  # Panini Nutella : pas de sauce
    p.ajouter("POC-009", 1)  # paninis hors des catégories à sauce par défaut
    p.ajouter("POC-051", 1)  # frites : sauce payante, proposée mais pas obligatoire
    with pytest.raises(ErreurPanier, match="quelle sauce"):
        p.ajouter("POC-069", 1)  # sauce supplémentaire : laquelle ?
    s = p.ajouter("POC-069", 1, choix="Andalouse")
    assert (s["prix_unitaire"], s["cellule_variante"]) == (50, "Menu POC!D70")
    assert p.total() == 600 + 300 + 520 + 450 + 50


def test_propositions_carte_reelle(catalogue):
    import asyncio
    from commande import MoteurCommande
    m = MoteurCommande("appel-x", "navigateur", catalogue)
    ajouter = lambda **a: asyncio.run(m.executer("ajouter_article", a))  # noqa: E731
    r = ajouter(article_id="POC-002", quantite=1, choix={"sauce": "Andalouse"})
    assert r["dire"] == "Oui, pas de problème. Vous le voulez en américain ?"
    assert "+1,80 €" in r["infos_si_le_client_demande"]
    assert [x["dire"] for x in r["si_non"]] == ["Avec ceci, je vous propose une boisson ou un dessert ?", "Avec ceci ?"]
    r = ajouter(article_id="POC-013", quantite=1, options=["americain"], choix={"sauce": "Ketchup"})
    # « en américain » : frites déjà dans le sandwich ; boisson et dessert pas encore dits
    assert r["dire"] == "Très bien. Avec ceci, je vous propose une boisson ou un dessert ?"
    assert "Canettes 1,50 €" in r["infos_si_le_client_demande"] and "Mars 1,00 €" in r["infos_si_le_client_demande"]
    r = ajouter(article_id="POC-053", quantite=1)
    assert r["dire"] == "Très bien. Coca, Fanta, Sprite ou eau ?"
    r = ajouter(article_id="POC-053", quantite=1, choix={"parfum": "coca"})
    assert r["dire"] == "Avec ceci ?"
    r = asyncio.run(m.executer("terminer_commande", {}))
    # boisson et dessert déjà proposés : phrase de fin directe
    assert r["dire"] == ("Parfait ! 1 Sandwich Thon sauce Andalouse, 1 Cheese Burger en américain sauce Ketchup et 1 Canette Coca. "
                         "Ça fera 13 euros 80 à régler au retrait. À bientôt !")


def test_consigne_carte_reelle(catalogue):
    from commande import instructions
    txt = instructions(catalogue, "navigateur")
    assert "Dis « chez Toto », jamais « chez Chez Toto »." in txt
    assert "pas de formule menu" in txt  # colonne « Prix menu » vide : ne pas promettre un menu
    assert "sandwichs, paninis, hamburgers, tacos, kebabs, frites, menus enfant, boissons" in txt


def test_essais_loic_du_2_decembre(catalogue):
    """Les trois essais réels au micro : sauce dite mais oubliée, frite + boisson reproposées, « en menu »."""
    import asyncio
    import json as _json
    from commande import MoteurCommande

    async def outils(m, rid, appels):
        await m.recevoir({"type": "response.created", "response": {"id": rid}})
        sortie = [{"type": "function_call", "call_id": c, "name": n, "arguments": _json.dumps(a)} for c, n, a in appels]
        s = await m.recevoir({"type": "response.done", "response": {"id": rid, "status": "completed", "output": sortie}})
        return {x["item"]["call_id"]: _json.loads(x["item"]["output"]) for x in s if x["type"] == "conversation.item.create"}

    async def dire(m, item, texte):
        for t in ("input_audio_buffer.speech_started", "input_audio_buffer.speech_stopped"):
            await m.recevoir({"type": t, "item_id": item})
        await m.recevoir({"type": "conversation.item.input_audio_transcription.completed", "item_id": item,
                          "transcript": texte})

    async def scenario():
        # Essai 3 : la sauce est dans la phrase mais le modèle oublie de la passer -> reprise depuis la transcription
        m = MoteurCommande("essai-3", "navigateur", catalogue)
        await dire(m, "u1", "J'aimerais bien un Toto burger, s'il vous plaît, sauce ketchup avec une canette.")
        r = await outils(m, "r1", [("c1", "ajouter_article", {"article_id": "POC-019", "quantite": 1}),
                                   ("c2", "ajouter_article", {"article_id": "POC-053", "quantite": 1, "choix": {"parfum": "Coca"}})])
        assert r["c1"]["ok"] and m.panier.lignes[0]["choix"] == {"sauce": "Ketchup"}
        # la canette est demandée dans la même phrase : seule l'option américain est proposée
        assert r["c2"]["dire"] == "Oui, pas de problème. Vous le voulez en américain ?"
        assert "ligne=1" in r["c2"]["si_oui"]
        # « oui » : modification de la ligne, pas de nouvel article
        r = await outils(m, "r2", [("c3", "modifier_ligne", {"ligne": 1, "ajouter_options": ["americain"]})])
        assert [l["designation"] for l in m.panier.lignes] == ["Toto Burger en américain (sauce Ketchup)", "Canettes (Coca)"]

        # Essai 4 : tout dans une phrase, avec le paramètre sauce : aucune proposition redondante
        m = MoteurCommande("essai-4", "navigateur", catalogue)
        await dire(m, "u1", "Il me faudrait un Toto burger ketchup en américain avec une canette.")
        r = await outils(m, "r1", [("c1", "ajouter_article", {"article_id": "POC-019", "quantite": 1,
                                                              "options": ["americain"], "sauce": "ketchup"}),
                                   ("c2", "ajouter_article", {"article_id": "POC-053", "quantite": 1, "choix": "coca"})])
        assert "dire" not in r["c1"] and r["c2"]["dire"] == "Oui, pas de problème. Et un petit dessert avec ça ?"
        assert m.panier.total() == 800 + 180 + 150

        # Essai 2 : « en menu » alors que la carte n'a pas de formule
        r = await outils(m, "r2", [("c3", "modifier_ligne", {"ligne": 1, "variante": "menu"})])
        assert r["c3"]["ok"] is False and "Pas de formule menu" in r["c3"]["erreur"]

        # Deux sauces différentes dans la phrase : on ne devine pas, on demande (sans lire la liste)
        m = MoteurCommande("essai-x", "navigateur", catalogue)
        await dire(m, "u1", "Un cheese burger ketchup et un bacon burger andalouse.")
        r = await outils(m, "r1", [("c1", "ajouter_article", {"article_id": "POC-013", "quantite": 1})])
        assert r["c1"]["ok"] is False and r["c1"]["dire"] == "Oui, pas de problème. Et la sauce ?"
        assert "Andalouse" not in r["c1"]["dire"] and "possibles" not in r["c1"]

    asyncio.run(scenario())


def test_essais_loic_du_3_decembre(catalogue):
    """Trolls, « de l'eau » = canette eau, liste des burgers sans répéter « burger », desserts proposés."""
    import asyncio
    from commande import MoteurCommande, instructions, listes_rubriques

    listes = listes_rubriques(catalogue)
    assert listes["Hamburgers"] == "cheese, bacon, chèvre, raclette, maroilles, chicken, toto, fish, végé, toto+"
    assert listes["Tacos"] == "1 viande, 2 viandes, 3 viandes"
    assert listes["Boissons"].startswith("canettes (coca, fanta, sprite, eau)")
    txt = instructions(catalogue, "navigateur")
    assert "Vouvoie toujours" in txt and "hors_sujet" in txt and "« de l'eau » = Canettes parfum Eau" in txt

    async def scenario():
        m = MoteurCommande("essai-5", "navigateur", catalogue)
        r = await m.executer("hors_sujet", {"insulte": True})
        assert r["dire"] == "On reste poli, s'il vous plaît. Qu'est-ce que je vous prépare ?" and not m.raccrocher_pour_abus
        # le modèle oublie le parfum : repris dans la phrase du client
        m.tours.append({"item_id": "u1", "texte": "Ouais, de l'eau.", "debut": 1})
        r = await m.executer("ajouter_article", {"article_id": "POC-053", "quantite": 1})
        assert r["ok"] and m.panier.lignes[0]["designation"] == "Canettes (Eau)"
        r = await m.executer("hors_sujet", {"insulte": False})
        assert r["dire"] == "Je suis là pour les commandes. Avec ceci ?"
        r = await m.executer("hors_sujet", {"insulte": True})
        assert r["raccrocher"] and r["dire"] == "Je vais raccrocher. Bonne journée !" and m.raccrocher_pour_abus

    asyncio.run(scenario())

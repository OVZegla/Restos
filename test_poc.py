"""Tests automatisés du POC sur la CARTE FICTIVE (menu.json) et un faux serveur OpenAI.

    python -m pytest -q test_poc.py

Ils vérifient les règles (panier, confirmation, anti-doublon, isolation, webhook, sécurité de
la page). Ils ne valident PAS la voix : voir LISEZ-MOI.md, « Essai réel au micro ».
Les contrôles du classeur Excel sont dans test_menu_excel.py.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import shutil
import sys
import sqlite3
import time
from datetime import datetime
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

ICI = Path(__file__).resolve().parent
sys.path.insert(0, str(ICI / "outils"))

import comptes  # noqa: E402
import cuisine  # noqa: E402
import reglages  # noqa: E402
from commande import (MoteurCommande, Service, analyser_confirmation, extraire_total, heure_parlee,  # noqa: E402
                      instructions, lire_heure, outils)
from faux_openai import CLE_VALIDE, FauxOpenAI  # noqa: E402
from menu import (Carte, PrixIllisible, depuis_catalogue, euros, euros_parle, prix_en_centimes,  # noqa: E402
                  valider_carte_maison)
from panier import ErreurPanier, Panier, chiffrer  # noqa: E402
from serveur import CLE_GESTION, creer_app, creer_app_webhook  # noqa: E402
from voix import Config, masquer, verifier_signature  # noqa: E402


# --------------------------------------------------------------------------- fixtures
@pytest.fixture
def dossier_fictif(tmp_path, monkeypatch):
    shutil.copy(ICI / "menu.json", tmp_path / "menu.json")
    monkeypatch.setenv("BASE_SQLITE", str(tmp_path / "test.db"))
    monkeypatch.delenv("MENU_XLSX", raising=False)
    return tmp_path


@pytest.fixture
def carte(dossier_fictif):
    c = Carte(dossier_fictif, env={})
    c.charger(forcer=True)
    return c


@pytest.fixture
def catalogue(carte):
    return carte.catalogue


def lancer(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- carte fictive
def test_carte_fictive_signalee(carte):
    r = carte.resume()
    assert r["fictive"] is True and r["type"] == "fictif"
    assert r["restaurant"] == "Friterie de la Place"
    assert r["nb_articles"] == 7 and r["nb_ruptures"] == 1


def test_prix_en_centimes():
    assert prix_en_centimes(4.5) == 450
    assert prix_en_centimes(6.9) == 690
    assert prix_en_centimes("4,50 €") == 450
    assert prix_en_centimes("3€50") == 350
    assert prix_en_centimes("12") == 1200
    for mauvais in (None, "", "  ", "?", "gratuit", 0, -1, "=D2+E2", 4.555, True):
        with pytest.raises(PrixIllisible):
            prix_en_centimes(mauvais)


def test_formats_euros():
    assert euros(830) == "8,30 €" and euros(1200) == "12,00 €"
    assert euros_parle(1200) == "12 euros" and euros_parle(930) == "9 euros 30" and euros_parle(150) == "1 euro 50"


# --------------------------------------------------------------------------- panier
def test_panier_variantes_options_et_total(catalogue):
    p = Panier(catalogue)
    p.ajouter("BURGER", 1, "menu", ["cheddar"], {"sauce": "andalouse", "boisson": "canette cola"})
    p.ajouter("FRITE", 2, "grande")
    p.ajouter("CANETTE", 1, choix="cola")
    assert p.total() == (950 + 80) + 2 * 350 + 180
    r = p.resume()
    assert r["lignes"][0]["designation"] == "Burger maison en menu + supplément cheddar (sauce andalouse, boisson : Canette cola)"
    # même article, même variante : les quantités s'additionnent
    p.ajouter("FRITE", 1, "grande")
    assert [l["quantite"] for l in p.lignes] == [1, 3, 1]


def test_panier_deux_tailles_meme_article(catalogue):
    p = Panier(catalogue)
    p.ajouter("FRITE", 1, "petite")
    p.ajouter("FRITE", 1, "grande")
    assert len(p.lignes) == 2 and p.total() == 250 + 350


def test_panier_refus(catalogue):
    p = Panier(catalogue)
    with pytest.raises(ErreurPanier, match="absent de la carte"):
        p.ajouter("SUSHI", 1)
    with pytest.raises(ErreurPanier, match="rupture"):
        p.ajouter("GAUFRE", 1)
    with pytest.raises(ErreurPanier, match="quelle version"):
        p.ajouter("FRITE", 1)  # taille obligatoire
    with pytest.raises(ErreurPanier, match="Quantité"):
        p.ajouter("EAU", 0)
    with pytest.raises(ErreurPanier, match="Quantité"):
        p.ajouter("EAU", 21)
    with pytest.raises(ErreurPanier, match="Quantité"):
        p.ajouter("EAU", 1.5)
    with pytest.raises(ErreurPanier, match="choix"):
        p.ajouter("CANETTE", 1)  # parfum obligatoire
    with pytest.raises(ErreurPanier, match="pas proposé"):
        p.ajouter("CANETTE", 1, choix="whisky")
    with pytest.raises(ErreurPanier, match="option"):
        p.ajouter("EAU", 1, options=["cheddar"])
    assert p.lignes == [] and p.total() == 0


def test_inclus_pas_facture_deux_fois(catalogue):
    p = Panier(catalogue)
    p.ajouter("MITRAILLETTE", 1, choix={"viande": "poulet", "sauce": "sans sauce"})
    with pytest.raises(ErreurPanier, match="inclut déjà"):
        p.ajouter("FRITE", 1, "petite")
    p.ajouter("FRITE", 1, "petite", en_plus_du_menu=True)  # le client la veut en plus
    assert p.total() == 700 + 250


def test_modifier_retirer_option_et_quantite(catalogue):
    p = Panier(catalogue)
    l = p.ajouter("BURGER", 2, "seul", ["bacon", "cheddar"], "ketchup")
    p.modifier(l["ligne"], retirer_options=["bacon"])
    assert p.total() == 2 * (650 + 80)
    p.modifier(l["ligne"], quantite=1)
    assert p.total() == 650 + 80
    p.modifier(l["ligne"], quantite=0)
    assert p.lignes == []


def test_sauce_comprise_et_boisson_du_menu(catalogue):
    p = Panier(catalogue)
    with pytest.raises(ErreurPanier, match="quelle sauce"):
        p.ajouter("BURGER", 1, "seul")
    with pytest.raises(ErreurPanier, match="quelle boisson"):
        p.ajouter("BURGER", 1, "menu", choix="andalouse")
    with pytest.raises(ErreurPanier, match="pas proposé"):
        p.ajouter("BURGER", 1, "seul", choix={"sauce": "moutarde"})
    l = p.ajouter("BURGER", 1, "seul", choix="Sauce Andalouse")  # la sauce comprise ne change pas le prix
    assert l["choix"] == {"sauce": "andalouse"} and l["prix_unitaire"] == 650
    m = p.ajouter("BURGER", 1, "menu", choix={"sauce": "sans sauce", "boisson": "eau plate 50 cl"})
    assert m["designation"] == "Burger maison en menu (sans sauce, boisson : Eau plate 50 cl)"
    # changer la sauce garde la boisson ; repasser « seul » retire la boisson du menu
    assert p.modifier(m["ligne"], choix={"sauce": "ketchup"})["choix"] == {"sauce": "ketchup", "boisson": "Eau plate 50 cl"}
    assert p.modifier(m["ligne"], variante="seul")["choix"] == {"sauce": "ketchup"}
    # pas de sauce demandée pour les frites ni les boissons
    p.ajouter("FRITE", 1, "petite")
    p.ajouter("EAU", 1)
    # « Vérifier une commande » chiffre sans exiger les choix (ils ne changent pas le prix)
    assert chiffrer(catalogue, [{"article_id": "BURGER", "variante": "menu"}])["total"] == 950


def test_regles_sauce_desactivables(dossier_fictif):
    c = Carte(dossier_fictif, env={"SAUCE_CATEGORIES": ""})
    cat = c.charger(forcer=True)
    assert cat["regles_comptoir"]["articles_avec_sauce"] == []
    Panier(cat).ajouter("BURGER", 1, "seul")


def test_propositions_commerciales_une_fois(catalogue, dossier_fictif):
    async def scenario():
        m = MoteurCommande("appel-v", "navigateur", catalogue, horloge=Horloge())
        await _dire(m, "u1", "Un burger maison seul, sauce andalouse.")
        s = await _outils(m, "r1", [("c1", "ajouter_article", {"article_id": "BURGER", "quantite": 1, "variante": "seul",
                                                               "choix": {"sauce": "andalouse"}})])
        r = _res(s, "c1")
        assert r["dire"] == "Oui, pas de problème. Vous le prenez en menu ?"
        assert "9,50 €" in r["infos_si_le_client_demande"] and "ligne=1" in r["si_oui"]
        assert [x["dire"] for x in r["si_non"]] == ["Avec ceci, une boisson ?", "Avec ceci ?"]
        await _lire(m, "r2", "Oui, pas de problème. Vous le prenez en menu ?")
        await _dire(m, "u2", "Non merci.")
        await _lire(m, "r3", "Avec ceci, une boisson ?")
        await _dire(m, "u3", "Non, mais un deuxième burger ketchup.")
        # deuxième burger : ni menu ni boisson reproposés (déjà dits), on passe à « Avec ceci ? »
        s = await _outils(m, "r4", [("c2", "ajouter_article", {"article_id": "BURGER", "quantite": 1, "variante": "seul",
                                                               "choix": {"sauce": "ketchup"}})])
        assert _res(s, "c2")["dire"] == "Très bien. Avec ceci ?" and "si_non" not in _res(s, "c2")
        # frites ajoutées : proposition de sauce (payante, article de la carte)
        s = await _outils(m, "r5", [("c4", "ajouter_article", {"article_id": "FRITE", "quantite": 1, "variante": "grande",
                                                               "en_plus_du_menu": True})])
        assert _res(s, "c4")["dire"] == "Très bien. Une sauce avec la frite ?"
        assert "50 centimes" in _res(s, "c4")["infos_si_le_client_demande"]
        # fin : boisson déjà proposée, pas de dessert disponible -> phrase de fin directe
        s = await _outils(m, "r6", [("c5", "terminer_commande", {})])
        assert _res(s, "c5")["dire"] == ("Parfait ! 1 Burger maison seul sauce andalouse, 1 Burger maison seul sauce "
                                         "ketchup et 1 Frite grande. Ça fera 16 euros 50 à régler au retrait. À bientôt !")

    lancer(scenario())


def test_sauce_demandee_sans_liste_et_une_seule_question(catalogue, dossier_fictif):
    async def scenario():
        m = MoteurCommande("appel-q", "navigateur", catalogue, horloge=Horloge())
        await _dire(m, "u1", "Un burger maison seul et une canette.")
        s = await _outils(m, "r1", [("c1", "ajouter_article", {"article_id": "BURGER", "quantite": 1, "variante": "seul"}),
                                    ("c2", "ajouter_article", {"article_id": "CANETTE", "quantite": 1})])
        r1, r2 = _res(s, "c1"), _res(s, "c2")
        assert r1["dire"] == "Oui, pas de problème. Et la sauce pour le Burger maison ?"
        assert "andalouse" not in r1["dire"] and "possibles" not in r1
        assert "dire" not in r2 and r2["question_suivante"] == "Cola, orange ou citron ?"
        await _dire(m, "u2", "Andalouse, et un coca.")
        s = await _outils(m, "r2", [("c3", "ajouter_article", {"article_id": "BURGER", "quantite": 1, "variante": "seul",
                                                               "sauce": "andalouse"}),
                                    ("c4", "ajouter_article", {"article_id": "CANETTE", "quantite": 1, "choix": "cola"})])
        # réponse à la question : on enchaîne sans « très bien », directement sur la proposition
        assert _res(s, "c4")["dire"] == "Vous le prenez en menu ?" or _res(s, "c4")["dire"].startswith("Pour le Burger")

    lancer(scenario())


def test_derniere_proposition_avant_la_fin(catalogue, dossier_fictif):
    async def scenario():
        cat = json.loads(json.dumps(catalogue))
        next(a for a in cat["articles"] if a["id"] == "GAUFRE")["disponible"] = True
        m = MoteurCommande("appel-d", "navigateur", cat, horloge=Horloge())
        await _dire(m, "u1", "Une petite frite, c'est tout.")
        s = await _outils(m, "r1", [("c2", "terminer_commande", {}),
                                    ("c1", "ajouter_article", {"article_id": "FRITE", "quantite": 1, "variante": "petite"})])
        assert "dire" not in _res(s, "c1")  # pas de « sauce avec la frite ? » : le client a dit c'est tout
        r = _res(s, "c2")
        assert r["pas_encore_fini"] and r["dire"] == "Avec ceci, je vous propose une boisson ou un dessert ?"
        assert "Gaufre au sucre 3,00 €" in r["infos_si_le_client_demande"]
        assert _meta(s) is None and m.recap is None
        await _dire(m, "u2", "Non merci.")
        s = await _outils(m, "r2", [("c3", "terminer_commande", {})])
        assert _res(s, "c3")["dire"] == "Parfait ! 1 Frite petite. Ça fera 2 euros 50 à régler au retrait. À bientôt !"
        assert _meta(s) == {"symps": f"final-{m.recap['cle']}"}

    lancer(scenario())


def test_chiffrer_sans_etat(catalogue):
    r = chiffrer(catalogue, [{"article_id": "FRITE", "variante": "grande", "quantite": 2},
                             {"article_id": "SUSHI", "quantite": 1}])
    assert r["total"] == 700 and len(r["erreurs"]) == 1


# --------------------------------------------------------------------------- analyse des réponses
@pytest.mark.parametrize("texte,attendu", [
    ("Oui.", "oui"), ("Oui, c'est bon.", "oui"), ("Ouais c'est parfait merci", "oui"), ("Je confirme", "oui"),
    ("C'est tout bon", "oui"), ("Oui oui c'est tout", "oui"),
    ("Oui, mais enlevez les frites", "correction"), ("Attendez, finalement une seule canette", "correction"),
    ("Non", "correction"), ("Oui et ajoutez une sauce", "correction"), ("Hmm…", "incertain"), ("", "incertain"),
])
def test_analyser_confirmation(texte, attendu):
    assert analyser_confirmation(texte) == attendu


@pytest.mark.parametrize("texte,montant", [
    ("Un burger et deux canettes. Total : 9 euros 30. Je valide ?", 930),
    ("Ça fait douze euros cinquante.", 1250),
    ("Le burger est à 6,50 €, la frite à 3,50 €, total 10,00 €.", 1000),
    ("Total : vingt-deux euros trente", 2230),
    ("C'est noté, numéro 3, total 8,30 €, à payer au retrait.", 830),
])
def test_extraire_total(texte, montant):
    r = extraire_total(texte)
    assert r["ambigu"] is False and r["montant"] == montant


def test_extraire_total_ambigu():
    assert extraire_total("Le burger 6 euros et la frite 3 euros.")["ambigu"] is True
    assert extraire_total("Merci, à bientôt !")["montant"] is None


# --------------------------------------------------------------------------- moteur : confirmation
class Horloge:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        self.t += 0.05
        return self.t


def ev(typ, **k):
    k["type"] = typ
    return k


async def _dire(m, item, texte):
    await m.recevoir(ev("input_audio_buffer.speech_started", item_id=item))
    await m.recevoir(ev("input_audio_buffer.speech_stopped", item_id=item))
    if texte is not None:
        await m.recevoir(ev("conversation.item.input_audio_transcription.completed", item_id=item, transcript=texte))


async def _outils(m, rid, appels, statut="completed"):
    await m.recevoir(ev("response.created", response={"id": rid}))
    sortie = [{"type": "function_call", "call_id": c, "name": n, "arguments": json.dumps(a)} for c, n, a in appels]
    return await m.recevoir(ev("response.done", response={"id": rid, "status": statut, "output": sortie}))


async def _lire(m, rid, texte, metadata=None, couper=None):
    await m.recevoir(ev("response.created", response={"id": rid, "metadata": metadata}))
    await m.recevoir(ev("output_audio_buffer.started", response_id=rid))
    if couper:
        await m.recevoir(ev("input_audio_buffer.speech_started", item_id=couper))
        await m.recevoir(ev("output_audio_buffer.cleared", response_id=rid))
        await m.recevoir(ev("response.done", response={"id": rid, "status": "cancelled", "output": []}))
        return
    await m.recevoir(ev("response.output_audio_transcript.done", response_id=rid, transcript=texte))
    await m.recevoir(ev("response.done", response={"id": rid, "status": "completed", "output": []}))
    await m.recevoir(ev("output_audio_buffer.stopped", response_id=rid))


def _meta(sorties):
    rc = [s for s in sorties if s["type"] == "response.create"]
    return (rc[-1].get("response") or {}).get("metadata") if rc else None


def _res(sorties, call_id):
    for s in sorties:
        if s.get("item", {}).get("call_id") == call_id:
            return json.loads(s["item"]["output"])
    raise AssertionError(call_id)


def test_scenario_complet_interruption_correction_fin(catalogue, dossier_fictif):
    async def scenario():
        m = MoteurCommande("appel-1", "navigateur", catalogue, horloge=Horloge())
        # Tour 1 : deux articles en une phrase + demande du total
        await _dire(m, "u1", "Un burger maison et deux canettes cola. Combien ça fait ?")
        s = await _outils(m, "r1", [("c1", "ajouter_article", {"article_id": "BURGER", "quantite": 1, "variante": "seul", "choix": {"sauce": "andalouse"}}),
                                    ("c2", "ajouter_article", {"article_id": "CANETTE", "quantite": 2, "choix": "cola"}),
                                    ("c3", "voir_panier", {})])
        assert _res(s, "c3")["dire"] == "Pour l'instant, ça fait 10 euros 10."
        assert "dire" not in _res(s, "c2")
        await _dire(m, "u2", "Non c'est tout.")
        s = await _outils(m, "r2", [("c4", "terminer_commande", {})])
        assert _res(s, "c4")["dire"].endswith("Ça fera 10 euros 10 à régler au retrait. À bientôt !")
        meta = _meta(s)
        assert meta == {"symps": f"final-{m.recap['cle']}"}
        # La phrase de fin est coupée par une correction : pas de ticket
        await _lire(m, "r3", "Parfait ! 1 Burger maison seul…", metadata=meta, couper="u3")
        await m.recevoir(ev("input_audio_buffer.speech_stopped", item_id="u3"))
        await m.recevoir(ev("conversation.item.input_audio_transcription.completed", item_id="u3",
                            transcript="Attendez, finalement une seule canette et ajoutez une grande frite."))
        assert m.recap["interrompu"] and not m.recap["complet"] and m.etat == "en_cours"
        assert cuisine.ticket_par_appel("appel-1") is None
        # terminer sans appliquer la correction : refusé
        s = await _outils(m, "r4", [("c5", "terminer_commande", {})])
        assert _res(s, "c5")["ok"] is False and "changement" in _res(s, "c5")["erreur"]
        # correction appliquée puis fin dans la même réponse
        s = await _outils(m, "r5", [("c6", "modifier_ligne", {"ligne": 2, "quantite": 1}),
                                    ("c7", "ajouter_article", {"article_id": "FRITE", "quantite": 1, "variante": "grande"}),
                                    ("c8", "terminer_commande", {})])
        assert m.panier.total() == 650 + 180 + 350
        fin = _res(s, "c8")["dire"]
        assert fin == ("Parfait ! 1 Burger maison seul sauce andalouse, 1 Canette cola et 1 Frite grande. "
                       "Ça fera 11 euros 80 à régler au retrait. À bientôt !")
        # Phrase de fin jouée en entier : ticket en cuisine
        await _lire(m, "r6", fin, metadata=_meta(s))
        t = cuisine.ticket_par_appel("appel-1")
        assert m.etat == "confirme" and t["total"] == 1180
        assert [(l["quantite"], l["article_id"]) for l in t["lignes"]] == [(1, "BURGER"), (1, "CANETTE"), (1, "FRITE")]
        assert m.montant_entendu()["montant"] == 1180 and m.montant_entendu()["source"] == "réponse finale"
        # Après la fin : plus de modification
        s = await _outils(m, "r7", [("c9", "ajouter_article", {"article_id": "EAU", "quantite": 1})])
        assert _res(s, "c9")["ok"] is False
        # Doublons : même event_id ignoré ; même call_id non ré-exécuté ; fin idempotente
        evt = ev("response.done", event_id="dup-1", response={"id": "r8", "status": "completed", "output": [
            {"type": "function_call", "call_id": "c10", "name": "terminer_commande", "arguments": "{}"}]})
        s1 = await m.recevoir(evt)
        s2 = await m.recevoir(dict(evt))
        assert s2 == [] and _res(s1, "c10")["deja_enregistree"] is True
        assert len(cuisine.tickets()) == 1
        assert m.cout_usd() >= 0

    lancer(scenario())


def test_merci_par_dessus_l_au_revoir(catalogue, dossier_fictif):
    async def scenario():
        m = MoteurCommande("appel-m", "navigateur", catalogue, horloge=Horloge())
        await _dire(m, "u1", "Une eau, c'est tout.")
        s = await _outils(m, "r1", [("c1", "ajouter_article", {"article_id": "EAU", "quantite": 1}),
                                    ("c2", "terminer_commande", {})])
        await _lire(m, "r2", "Parfait ! 1 Eau plate…", metadata=_meta(s), couper="u2")
        assert cuisine.tickets() == []
        await m.recevoir(ev("conversation.item.input_audio_transcription.completed", item_id="u2",
                            transcript="Merci, au revoir !"))
        assert m.etat == "confirme" and len(cuisine.tickets()) == 1

    lancer(scenario())


def test_raccrocher_avant_la_fin_et_nouvel_appel_vide(catalogue, dossier_fictif):
    async def scenario():
        m = MoteurCommande("appel-a", "navigateur", catalogue, horloge=Horloge())
        await _dire(m, "u1", "Une eau, c'est tout")
        s = await _outils(m, "r1", [("c1", "ajouter_article", {"article_id": "EAU", "quantite": 1}),
                                    ("c2", "terminer_commande", {})])
        m.terminer("raccroché")  # raccroche avant d'avoir entendu la phrase de fin
        assert m.etat == "abandonne"
        await _lire(m, "r2", "Parfait ! 1 Eau plate 50 cl. Ça fera 1 euro 80…", metadata=_meta(s))
        assert cuisine.tickets() == []
        m2 = MoteurCommande("appel-b", "navigateur", catalogue, horloge=Horloge())
        assert m2.panier.lignes == [] and m2.panier.total() == 0

    lancer(scenario())


def test_bruit_sans_paroles_coupe_la_reponse(catalogue, dossier_fictif):
    async def scenario():
        m = MoteurCommande("appel-t", "navigateur", catalogue, horloge=Horloge())
        await m.recevoir(ev("input_audio_buffer.speech_started", item_id="u1"))
        await m.recevoir(ev("input_audio_buffer.speech_stopped", item_id="u1"))
        await m.recevoir(ev("response.created", response={"id": "r1"}))
        await m.recevoir(ev("output_audio_buffer.started", response_id="r1"))
        s = await m.recevoir(ev("conversation.item.input_audio_transcription.completed", item_id="u1", transcript=" … "))
        assert s == [{"type": "response.cancel", "response_id": "r1"}, {"type": "output_audio_buffer.clear"}]
        assert not any(j["role"] == "client" for j in m.journal)
        # une vraie phrase ne coupe rien
        await m.recevoir(ev("input_audio_buffer.speech_started", item_id="u2"))
        await m.recevoir(ev("input_audio_buffer.speech_stopped", item_id="u2"))
        await m.recevoir(ev("response.created", response={"id": "r2"}))
        s = await m.recevoir(ev("conversation.item.input_audio_transcription.completed", item_id="u2", transcript="Une eau"))
        assert s == []

    lancer(scenario())


def test_reponse_annulee_avec_outil_non_executee(catalogue, dossier_fictif):
    async def scenario():
        m = MoteurCommande("appel-c", "navigateur", catalogue, horloge=Horloge())
        s = await _outils(m, "r1", [("c1", "ajouter_article", {"article_id": "EAU", "quantite": 1})], statut="cancelled")
        assert _res(s, "c1")["ok"] is False and m.panier.lignes == []
        assert not any(x["type"] == "response.create" for x in s)

    lancer(scenario())


def test_transfert_navigateur_et_telephone(catalogue, dossier_fictif):
    async def scenario():
        m = MoteurCommande("a", "navigateur", catalogue, horloge=Horloge())
        r = await m.executer("transferer_equipe", json.dumps({"raison": "allergie"}))
        assert r["ok"] is False and "ligne téléphonique" in r["message"] and m.transfert_demande is None
        t = MoteurCommande("b", "telephone", catalogue, horloge=Horloge(), transfert_possible=False)
        r = await t.executer("transferer_equipe", json.dumps({"raison": "allergie"}))
        assert r["ok"] is False and t.transfert_demande is None
        t2 = MoteurCommande("c", "telephone", catalogue, horloge=Horloge(), transfert_possible=True)
        r = await t2.executer("transferer_equipe", json.dumps({"raison": "allergie"}))
        assert r["ok"] is True and t2.transfert_demande == "allergie"

    lancer(scenario())


def test_instructions_contenu(catalogue):
    from commande import instructions
    txt = instructions(catalogue, "navigateur")
    assert "Bonjour" not in txt and "ne redis jamais bonjour" in txt  # la salutation est envoyée à part
    from commande import consigne_salutation
    assert "« Bonjour, ici l'assistante IA de Friterie de la Place. Qu'est-ce que je vous prépare ? »" in \
        consigne_salutation(catalogue)
    assert "frites, burgers, snacks, sandwichs, boissons" in txt and "pas de formule menu" not in txt
    assert "BURGER" in txt and "9,50 €" in txt and "EN RUPTURE" in txt
    assert "ligne téléphonique" in txt
    assert "transferer_equipe puis" in instructions(catalogue, "telephone")


# --------------------------------------------------------------------------- base cuisine
def test_ticket_unique_par_appel(dossier_fictif):
    lignes = [{"article_id": "EAU", "designation": "Eau", "quantite": 1, "sous_total": 180}]
    t1, c1 = cuisine.enregistrer_ticket("x", "navigateur", lignes, 180)
    t2, c2 = cuisine.enregistrer_ticket("x", "navigateur", lignes, 180)
    t3, _ = cuisine.enregistrer_ticket("y", "telephone", lignes, 180)
    assert c1 and not c2 and t1["id"] == t2["id"] and t3["numero"] == 2
    with pytest.raises(ValueError):
        cuisine.enregistrer_ticket("z", "navigateur", lignes, 999)


# --------------------------------------------------------------------------- webhook signé
def _signer(secret, wid, ts, corps):
    cle = base64.b64decode(secret[len("whsec_"):])
    return "v1," + base64.b64encode(hmac.new(cle, f"{wid}.{ts}.".encode() + corps, hashlib.sha256).digest()).decode()


SECRET = "whsec_" + base64.b64encode(b"secret-de-test-0123456789").decode()


def test_verifier_signature():
    corps = b'{"type":"realtime.call.incoming"}'
    ts = str(int(time.time()))
    ent = {"webhook-id": "wh_1", "webhook-timestamp": ts, "webhook-signature": _signer(SECRET, "wh_1", ts, corps)}
    assert verifier_signature(SECRET, ent, corps)
    assert not verifier_signature(SECRET, ent, corps + b" ")
    assert not verifier_signature(SECRET, dict(ent, **{"webhook-timestamp": str(int(time.time()) - 3600)}), corps)
    assert not verifier_signature("whsec_" + base64.b64encode(b"autre").decode(), ent, corps)


def test_masquer_secrets(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-proj-ABCDEFGHIJKLMNOP")
    s = masquer("clé sk-proj-ABCDEFGHIJKLMNOP et Bearer abcdefghijklmnop whsec_QUJDREVGR0g=")
    assert "ABCDEFGH" not in s and "abcdefghijkl" not in s and "QUJDREVGR0g" not in s


# --------------------------------------------------------------------------- serveur + faux OpenAI
async def _demarrer(dossier, faux: FauxOpenAI | None, **cfg):
    serveurs = []
    base = "http://127.0.0.1:1"
    if faux is not None:
        so = TestServer(faux.app())
        await so.start_server()
        serveurs.append(so)
        base = str(so.make_url("")).rstrip("/")
    role = cfg.pop("role", "admin")
    carte = Carte(dossier, env={})
    carte.charger(forcer=True)
    c = Config(cle=cfg.pop("cle", CLE_VALIDE), base_api=base, **cfg)
    app = creer_app(c, carte)
    client = TestClient(TestServer(app))
    await client.start_server()
    if role:
        if not any(u["identifiant"] == f"test-{role}" for u in comptes.liste()):
            comptes.creer(f"test-{role}", "motdepasse-test", role)
        r = await client.post("/api/connexion", json={"identifiant": f"test-{role}", "mot_de_passe": "motdepasse-test"},
                              headers=_h())
        assert r.status == 200, await r.text()
    return client, app, serveurs


async def _fermer(client, serveurs):
    await client.close()
    for s in serveurs:
        await s.close()


def _h():
    return {"Host": "localhost:8080"}


def test_page_sans_cle_et_demarrage_sans_twilio(dossier_fictif):
    async def scenario():
        client, app, sv = await _demarrer(dossier_fictif, None, cle="sk-proj-SECRET-NE-PAS-AFFICHER")
        try:
            for chemin in ("/", "/cuisine", "/static/app.js", "/api/etat", "/api/carte"):
                r = await client.get(chemin, headers=_h())
                assert r.status == 200, chemin
                assert "SECRET-NE-PAS-AFFICHER" not in await r.text()
            e = await (await client.get("/api/etat", headers=_h())).json()
            assert e["cle_configuree"] is True and e["telephone"]["webhook"] is False
            assert e["carte"]["fictive"] is True
            html = await (await client.get("/", headers=_h())).text()
            for libelle in ("Tester au micro", "Raccrocher", "Voir les tickets", "Vérifier une commande"):
                assert libelle in html
        finally:
            await _fermer(client, sv)

    lancer(scenario())


def test_garde_locale_tunnel_et_origine(dossier_fictif):
    async def scenario():
        client, app, sv = await _demarrer(dossier_fictif, None)
        try:
            assert (await client.get("/", headers={"Host": "abc.ngrok-free.app"})).status == 403
            assert (await client.get("/api/etat", headers={**_h(), "X-Forwarded-For": "1.2.3.4"})).status == 403
            r = await client.post("/api/session", data="v=0\r\n", headers={**_h(), "Origin": "https://evil.example",
                                                                         "Content-Type": "application/sdp"})
            assert r.status == 403
            r = await client.post("/api/verifier", json={"lignes": []}, headers={**_h(), "Origin": "http://localhost:8080"})
            assert r.status == 200
        finally:
            await _fermer(client, sv)

    lancer(scenario())


def test_session_sans_cle_message_clair(dossier_fictif):
    async def scenario():
        client, app, sv = await _demarrer(dossier_fictif, None, cle=None)
        try:
            r = await client.post("/api/session", data="v=0\r\n", headers={**_h(), "Content-Type": "application/sdp"})
            j = await r.json()
            assert r.status == 409 and j["code"] == "cle_absente" and ".env" in j["action"]
        finally:
            await _fermer(client, sv)

    lancer(scenario())


@pytest.mark.parametrize("statut,corps,code,mot", [
    (401, {"error": {"code": "invalid_api_key", "message": "Incorrect API key provided: sk-abc***xyz"}}, "invalid_api_key", "Clé API"),
    (429, {"error": {"code": "insufficient_quota", "message": "You exceeded your current quota"}}, "insufficient_quota", "Quota"),
    (404, {"error": {"code": "model_not_found", "message": "The model `gpt-realtime-2.1-mini` does not exist"}}, "model_not_found", "gpt-realtime-2.1-mini"),
])
def test_erreurs_openai_traduites(dossier_fictif, statut, corps, code, mot):
    async def scenario():
        faux = FauxOpenAI()
        faux.erreur_creation = (statut, corps)
        client, app, sv = await _demarrer(dossier_fictif, faux)
        try:
            r = await client.post("/api/session", data="v=0\r\n", headers={**_h(), "Content-Type": "application/sdp"})
            j = await r.json()
            assert r.status == 502 and j["code"] == code and mot in j["erreur"] and j["action"]
            assert "sk-abc" not in json.dumps(j)
            assert faux.requetes == []  # aucun autre modèle tenté
        finally:
            await _fermer(client, sv)

    lancer(scenario())


def test_parcours_navigateur_complet_via_faux_openai(dossier_fictif):
    """SDP -> /v1/realtime/calls (multipart) -> Location -> WebSocket call_id -> outils -> ticket -> cuisine."""
    async def scenario():
        faux = FauxOpenAI()
        client, app, sv = await _demarrer(dossier_fictif, faux)
        try:
            r = await client.post("/api/session", data="v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\n",
                                  headers={**_h(), "Content-Type": "application/sdp"})
            assert r.status == 200 and (await r.text()).startswith("v=0")
            appel_id = r.headers["X-Appel-Id"]
            session = faux.requetes[0][2]
            assert session["model"] == "gpt-realtime-2.1-mini" and session["audio"]["output"]["voice"] == "marin"
            assert session["audio"]["input"]["transcription"]["model"] == "gpt-transcribe"
            assert {t["name"] for t in session["tools"]} >= {"ajouter_article", "terminer_commande"}
            canal = faux.canaux["rtc_test_1"]
            await asyncio.wait_for(canal.connecte.wait(), 3)
            await canal.reponse_vocale("r0", "Bonjour, ici l'assistante IA de Friterie de la Place.")
            await canal.client_dit("u1", "Deux grandes frites et une eau.")
            await canal.appels_outils("r1", [("c1", "ajouter_article", {"article_id": "FRITE", "quantite": 2, "variante": "grande"}),
                                             ("c2", "ajouter_article", {"article_id": "EAU", "quantite": 1})])
            rc = await canal.attendre(lambda e: e.get("type") == "response.create")
            et = await (await client.get(f"/api/appels/{appel_id}", headers=_h())).json()
            assert et["panier"]["total"] == 880 and et["statut"] in ("ecoute", "reflexion", "assistante_parle", "client_parle")
            assert canal.sorties_outils()["c2"]["dire"] == "Oui, pas de problème. Une sauce avec la frite ?"
            await canal.reponse_vocale("r2", "Oui, pas de problème. Une sauce avec la frite ?")
            await canal.client_dit("u2", "Non merci, c'est tout.")
            await canal.appels_outils("r3", [("c4", "terminer_commande", {})])
            rc = await canal.attendre(lambda e: e.get("type") == "response.create" and e.get("response"))
            await canal.reponse_vocale("r4", canal.sorties_outils()["c4"]["dire"], metadata=rc["response"]["metadata"])
            # le même response.done rejoué ne crée rien de plus
            await canal.appels_outils("r3", [("c4", "terminer_commande", {})])
            await asyncio.sleep(0.2)
            tk = await (await client.get("/api/tickets", headers=_h())).json()
            assert len(tk["tickets"]) == 1 and tk["tickets"][0]["total"] == 880
            et = await (await client.get(f"/api/appels/{appel_id}", headers=_h())).json()
            assert et["ticket"]["numero"] == 1 and et["entendu"]["montant"] == 880
            assert et["latences_ms"] and et["cout_usd"] > 0
            r = await client.post(f"/api/appels/{appel_id}/raccrocher", headers=_h())
            assert r.status == 200
            await asyncio.sleep(0.2)
            assert faux.actions("hangup") and canal.ferme.is_set()
            appels = await (await client.get("/api/appels", headers=_h())).json()
            assert appels["appels"][0]["statut"] == "commande confirmée" and appels["appels"][0]["cout_usd"] > 0
        finally:
            await _fermer(client, sv)

    lancer(scenario())


def test_isolation_deux_appels_et_limite(dossier_fictif):
    async def scenario():
        faux = FauxOpenAI()
        client, app, sv = await _demarrer(dossier_fictif, faux, max_appels=2)
        try:
            ids = []
            for _ in range(2):
                r = await client.post("/api/session", data="v=0\r\n", headers={**_h(), "Content-Type": "application/sdp"})
                ids.append(r.headers["X-Appel-Id"])
            r = await client.post("/api/session", data="v=0\r\n", headers={**_h(), "Content-Type": "application/sdp"})
            assert r.status == 409 and (await r.json())["code"] == "capacite"
            c1, c2 = faux.canaux["rtc_test_1"], faux.canaux["rtc_test_2"]
            await asyncio.wait_for(asyncio.gather(c1.connecte.wait(), c2.connecte.wait()), 3)
            await c1.appels_outils("r1", [("c1", "ajouter_article", {"article_id": "EAU", "quantite": 3})])
            await c2.appels_outils("r1", [("c1", "ajouter_article", {"article_id": "FRITE", "quantite": 1, "variante": "petite"})])
            await asyncio.sleep(0.2)
            e1 = await (await client.get(f"/api/appels/{ids[0]}", headers=_h())).json()
            e2 = await (await client.get(f"/api/appels/{ids[1]}", headers=_h())).json()
            assert e1["panier"]["total"] == 540 and e2["panier"]["total"] == 250
            # raccrocher le premier libère une place ; aucun ticket pour les paniers abandonnés
            await client.post(f"/api/appels/{ids[0]}/raccrocher", headers=_h())
            await asyncio.sleep(0.2)
            r = await client.post("/api/session", data="v=0\r\n", headers={**_h(), "Content-Type": "application/sdp"})
            assert r.status == 200
            nouveau = (await (await client.get(f"/api/appels/{r.headers['X-Appel-Id']}", headers=_h())).json())
            assert nouveau["panier"]["lignes"] == []
            assert (await (await client.get("/api/tickets", headers=_h())).json())["tickets"] == []
        finally:
            await _fermer(client, sv)

    lancer(scenario())


def test_duree_maximale_raccroche(dossier_fictif):
    async def scenario():
        faux = FauxOpenAI()
        client, app, sv = await _demarrer(dossier_fictif, faux, duree_max_s=1)
        try:
            r = await client.post("/api/session", data="v=0\r\n", headers={**_h(), "Content-Type": "application/sdp"})
            await asyncio.sleep(1.6)
            e = await (await client.get(f"/api/appels/{r.headers['X-Appel-Id']}", headers=_h())).json()
            assert e["statut"] == "termine" and faux.actions("hangup")
        finally:
            await _fermer(client, sv)

    lancer(scenario())


def test_sip_webhook_signe_accept_transfert(dossier_fictif):
    async def scenario():
        faux = FauxOpenAI()
        client, app, sv = await _demarrer(dossier_fictif, faux, secret_webhook=SECRET, numero_equipe="+33612345678")
        wh = TestClient(TestServer(creer_app_webhook(app[CLE_GESTION])))
        await wh.start_server()
        try:
            corps = json.dumps({"object": "event", "id": "evt_1", "type": "realtime.call.incoming", "data": {
                "call_id": "rtc_sip_1", "sip_headers": [{"name": "From", "value": "sip:+33611223344@pstn.twilio.com"}]}}).encode()
            ts = str(int(time.time()))
            ent = {"webhook-id": "wh_a", "webhook-timestamp": ts, "webhook-signature": _signer(SECRET, "wh_a", ts, corps),
                   "Content-Type": "application/json"}
            assert (await wh.post("/webhook", data=corps, headers={**ent, "webhook-signature": "v1,faux"})).status == 400
            assert (await wh.post("/webhook", data=corps, headers=ent)).status == 200
            assert (await wh.post("/webhook", data=corps, headers=ent)).status == 200  # livraison en double
            await asyncio.sleep(0.3)
            assert len(faux.actions("accept")) == 1
            acc = faux.actions("accept")[0][2]
            assert acc["type"] == "realtime" and acc["model"] == "gpt-realtime-2.1-mini" and "transferer_equipe puis" in acc["instructions"]
            canal = faux.canaux["rtc_sip_1"]
            await asyncio.wait_for(canal.connecte.wait(), 3)
            await canal.attendre(lambda e: e.get("type") == "response.create")  # salutation
            await canal.client_dit("u1", "Je suis allergique aux arachides, je peux parler à quelqu'un ?")
            await canal.appels_outils("r1", [("c1", "transferer_equipe", {"raison": "allergie"})])
            await canal.reponse_vocale("r2", "Je vous passe l'équipe.")
            await asyncio.sleep(1.2)
            refer = faux.actions("refer")
            assert refer and refer[0][2] == {"target_uri": "tel:+33612345678"}
            assert cuisine.tickets() == []
            assert not faux.actions("hangup")  # transfert : pas de raccrochage automatique
            # la page locale ne passe pas par le port du webhook
            assert (await wh.get("/")).status in (404, 405)
        finally:
            await wh.close()
            await _fermer(client, sv)

    lancer(scenario())


def test_webhook_sans_secret_desactive(dossier_fictif):
    async def scenario():
        faux = FauxOpenAI()
        client, app, sv = await _demarrer(dossier_fictif, faux)
        wh = TestClient(TestServer(creer_app_webhook(app[CLE_GESTION])))
        await wh.start_server()
        try:
            r = await wh.post("/webhook", data=b"{}")
            assert r.status == 503 and faux.actions("accept") == []
        finally:
            await wh.close()
            await _fermer(client, sv)

    lancer(scenario())


def test_diagnostic_modeles(dossier_fictif):
    async def scenario():
        faux = FauxOpenAI()
        client, app, sv = await _demarrer(dossier_fictif, faux)
        try:
            d = await (await client.get("/api/diagnostic", headers=_h())).json()
            assert d["ok"] and d["modeles"]["gpt-transcribe"] == "accessible"
        finally:
            await _fermer(client, sv)
        faux = FauxOpenAI()
        client, app, sv = await _demarrer(dossier_fictif, faux, modele="gpt-realtime-inexistant")
        try:
            d = await (await client.get("/api/diagnostic", headers=_h())).json()
            assert not d["ok"] and "gpt-realtime-inexistant" in d["erreur"]
        finally:
            await _fermer(client, sv)

    lancer(scenario())


def test_parametres_sauce_et_boisson(catalogue):
    m = MoteurCommande("appel-p", "navigateur", catalogue)
    r = lancer(m.executer("ajouter_article", {"article_id": "MITRAILLETTE", "quantite": 1, "choix": "poulet",
                                              "sauce": "samouraï"}))
    assert r["ok"] and m.panier.lignes[0]["choix"] == {"viande": "poulet", "sauce": "samouraï"}
    r = lancer(m.executer("ajouter_article", {"article_id": "BURGER", "quantite": 1, "variante": "menu",
                                              "sauce": "ketchup", "boisson": "canette orange"}))
    assert r["ok"] and m.panier.lignes[1]["designation"] == "Burger maison en menu (sauce ketchup, boisson : Canette orange)"
    r = lancer(m.executer("modifier_ligne", {"ligne": 2, "sauce": "andalouse"}))
    assert m.panier.lignes[1]["choix"] == {"sauce": "andalouse", "boisson": "Canette orange"}


def test_telephone_raccroche_apres_au_revoir(dossier_fictif):
    """Au téléphone, la ligne est libérée dès que l'au revoir est joué (minutes Twilio économisées)."""
    async def scenario():
        faux = FauxOpenAI()
        client, app, sv = await _demarrer(dossier_fictif, faux, secret_webhook=SECRET)
        wh = TestClient(TestServer(creer_app_webhook(app[CLE_GESTION])))
        await wh.start_server()
        try:
            corps = json.dumps({"object": "event", "id": "evt_2", "type": "realtime.call.incoming",
                                "data": {"call_id": "rtc_sip_2", "sip_headers": []}}).encode()
            ts = str(int(time.time()))
            ent = {"webhook-id": "wh_b", "webhook-timestamp": ts, "webhook-signature": _signer(SECRET, "wh_b", ts, corps),
                   "Content-Type": "application/json"}
            assert (await wh.post("/webhook", data=corps, headers=ent)).status == 200
            await asyncio.sleep(0.3)
            canal = faux.canaux["rtc_sip_2"]
            await asyncio.wait_for(canal.connecte.wait(), 3)
            await canal.attendre(lambda e: e.get("type") == "response.create")
            await canal.client_dit("u1", "Une eau, c'est tout.")
            await canal.appels_outils("r1", [("c1", "ajouter_article", {"article_id": "EAU", "quantite": 1}),
                                             ("c2", "terminer_commande", {})])
            rc = await canal.attendre(lambda e: e.get("type") == "response.create" and e.get("response"))
            fin = canal.sorties_outils()["c2"]["dire"]
            assert fin == "Parfait ! 1 Eau plate 50 cl. Ça fera 1 euro 80 à régler au retrait. À bientôt !"
            assert not faux.actions("hangup")
            await canal.reponse_vocale("r2", fin, metadata=rc["response"]["metadata"])
            await asyncio.sleep(2.2)
            assert len(faux.actions("hangup")) == 1 and len(cuisine.tickets()) == 1
        finally:
            await wh.close()
            await _fermer(client, sv)

    lancer(scenario())


def test_trolls_raccroches_au_telephone(dossier_fictif):
    """Deux insultes : réponse courte, puis l'appel est raccroché (plus de minutes ni de jetons gaspillés)."""
    async def scenario():
        faux = FauxOpenAI()
        client, app, sv = await _demarrer(dossier_fictif, faux, secret_webhook=SECRET)
        wh = TestClient(TestServer(creer_app_webhook(app[CLE_GESTION])))
        await wh.start_server()
        try:
            corps = json.dumps({"object": "event", "id": "evt_3", "type": "realtime.call.incoming",
                                "data": {"call_id": "rtc_sip_3", "sip_headers": []}}).encode()
            ts = str(int(time.time()))
            ent = {"webhook-id": "wh_c", "webhook-timestamp": ts, "webhook-signature": _signer(SECRET, "wh_c", ts, corps),
                   "Content-Type": "application/json"}
            assert (await wh.post("/webhook", data=corps, headers=ent)).status == 200
            await asyncio.sleep(0.3)
            canal = faux.canaux["rtc_sip_3"]
            await asyncio.wait_for(canal.connecte.wait(), 3)
            await canal.attendre(lambda e: e.get("type") == "response.create")
            await canal.client_dit("u1", "Gros mot.")
            await canal.appels_outils("r1", [("c1", "hors_sujet", {"insulte": True})])
            await canal.attendre(lambda e: e.get("type") == "response.create")
            assert canal.sorties_outils()["c1"]["dire"].startswith("On reste poli")
            await canal.reponse_vocale("r2", canal.sorties_outils()["c1"]["dire"])
            await canal.client_dit("u2", "Encore un gros mot.")
            await canal.appels_outils("r3", [("c2", "hors_sujet", {"insulte": True})])
            rc = await canal.attendre(lambda e: e.get("type") == "response.create" and e.get("response"))
            assert rc["response"]["metadata"] == {"symps": "abus"}
            assert not faux.actions("hangup")
            await canal.reponse_vocale("r4", "Je vais raccrocher. Bonne journée !", metadata=rc["response"]["metadata"])
            await asyncio.sleep(1.5)
            assert len(faux.actions("hangup")) == 1 and cuisine.tickets() == []
        finally:
            await wh.close()
            await _fermer(client, sv)

    lancer(scenario())


# --------------------------------------------------------------------------- nom, heure de retrait, livraison
SOIR = datetime(2026, 12, 4, 19, 32)


def test_heures_parlees_et_lues():
    assert heure_parlee(datetime(2026, 1, 1, 19, 50)) == "19 heures 50"
    assert heure_parlee(datetime(2026, 1, 1, 20, 0)) == "20 heures"
    assert heure_parlee(datetime(2026, 1, 1, 12, 15)) == "midi 15"
    assert heure_parlee(datetime(2026, 1, 1, 1, 0)) == "1 heure"
    assert lire_heure("20:30", SOIR).strftime("%H:%M") == "20:30"
    assert lire_heure("20h", SOIR).strftime("%H:%M") == "20:00"
    assert lire_heure("8h30", SOIR).strftime("%H:%M") == "20:30"  # le soir : 8h30 = 20h30
    for mauvais in ("", "demain", "25:00", "19:00", "7h"):  # illisible ou déjà passé
        assert lire_heure(mauvais, SOIR) is None, mauvais


def test_service_depuis_env_et_outils():
    sv = Config.depuis_env({}).service
    assert (sv.demander_nom, sv.delai_retrait_min, sv.livraison) == (True, 15, False)
    sv = Config.depuis_env({"DEMANDER_NOM": "0", "DELAI_RETRAIT_MIN": "0", "LIVRAISON": "1",
                            "DELAI_LIVRAISON_MIN": "35"}).service
    assert (sv.demander_nom, sv.delai_retrait_min, sv.livraison, sv.delai_livraison_min) == (False, 0, True, 35)
    assert Config.depuis_env({"MODES": "livraison,sur_place"}).service.modes == ("sur_place", "livraison")
    terminer = lambda o: next(x for x in o if x["name"] == "terminer_commande")["parameters"]["properties"]  # noqa: E731
    assert set(terminer(outils(Service()))) == {"nom", "heure"}
    assert set(terminer(outils(Service(modes=("emporter", "livraison"))))) == {"nom", "heure", "mode", "adresse"}
    assert set(terminer(outils(Service(modes=("sur_place", "emporter"))))) == {"nom", "heure", "mode"}
    assert set(terminer(outils(Service()))) == {"nom", "heure"}  # la liste partagée n'a pas été modifiée


def test_consignes_selon_le_service(catalogue):
    assert "À emporter" not in instructions(catalogue, "telephone", Service())
    i = instructions(catalogue, "telephone", Service(demander_nom=True))
    assert "dernière question (nom)" in i and "en livraison" not in i.split("Carte de")[0]
    i = instructions(catalogue, "telephone", Service(demander_nom=True, modes=("emporter", "livraison")))
    assert "à emporter ou en livraison" in i and "(mode, adresse, nom)" in i


def test_nom_et_heure_de_retrait(catalogue, dossier_fictif):
    async def scenario():
        m = MoteurCommande("appel-n", "telephone", catalogue, horloge=Horloge(), client="+33600000000",
                           service=Service(demander_nom=True, delai_retrait_min=15), horloge_murale=lambda: SOIR)
        await _dire(m, "u1", "Une eau, c'est tout.")
        s = await _outils(m, "r1", [("c1", "ajouter_article", {"article_id": "EAU", "quantite": 1}),
                                    ("c2", "terminer_commande", {})])
        r = _res(s, "c2")
        assert r["pas_encore_fini"] and r["dire"] == "À quel nom ?" and m.recap is None and _meta(s) is None
        await _lire(m, "r2", "À quel nom ?")
        await _dire(m, "u2", "Plutôt au nom de Dupont.")  # « plutôt » : pas une correction du panier ici
        s = await _outils(m, "r3", [("c3", "terminer_commande", {"nom": "Dupont."})])
        fin = _res(s, "c3")["dire"]
        assert fin == ("Parfait ! 1 Eau plate 50 cl. Ce sera prêt vers 19 heures 50, au nom de Dupont. "
                       "Ça fera 1 euro 80 à régler au retrait. À bientôt !")
        await _lire(m, "r4", fin, metadata=_meta(s))
        t = cuisine.ticket_par_appel("appel-n")
        assert (t["nom"], t["mode"], t["heure_prevue"], t["adresse"], t["client"]) == \
            ("Dupont", "emporter", "19:50", None, "+33600000000")
        assert m.montant_entendu()["montant"] == 180 and m.etape() == "commande"

    lancer(scenario())


def test_heure_demandee_par_le_client(catalogue, dossier_fictif):
    async def scenario():
        sv = Service(demander_nom=True, delai_retrait_min=15)
        m = MoteurCommande("appel-h", "navigateur", catalogue, horloge=Horloge(), service=sv, horloge_murale=lambda: SOIR)
        await _dire(m, "u1", "Une eau pour 20h30 au nom de Martin, c'est tout.")
        s = await _outils(m, "r1", [("c1", "ajouter_article", {"article_id": "EAU", "quantite": 1}),
                                    ("c2", "terminer_commande", {"nom": "Martin", "heure": "20:30"})])
        assert "Ce sera prêt pour 20 heures 30, au nom de Martin." in _res(s, "c2")["dire"]
        assert m.recap["heure_prevue"] == "20:30"
        # trop tôt pour la cuisine : on annonce l'heure possible
        s = await _outils(m, "r2", [("c3", "terminer_commande", {"heure": "19:35"})])
        assert "Ce sera prêt au plus tôt vers 19 heures 50, au nom de Martin." in _res(s, "c3")["dire"]
        # sans nom demandé et sans délai : pas de phrase en plus
        m2 = MoteurCommande("appel-h2", "navigateur", catalogue, horloge=Horloge(), service=Service())
        await _dire(m2, "u1", "Une eau, c'est tout.")
        s = await _outils(m2, "r1", [("c1", "ajouter_article", {"article_id": "EAU", "quantite": 1}),
                                     ("c2", "terminer_commande", {})])
        assert _res(s, "c2")["dire"] == "Parfait ! 1 Eau plate 50 cl. Ça fera 1 euro 80 à régler au retrait. À bientôt !"

    lancer(scenario())


def test_livraison_adresse_nom_et_correction(catalogue, dossier_fictif):
    async def scenario():
        sv = Service(demander_nom=True, delai_retrait_min=15, modes=("emporter", "livraison"), delai_livraison_min=40)
        m = MoteurCommande("appel-l", "telephone", catalogue, horloge=Horloge(), service=sv, horloge_murale=lambda: SOIR)
        await _dire(m, "u1", "Une eau, c'est tout.")
        s = await _outils(m, "r1", [("c1", "ajouter_article", {"article_id": "EAU", "quantite": 1}),
                                    ("c2", "terminer_commande", {})])
        assert _res(s, "c2")["dire"] == "À emporter ou en livraison ?"
        await _dire(m, "u2", "En livraison.")
        s = await _outils(m, "r2", [("c3", "terminer_commande", {"mode": "livraison"})])
        assert _res(s, "c3")["dire"] == "Quelle est l'adresse de livraison ?"
        assert m.etape() == "infos_client"
        await _dire(m, "u3", "12 rue des Lilas à Lille.")
        s = await _outils(m, "r3", [("c4", "terminer_commande", {"adresse": "12 rue des Lilas, Lille"})])
        assert _res(s, "c4")["dire"] == "À quel nom ?"
        await _dire(m, "u4", "Durand.")
        s = await _outils(m, "r4", [("c5", "terminer_commande", {"nom": "Durand"})])
        fin = _res(s, "c5")["dire"]
        assert fin == ("Parfait ! 1 Eau plate 50 cl. Livraison vers 20 heures 15 au 12 rue des Lilas, Lille, "
                       "au nom de Durand. Ça fera 1 euro 80 à régler à la livraison. À bientôt !")
        # le client corrige son nom pendant la phrase de fin : pas de ticket, nouvelle phrase
        meta1 = _meta(s)
        await _lire(m, "r5", fin, metadata=meta1, couper="u5")
        await _dire(m, "u5", "Non, Durant avec un T.")
        assert cuisine.ticket_par_appel("appel-l") is None
        s = await _outils(m, "r6", [("c6", "terminer_commande", {"nom": "Durant"})])
        fin2 = _res(s, "c6")["dire"]
        assert "au nom de Durant" in fin2 and _meta(s) != meta1
        await _lire(m, "r7", fin2, metadata=_meta(s))
        t = cuisine.ticket_par_appel("appel-l")
        assert (t["nom"], t["mode"], t["adresse"], t["heure_prevue"]) == ("Durant", "livraison", "12 rue des Lilas, Lille", "20:15")
        assert m.montant_entendu()["montant"] == 180

    lancer(scenario())


# --------------------------------------------------------------------------- tableau de bord
def test_etapes_d_abandon(catalogue, dossier_fictif):
    async def scenario():
        m = MoteurCommande("e1", "telephone", catalogue, horloge=Horloge())
        assert m.etape() == "sans_parole"
        await _dire(m, "u1", "Bonjour, vous êtes ouverts ?")
        assert m.etape() == "panier_vide"
        await _outils(m, "r1", [("c1", "ajouter_article", {"article_id": "EAU", "quantite": 1})])
        assert m.etape() == "en_commande"
        await _outils(m, "r2", [("c2", "terminer_commande", {})])
        assert m.etape() == "phrase_de_fin"

    lancer(scenario())


def test_statistiques(dossier_fictif):
    jour = datetime.now().strftime("%Y-%m-%d")
    lignes = [{"ligne": 1, "article_id": "EAU", "nom": "Eau plate", "designation": "Eau plate 50 cl", "quantite": 2,
               "sous_total": 360}]
    for i, (canal, etape, cout, duree) in enumerate([("telephone", "commande", 0.04, 90), ("telephone", "panier_vide", 0.01, 20),
                                                    ("navigateur", "commande", 0.05, 110), ("telephone", "infos_client", 0.03, 60)]):
        cuisine.debut_appel(f"s{i}", canal)
        if etape == "commande":
            cuisine.enregistrer_ticket(f"s{i}", canal, lignes, 360, nom="Dupont",
                                       mode="livraison" if i == 2 else "emporter", heure_prevue="19:50")
        cuisine.maj_appel(f"s{i}", fin=jour + "T19:40:00", statut="terminé", duree_s=duree, cout_usd=cout,
                          etape=etape, latences_ms=[700, 900])
    cuisine.debut_appel("s9", "telephone")  # appel en cours
    st = cuisine.statistiques(1)
    assert (st["appels"], st["en_cours"], st["termines"], st["commandes"]) == (5, 1, 4, 2)
    assert st["taux_commande"] == 0.5 and st["chiffre_affaires"] == 720 and st["panier_moyen"] == 360
    assert st["cout_total_usd"] == 0.13 and st["cout_par_commande_usd"] == 0.065
    assert st["duree_moyenne_s"] == 70 and st["duree_moyenne_commande_s"] == 100
    assert st["canaux"] == {"telephone": 4, "navigateur": 1} and st["modes"] == {"emporter": 1, "livraison": 1}
    assert {e["etape"]: e["nombre"] for e in st["etapes"]} == {"commande": 2, "panier_vide": 1, "infos_client": 1}
    assert st["articles"] == [{"nom": "Eau plate", "quantite": 4, "ventes": 720}]
    assert sum(h["appels"] for h in st["heures"]) == 5 and sum(h["commandes"] for h in st["heures"]) == 2
    assert st["latence_mediane_ms"] == 900 and len(st["derniers"]) == 5
    assert st["derniers"][0]["etape"] == "en_cours"
    assert any(d["nom"] == "Dupont" and d["ticket"] for d in st["derniers"])


def test_ancienne_base_migree(tmp_path):
    chemin = tmp_path / "ancienne.db"
    c = sqlite3.connect(chemin)
    c.executescript("""CREATE TABLE tickets (id INTEGER PRIMARY KEY AUTOINCREMENT, appel_id TEXT NOT NULL UNIQUE,
        jour TEXT NOT NULL, numero INTEGER NOT NULL, canal TEXT NOT NULL, cree_le TEXT NOT NULL, lignes TEXT NOT NULL,
        total INTEGER NOT NULL, carte TEXT, client TEXT, statut TEXT NOT NULL DEFAULT 'à préparer', confirmation TEXT,
        UNIQUE(jour, numero));
        CREATE TABLE appels (appel_id TEXT PRIMARY KEY, canal TEXT NOT NULL, debut TEXT NOT NULL, fin TEXT,
        statut TEXT NOT NULL, duree_s REAL, cout_usd REAL, usage TEXT, latences_ms TEXT, ticket_numero INTEGER, erreur TEXT);
        INSERT INTO tickets(appel_id,jour,numero,canal,cree_le,lignes,total) VALUES('vieux','2026-12-03',1,'telephone',
        '2026-12-03T12:00:00','[]',500);""")
    c.commit()
    c.close()
    t = cuisine.tickets(chemin=chemin)
    assert t[0]["total"] == 500 and t[0]["nom"] is None
    cuisine.enregistrer_ticket("neuf", "telephone", [{"sous_total": 200}], 200, nom="Léa", chemin=chemin)
    assert cuisine.ticket_par_appel("neuf", chemin=chemin)["nom"] == "Léa"


def test_api_statistiques_et_service(dossier_fictif):
    async def scenario():
        client, app, sv = await _demarrer(dossier_fictif, None, service=Service(demander_nom=True, modes=("emporter", "livraison")))
        try:
            st = await (await client.get("/api/statistiques?jours=7", headers=_h())).json()
            assert st["periode"]["jours"] == 7 and st["appels"] == 0 and st["taux_commande"] is None
            e = await (await client.get("/api/etat", headers=_h())).json()
            assert "livraison" in e["service"]["modes"] and "livraison en 40 min" in e["service"]["resume"]
            r = await client.get("/api/statistiques", headers={"Host": "x.trycloudflare.com"})
            assert r.status == 403  # privé même derrière un tunnel
        finally:
            await _fermer(client, sv)

    lancer(scenario())


def test_sur_place_et_mode_refuse(catalogue, dossier_fictif):
    async def scenario():
        sv = Service(delai_retrait_min=10, modes=("sur_place", "emporter"))
        m = MoteurCommande("appel-sp", "telephone", catalogue, horloge=Horloge(), service=sv, horloge_murale=lambda: SOIR)
        await _dire(m, "u1", "Une eau, c'est tout.")
        s = await _outils(m, "r1", [("c1", "ajouter_article", {"article_id": "EAU", "quantite": 1}),
                                    ("c2", "terminer_commande", {})])
        assert _res(s, "c2")["dire"] == "Sur place ou à emporter ?"
        await _dire(m, "u2", "Vous livrez ?")
        s = await _outils(m, "r2", [("c3", "terminer_commande", {"mode": "livraison"})])
        assert _res(s, "c3")["dire"] == "Désolée, nous ne livrons pas. Sur place ou à emporter ?"
        await _dire(m, "u3", "Sur place alors.")
        s = await _outils(m, "r3", [("c4", "terminer_commande", {"mode": "sur_place"})])
        assert _res(s, "c4")["dire"] == ("Parfait ! 1 Eau plate 50 cl. Ce sera prêt vers 19 heures 45. "
                                         "Ça fera 1 euro 80 à régler au comptoir. À bientôt !")
        assert m.recap["mode"] == "sur_place"
        i = instructions(catalogue, "telephone", sv)
        assert "Pas de livraison" in i and "Sur place : les commandes" not in i

    lancer(scenario())


# --------------------------------------------------------------------------- comptes, rôles, réglages, carte modifiable
def test_comptes_mots_de_passe_et_limite(dossier_fictif):
    u = comptes.creer("patron", "motdepasse-1", "admin", "Chez Toto (admin)")
    assert u["role"] == "admin" and comptes.nombre() == 1
    stocke = cuisine.connexion().execute("SELECT mdp FROM utilisateurs").fetchone()[0]
    assert "motdepasse-1" not in stocke and stocke.startswith("pbkdf2_sha256$")
    with pytest.raises(ValueError):
        comptes.creer("Patron", "autre-mdp-123", "admin")  # identifiant déjà pris (sans tenir compte des majuscules)
    with pytest.raises(ValueError):
        comptes.creer("demo", "court", "restaurateur")
    u2, jeton = comptes.connecter("patron", "motdepasse-1", "ip-a")
    assert comptes.utilisateur(jeton)["identifiant"] == "patron"
    comptes.deconnecter(jeton)
    assert comptes.utilisateur(jeton) is None
    for _ in range(5):
        assert comptes.connecter("patron", "faux", "ip-b") is None
    with pytest.raises(PermissionError):
        comptes.connecter("patron", "motdepasse-1", "ip-b")
    with pytest.raises(ValueError):
        comptes.supprimer(u["id"])  # dernier admin


def test_connexion_obligatoire_et_vue_restaurateur(dossier_fictif):
    async def scenario():
        client, app, sv = await _demarrer(dossier_fictif, None, role=None)
        try:
            r = await client.get("/api/premier-demarrage", headers=_h())
            assert (await r.json())["necessaire"] is True
            r = await client.get("/", headers=_h(), allow_redirects=False)
            assert r.status == 302 and r.headers["Location"] == "/connexion"
            assert (await client.get("/api/tickets", headers=_h())).status == 401
            assert (await client.get("/connexion", headers=_h())).status == 200
            r = await client.post("/api/premier-demarrage", headers=_h(), json={
                "identifiant": "admin", "mot_de_passe": "admin-secret-1", "mot_de_passe_demo": "demo-secret-1"})
            assert r.status == 200 and "HttpOnly" in r.headers["Set-Cookie"] and "SameSite=Strict" in r.headers["Set-Cookie"]
            assert (await client.get("/", headers=_h())).status == 200
            r = await client.post("/api/premier-demarrage", headers=_h(), json={"mot_de_passe": "x" * 10})
            assert r.status == 409
            assert {(u["identifiant"], u["role"]) for u in comptes.liste()} == {("admin", "admin"), ("demo", "restaurateur")}
            e = await (await client.get("/api/etat", headers=_h())).json()
            assert e["utilisateur"]["role"] == "admin" and "modele" in e
            # compte démo : vue client, sans infos techniques
            await client.post("/api/deconnexion", headers=_h())
            assert (await client.get("/api/etat", headers=_h())).status == 401
            r = await client.post("/api/connexion", headers=_h(), json={"identifiant": "demo", "mot_de_passe": "mauvais"})
            assert r.status == 401
            r = await client.post("/api/connexion", headers=_h(), json={"identifiant": "demo", "mot_de_passe": "demo-secret-1"})
            assert r.status == 200
            e = await (await client.get("/api/etat", headers=_h())).json()
            assert e["utilisateur"]["role"] == "restaurateur" and "modele" not in e and "salutation" not in e
            st = await (await client.get("/api/statistiques", headers=_h())).json()
            assert "cout_total_usd" not in st and "commandes" in st
            for chemin in ("/api/diagnostic", "/api/appels", "/api/comptes"):
                assert (await client.get(chemin, headers=_h())).status == 403, chemin
            assert (await client.post("/api/verifier", headers=_h(), json={"lignes": []})).status == 403
            assert (await client.get("/api/reglages", headers=_h())).status == 200  # le restaurateur règle son service
            # mode admin depuis le compte démo : mot de passe d'un admin
            assert (await client.post("/api/mode-admin", headers=_h(), json={"mot_de_passe": "demo-secret-1"})).status == 401
            r = await client.post("/api/mode-admin", headers=_h(), json={"mot_de_passe": "admin-secret-1"})
            u = (await r.json())["utilisateur"]
            assert u["role"] == "admin" and u["mode_admin"] and u["identifiant"] == "demo"
            assert (await client.get("/api/diagnostic", headers=_h())).status == 200
            assert "cout_total_usd" in await (await client.get("/api/statistiques", headers=_h())).json()
            await client.post("/api/mode-admin/quitter", headers=_h())
            assert (await client.get("/api/diagnostic", headers=_h())).status == 403
        finally:
            await _fermer(client, sv)

    lancer(scenario())


def test_reglages_horaires_et_fermeture(dossier_fictif):
    with pytest.raises(ValueError):
        reglages.enregistrer({"modes": []})
    with pytest.raises(ValueError):
        reglages.enregistrer({"horaires": {"lundi": [["25:00", "14:00"]]}})
    with pytest.raises(ValueError):
        reglages.enregistrer({"inconnu": 1})
    reglages.enregistrer({"modes": ["livraison", "sur_place"], "delai_retrait_min": 20, "nom_restaurant": "  Chez  Toto ",
                          "horaires": {"jeudi": [["11:30", "14:00"], ["18:00", "01:00"]], "vendredi": [["11:30", "14:00"]]}})
    sv = reglages.service(Service(demander_nom=True))
    assert sv.modes == ("sur_place", "livraison") and sv.delai_retrait_min == 20 and sv.demander_nom
    assert reglages.lire("nom_restaurant") == "Chez Toto"
    jeudi = datetime(2026, 12, 3)  # un jeudi
    assert reglages.est_ouvert(sv, jeudi.replace(hour=12))
    assert not reglages.est_ouvert(sv, jeudi.replace(hour=15))
    assert reglages.est_ouvert(sv, datetime(2026, 12, 4, 0, 30))  # plage 18:00-01:00 du jeudi
    assert reglages.phrase_fermeture(sv, "Chez Toto", jeudi.replace(hour=15)) == (
        "Bonjour, ici l'assistante IA de Chez Toto. Nous sommes fermés pour le moment. Nous ouvrons à 18 heures. À bientôt !")
    assert "Nous ouvrons demain à 11 heures 30" in reglages.phrase_fermeture(sv, None, datetime(2026, 12, 2, 15))
    assert "Nous ouvrons jeudi à 11 heures 30" in reglages.phrase_fermeture(sv, None, datetime(2026, 12, 4, 15))
    assert reglages.est_ouvert(Service())  # aucun horaire saisi : toujours ouvert
    reglages.enregistrer({"commandes_actives": False})
    sv = reglages.service(Service())
    assert not reglages.est_ouvert(sv, jeudi.replace(hour=12))
    assert "ne prenons pas de commandes" in reglages.phrase_fermeture(sv, "X")


def test_carte_maison_ruptures_et_nom(dossier_fictif):
    carte = Carte(dossier_fictif, env={}, reglages=reglages.lire_tout)
    cat = carte.charger(forcer=True)
    assert cat["source"]["type"] == "fictif"
    maison = depuis_catalogue(carte.catalogue_fichier)
    burger = next(a for a in maison["articles"] if a["id"] == "BURGER")
    assert [v["id"] for v in burger["variantes"]] == ["seul", "menu"] and not any(c.get("id") == "boisson" for c in burger["choix"])
    with pytest.raises(ValueError, match="prix"):
        valider_carte_maison({"articles": [{"nom": "Frite", "categorie": "Frites", "variantes": [{"libelle": "", "prix": 0}]}]})
    with pytest.raises(ValueError, match="sauce"):
        valider_carte_maison({"articles": [{"nom": "Kebab", "categorie": "Kebabs", "sauce": True,
                                            "variantes": [{"libelle": "", "prix": 700}]}]})
    maison["articles"].append({"nom": "Kebab", "categorie": "Kebabs", "sauce": True,
                               "variantes": [{"libelle": "", "prix": 700}, {"libelle": "en menu", "prix": 950}],
                               "options": [{"libelle": "en américain", "prix": 100}]})
    maison["sauces"] = ["Andalouse", "Samouraï"]
    propre = valider_carte_maison(maison)
    kebab = propre["articles"][-1]
    assert kebab["id"].startswith("A") and [(v["id"], v["libelle"]) for v in kebab["variantes"]] == [("seul", "seul"), ("menu", "en menu")]
    assert kebab["options"][0]["id"] == "americain"
    reglages.enregistrer_carte_maison(propre)
    reglages.enregistrer({"source_carte": "maison", "nom_restaurant": "Chez Toto", "ruptures": ["FRITE"]})
    cat = carte.charger()
    assert cat["source"]["type"] == "maison" and cat["restaurant"] == "Chez Toto"
    k = next(a for a in cat["articles"] if a["nom"] == "Kebab")
    assert k["choix"][0]["id"] == "sauce" and k["choix"][0]["valeurs"] == ["Andalouse", "Samouraï", "sans sauce"]
    assert any(c["id"] == "boisson" for c in k["choix"])  # boisson du menu demandée automatiquement
    assert not next(a for a in cat["articles"] if a["id"] == "FRITE")["disponible"] and "FRITE" in cat["ruptures"]
    with pytest.raises(ErreurPanier):
        Panier(cat).ajouter("FRITE", 1, "petite")
    l = Panier(cat).ajouter(k["id"], 1, "menu", ["americain"], {"sauce": "samouraï", "boisson": cat["regles_comptoir"]["boissons"][0]})
    assert l["sous_total"] == 1050
    reglages.enregistrer({"source_carte": "excel", "ruptures": []})
    assert carte.charger()["source"]["type"] == "fictif"


def test_api_carte_maison_et_ruptures(dossier_fictif):
    async def scenario():
        client, app, sv = await _demarrer(dossier_fictif, None, role="restaurateur")
        try:
            d = await (await client.get("/api/carte-maison", headers=_h())).json()
            assert d["existe"] is False and len(d["carte"]["articles"]) == 8  # point de départ : la carte actuelle
            d["carte"]["articles"][0]["variantes"][0]["prix"] = 270
            r = await client.post("/api/carte-maison", headers=_h(), json={"carte": d["carte"]})
            assert r.status == 200, await r.text()
            assert (await r.json())["resume"]["type"] == "maison"
            c = await (await client.get("/api/carte", headers=_h())).json()
            assert next(a for a in c["articles"] if a["id"] == "FRITE")["variantes"][0]["prix"] == 270
            r = await client.post("/api/carte-maison", headers=_h(), json={"carte": {"articles": [
                {"nom": "Frite", "categorie": "Frites", "variantes": [{"prix": None}]}]}})
            assert r.status == 400 and "prix" in (await r.json())["erreur"]
            r = await client.post("/api/ruptures", headers=_h(), json={"article_id": "BURGER", "disponible": False})
            assert (await r.json())["ruptures"] == ["BURGER"]
            c = await (await client.get("/api/carte", headers=_h())).json()
            assert not next(a for a in c["articles"] if a["id"] == "BURGER")["disponible"]
            await client.post("/api/ruptures", headers=_h(), json={"article_id": "BURGER", "disponible": True})
            r = await client.post("/api/reglages", headers=_h(), json={"nom_restaurant": "Chez Toto", "modes": ["sur_place", "emporter"]})
            rg = (await r.json())["reglages"]
            assert rg["nom_restaurant"] == "Chez Toto" and rg["modes"] == ["sur_place", "emporter"]
            e = await (await client.get("/api/etat", headers=_h())).json()
            assert e["carte"]["restaurant"] == "Chez Toto" and "sur place" in e["service"]["resume"]
        finally:
            await _fermer(client, sv)

    lancer(scenario())


def test_purge_rgpd(dossier_fictif):
    lignes = [{"sous_total": 200}]
    cuisine.enregistrer_ticket("vieux", "telephone", lignes, 200, client="+33611111111", nom="Dupont", adresse="1 rue A",
                               confirmation="fin : « merci »")
    cuisine.enregistrer_ticket("recent", "telephone", lignes, 200, client="+33622222222", nom="Martin")
    c = cuisine.connexion()
    c.execute("UPDATE tickets SET jour='2026-10-01' WHERE appel_id='vieux'")
    c.commit()
    c.close()
    assert cuisine.purger_donnees_personnelles(30, maintenant=datetime(2026, 12, 4)) == 1
    v, r = cuisine.ticket_par_appel("vieux"), cuisine.ticket_par_appel("recent")
    assert (v["nom"], v["client"], v["adresse"], v["confirmation"], v["total"]) == (None, None, None, None, 200)
    assert r["nom"] == "Martin" and r["client"] == "+33622222222"
    assert cuisine.purger_donnees_personnelles(30, maintenant=datetime(2026, 12, 4)) == 0


def test_telephone_ferme_annonce_puis_raccroche(dossier_fictif):
    async def scenario():
        reglages.enregistrer({"commandes_actives": False})
        faux = FauxOpenAI()
        client, app, sv = await _demarrer(dossier_fictif, faux, secret_webhook=SECRET)
        wh = TestClient(TestServer(creer_app_webhook(app[CLE_GESTION])))
        await wh.start_server()
        try:
            corps = json.dumps({"object": "event", "id": "evt_f", "type": "realtime.call.incoming",
                                "data": {"call_id": "rtc_sip_f", "sip_headers": []}}).encode()
            ts = str(int(time.time()))
            ent = {"webhook-id": "wh_f", "webhook-timestamp": ts, "webhook-signature": _signer(SECRET, "wh_f", ts, corps),
                   "Content-Type": "application/json"}
            assert (await wh.post("/webhook", data=corps, headers=ent)).status == 200
            await asyncio.sleep(0.3)
            accept = faux.actions("accept")[0][2]
            assert accept["tools"] == [] and accept["audio"]["input"]["turn_detection"]["create_response"] is False
            canal = faux.canaux["rtc_sip_f"]
            await asyncio.wait_for(canal.connecte.wait(), 3)
            rc = await canal.attendre(lambda e: e.get("type") == "response.create")
            assert "ne prenons pas de commandes" in rc["response"]["instructions"]
            await canal.reponse_vocale("r1", "Bonjour… Nous ne prenons pas de commandes par téléphone pour le moment.")
            await asyncio.sleep(1.4)
            assert len(faux.actions("hangup")) == 1 and cuisine.tickets() == []
            await asyncio.sleep(0.2)
            assert cuisine.appels()[0]["etape"] == "ferme"
        finally:
            await wh.close()
            await _fermer(client, sv)

    lancer(scenario())

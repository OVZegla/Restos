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
import time
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

ICI = Path(__file__).resolve().parent
sys.path.insert(0, str(ICI / "outils"))

import cuisine  # noqa: E402
from commande import MoteurCommande, analyser_confirmation, extraire_total  # noqa: E402
from faux_openai import CLE_VALIDE, FauxOpenAI  # noqa: E402
from menu import Carte, PrixIllisible, euros, euros_parle, prix_en_centimes  # noqa: E402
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
        prop = _res(s, "c1")["a_proposer"]
        assert prop == "Je vous le fais en menu ? C'est 3 euros de plus."
        assert "9,50 €" in _res(s, "c1")["details_proposition"]
        # deuxième burger seul : le menu n'est pas reproposé, mais frites + boisson oui
        s = await _outils(m, "r2", [("c2", "ajouter_article", {"article_id": "BURGER", "quantite": 1, "variante": "seul",
                                                               "choix": {"sauce": "ketchup"}})])
        prop = _res(s, "c2")["a_proposer"]
        assert prop == "Avec ceci, une frite et une boisson ?"
        assert "Frite 2,50 €" in _res(s, "c2")["details_proposition"]
        # mitraillette : rien de plus à proposer (déjà proposé)
        s = await _outils(m, "r3", [("c3", "ajouter_article", {"article_id": "MITRAILLETTE", "quantite": 1,
                                                               "choix": {"viande": "steak", "sauce": "samourai"}})])
        assert "a_proposer" not in _res(s, "c3")
        # frites ajoutées : proposition de sauce (payante, article de la carte)
        s = await _outils(m, "r4", [("c4", "ajouter_article", {"article_id": "FRITE", "quantite": 1, "variante": "grande",
                                                               "en_plus_du_menu": True})])
        assert _res(s, "c4")["a_proposer"] == "Une sauce avec la frite ? C'est 50 centimes."
        # récapitulatif : la boisson a déjà été proposée, pas de dessert disponible -> récapitulatif direct
        s = await _outils(m, "r5", [("c5", "preparer_recapitulatif", {})])
        assert _res(s, "c5")["texte_a_lire"].startswith("1 Burger maison seul (sauce andalouse)")

    lancer(scenario())


def test_proposition_avant_recapitulatif(catalogue, dossier_fictif):
    async def scenario():
        cat = json.loads(json.dumps(catalogue))
        next(a for a in cat["articles"] if a["id"] == "GAUFRE")["disponible"] = True
        m = MoteurCommande("appel-d", "navigateur", cat, horloge=Horloge())
        await _dire(m, "u1", "Une petite frite, c'est tout.")
        s = await _outils(m, "r1", [("c1", "ajouter_article", {"article_id": "FRITE", "quantite": 1, "variante": "petite"}),
                                    ("c2", "preparer_recapitulatif", {})])
        r = _res(s, "c2")
        assert "texte_a_lire" not in r and r["a_proposer"] == "Une boisson ou un petit dessert avec ça ?"
        assert "Gaufre au sucre 3,00 €" in r["details_proposition"]
        assert _meta(s) is None and m.recap is None  # pas de récapitulatif à confirmer
        await _dire(m, "u2", "Non merci.")
        s = await _outils(m, "r2", [("c3", "preparer_recapitulatif", {})])
        assert _res(s, "c3")["texte_a_lire"] == "1 Frite petite. Total : 2 euros 50."
        assert _meta(s) == {"symps": f"recap-{m.panier.version}"}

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


def test_scenario_complet_interruption_correction_confirmation(catalogue, dossier_fictif):
    async def scenario():
        m = MoteurCommande("appel-1", "navigateur", catalogue, horloge=Horloge())
        # Tour 1 : deux articles en une phrase + demande du total
        await _dire(m, "u1", "Un burger maison et deux canettes cola. Combien ça fait ?")
        s = await _outils(m, "r1", [("c1", "ajouter_article", {"article_id": "BURGER", "quantite": 1, "variante": "seul", "choix": {"sauce": "andalouse"}}),
                                    ("c2", "ajouter_article", {"article_id": "CANETTE", "quantite": 2, "choix": "cola"}),
                                    ("c3", "preparer_recapitulatif", {})])
        assert _res(s, "c3")["texte_a_lire"].endswith("Total : 10 euros 10.")
        meta = _meta(s)
        assert meta == {"symps": f"recap-{m.panier.version}"}
        # Le récapitulatif est interrompu : aucune confirmation possible
        await _lire(m, "r2", "Un burger maison seul et deux canettes…", metadata=meta, couper="u2")
        assert m.recap["interrompu"] and not m.recap["complet"]
        await m.recevoir(ev("input_audio_buffer.speech_stopped", item_id="u2"))
        await m.recevoir(ev("conversation.item.input_audio_transcription.completed", item_id="u2",
                            transcript="Attendez, finalement une seule canette et ajoutez une grande frite."))
        s = await _outils(m, "r3", [("c4", "confirmer_commande", {})])
        assert _res(s, "c4")["ok"] is False
        assert cuisine.ticket_par_appel("appel-1") is None
        # Correction appliquée, nouveau récapitulatif lu en entier
        s = await _outils(m, "r4", [("c5", "modifier_ligne", {"ligne": 2, "quantite": 1}),
                                    ("c6", "ajouter_article", {"article_id": "FRITE", "quantite": 1, "variante": "grande"}),
                                    ("c7", "preparer_recapitulatif", {})])
        assert m.panier.total() == 650 + 180 + 350
        await _lire(m, "r5", "Un burger maison seul, une canette et une grande frite. Total : 11 euros 80. Je valide ?",
                    metadata=_meta(s))
        assert m.recap["complet"]
        # « Oui, mais… » = correction, pas de ticket
        await _dire(m, "u3", "Oui, mais enlevez la frite.")
        s = await _outils(m, "r6", [("c8", "confirmer_commande", {})])
        assert _res(s, "c8")["ok"] is False and "changement" in _res(s, "c8")["erreur"]
        s = await _outils(m, "r7", [("c9", "retirer_ligne", {"ligne": 3}), ("c10", "preparer_recapitulatif", {})])
        await _lire(m, "r8", "Un burger maison seul et une canette. Total : 8 euros 30. Je valide ?", metadata=_meta(s))
        # Confirmer dans le même tour que le récapitulatif : refusé (pas de nouveau tour)
        s = await _outils(m, "r9", [("c11", "confirmer_commande", {})])
        assert _res(s, "c11")["ok"] is False
        # Oui clair dans un nouveau tour
        await _dire(m, "u4", "Oui c'est parfait.")
        s = await _outils(m, "r10", [("c12", "confirmer_commande", {})])
        r = _res(s, "c12")
        assert r["ok"] is True and r["numero_retrait"] == 1 and r["total"] == "8 euros 30"
        await _lire(m, "r11", "C'est noté, numéro 1, total 8 euros 30, à payer au retrait.", metadata=_meta(s))
        t = cuisine.ticket_par_appel("appel-1")
        assert t["total"] == 830 and [(l["quantite"], l["article_id"]) for l in t["lignes"]] == [(1, "BURGER"), (1, "CANETTE")]
        assert m.montant_entendu()["montant"] == 830 and m.montant_entendu()["source"] == "réponse finale"
        # Après confirmation : plus de modification
        s = await _outils(m, "r12", [("c13", "ajouter_article", {"article_id": "EAU", "quantite": 1})])
        assert _res(s, "c13")["ok"] is False
        # Doublons : même event_id ignoré ; même call_id non ré-exécuté ; nouvelle confirmation idempotente
        evt = ev("response.done", event_id="dup-1", response={"id": "r13", "status": "completed", "output": [
            {"type": "function_call", "call_id": "c14", "name": "confirmer_commande", "arguments": "{}"}]})
        s1 = await m.recevoir(evt)
        s2 = await m.recevoir(dict(evt))
        assert s2 == [] and _res(s1, "c14")["deja_enregistree"] is True
        assert len(cuisine.tickets()) == 1
        assert m.cout_usd() >= 0

    lancer(scenario())


def test_raccrocher_avant_confirmation_et_nouvel_appel_vide(catalogue, dossier_fictif):
    async def scenario():
        m = MoteurCommande("appel-a", "navigateur", catalogue, horloge=Horloge())
        await _dire(m, "u1", "Une eau")
        await _outils(m, "r1", [("c1", "ajouter_article", {"article_id": "EAU", "quantite": 1}),
                                ("c2", "preparer_recapitulatif", {})])
        m.terminer("raccroché")
        assert m.etat == "abandonne"
        s = await _outils(m, "r2", [("c3", "confirmer_commande", {})])
        assert _res(s, "c3")["ok"] is False
        m2 = MoteurCommande("appel-b", "navigateur", catalogue, horloge=Horloge())
        assert m2.panier.lignes == [] and m2.panier.total() == 0
        assert cuisine.tickets() == []

    lancer(scenario())


def test_transcription_absente_ou_reponse_floue(catalogue, dossier_fictif):
    async def scenario():
        m = MoteurCommande("appel-t", "navigateur", catalogue, horloge=Horloge())
        m.ATTENTE_TRANSCRIPTION_S = 0.2
        await _dire(m, "u1", "Une eau")
        s = await _outils(m, "r1", [("c1", "ajouter_article", {"article_id": "EAU", "quantite": 1}),
                                    ("c2", "preparer_recapitulatif", {})])
        await _lire(m, "r2", "Une eau plate. Total : 1 euro 80. Je valide ?", metadata=_meta(s))
        await _dire(m, "u2", None)  # transcription jamais reçue
        s = await _outils(m, "r3", [("c3", "confirmer_commande", {})])
        assert _res(s, "c3")["ok"] is False and "transcription" in _res(s, "c3")["erreur"]
        await m.recevoir(ev("conversation.item.input_audio_transcription.completed", item_id="u2", transcript="Euh…"))
        s = await _outils(m, "r4", [("c4", "confirmer_commande", {})])
        assert _res(s, "c4")["ok"] is False
        assert cuisine.tickets() == []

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
    carte = Carte(dossier, env={})
    carte.charger(forcer=True)
    c = Config(cle=cfg.pop("cle", CLE_VALIDE), base_api=base, **cfg)
    app = creer_app(c, carte)
    client = TestClient(TestServer(app))
    await client.start_server()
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
            assert {t["name"] for t in session["tools"]} >= {"ajouter_article", "confirmer_commande"}
            canal = faux.canaux["rtc_test_1"]
            await asyncio.wait_for(canal.connecte.wait(), 3)
            await canal.reponse_vocale("r0", "Bonjour, ici l'assistante IA de Friterie de la Place.")
            await canal.client_dit("u1", "Deux grandes frites et une eau.")
            await canal.appels_outils("r1", [("c1", "ajouter_article", {"article_id": "FRITE", "quantite": 2, "variante": "grande"}),
                                             ("c2", "ajouter_article", {"article_id": "EAU", "quantite": 1}),
                                             ("c3", "preparer_recapitulatif", {})])
            rc = await canal.attendre(lambda e: e.get("type") == "response.create")
            et = await (await client.get(f"/api/appels/{appel_id}", headers=_h())).json()
            assert et["panier"]["total"] == 880 and et["statut"] in ("ecoute", "reflexion", "assistante_parle", "client_parle")
            await canal.reponse_vocale("r2", "Deux grandes frites et une eau plate. Total : 8 euros 80. Je valide ?",
                                       metadata=rc["response"]["metadata"])
            await canal.client_dit("u2", "Oui, je confirme.")
            await canal.appels_outils("r3", [("c4", "confirmer_commande", {})])
            rc = await canal.attendre(lambda e: e.get("type") == "response.create")
            await canal.reponse_vocale("r4", "C'est noté, numéro 1, total 8 euros 80.", metadata=rc["response"]["metadata"])
            # le même response.done rejoué ne crée rien de plus
            await canal.appels_outils("r3", [("c4", "confirmer_commande", {})])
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
                                             ("c2", "preparer_recapitulatif", {})])
            rc = await canal.attendre(lambda e: e.get("type") == "response.create" and e.get("response"))
            r1 = canal.sorties_outils()["c2"]
            if "a_proposer" in r1:  # boisson déjà là ; pas de dessert disponible : récapitulatif direct
                raise AssertionError(r1)
            await canal.reponse_vocale("r2", "Une eau plate. Total : 1 euro 80. Je valide ?",
                                       metadata=rc["response"]["metadata"])
            await asyncio.sleep(0.2)
            await canal.client_dit("u2", "Oui, c'est bon.")
            await canal.appels_outils("r3", [("c3", "confirmer_commande", {})])
            rc = await canal.attendre(lambda e: e.get("type") == "response.create" and
                                      (e.get("response") or {}).get("metadata", {}).get("symps") == "final")
            assert not faux.actions("hangup")
            await canal.reponse_vocale("r4", "C'est noté, numéro 1, 1 euro 80 au retrait. Au revoir !",
                                       metadata=rc["response"]["metadata"])
            await asyncio.sleep(2.2)
            assert len(faux.actions("hangup")) == 1 and len(cuisine.tickets()) == 1
        finally:
            await wh.close()
            await _fermer(client, sv)

    lancer(scenario())

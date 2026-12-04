"""Serveur du POC « Assistant vocal restaurant Symp's ».

    python serveur.py

Deux ports :
  * http://localhost:8080  page de test au micro, vue cuisine, API privée (jamais exposée) ;
  * http://localhost:8081/webhook  uniquement le webhook SIP d'OpenAI, à exposer par tunnel HTTPS.
La page et la création de sessions payantes refusent toute requête arrivée par un tunnel
(en-têtes X-Forwarded-*, Host non local ou Origin étrangère).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import webbrowser
from datetime import datetime
from pathlib import Path

from aiohttp import web

import comptes
import cuisine
import reglages
from menu import Carte, charger_env, depuis_catalogue, euros, valider_carte_maison
from panier import chiffrer
from commande import consigne_salutation
from voix import VOIX_REALTIME, Config, ErreurOpenAI, FiltreSecrets, Gestionnaire, masquer

DOSSIER = Path(__file__).resolve().parent
STATIC = DOSSIER / "static"
log = logging.getLogger("symps")

ENTETES_TUNNEL = ("x-forwarded-for", "x-forwarded-host", "forwarded", "x-real-ip", "cf-connecting-ip",
                  "ngrok-trace-id", "x-original-host")
CLE_GESTION = web.AppKey("gestion", Gestionnaire)
HOTES_LOCAUX = {"localhost", "127.0.0.1", "[::1]", "::1"}


def _hote_local(h: str | None) -> bool:
    if not h:
        return False
    h = h.strip().lower()
    hote = h.rsplit(":", 1)[0] if not h.startswith("[") else h.split("]")[0] + "]"
    return hote in HOTES_LOCAUX


@web.middleware
async def garde_locale(request: web.Request, handler):
    """Page, cuisine et sessions payantes : accès local uniquement, même si un tunnel tourne."""
    if any(h in request.headers for h in ENTETES_TUNNEL) or not _hote_local(request.headers.get("Host")):
        return web.json_response({"ok": False, "erreur": "Accès réservé à l'ordinateur local."}, status=403)
    if request.method not in ("GET", "HEAD"):
        origine = request.headers.get("Origin")
        if origine is not None and not _hote_local(re.sub(r"^https?://", "", origine)):
            return web.json_response({"ok": False, "erreur": "Origine refusée."}, status=403)
    reponse = await handler(request)
    reponse.headers.setdefault("Cache-Control", "no-store")
    reponse.headers.setdefault("X-Content-Type-Options", "nosniff")
    reponse.headers.setdefault("Referrer-Policy", "no-referrer")
    return reponse


COOKIE = "symps_session"
CLE_UTILISATEUR = web.RequestKey("utilisateur", dict)
CLE_PURGE = web.AppKey("purge", asyncio.Task)
PUBLICS = {"/connexion", "/api/connexion", "/api/premier-demarrage"}
ADMIN_SEUL = {"/api/verifier", "/api/diagnostic", "/api/appels", "/api/carte/recharger", "/api/purger"}
# Champs techniques retirés des réponses pour le compte restaurateur (vue client).
CHAMPS_TECHNIQUES = ("cout_usd", "cout_detail", "usage", "latences_ms", "latence_mediane_ms", "erreurs", "entendu")


@web.middleware
async def garde_compte(request: web.Request, handler):
    """Tout est derrière la connexion, sauf la page de connexion et les fichiers statiques."""
    chemin = request.path
    if chemin in PUBLICS or chemin.startswith("/static/"):
        return await handler(request)
    u = comptes.utilisateur(request.cookies.get(COOKIE))
    if u is None:
        if chemin.startswith("/api/"):
            return web.json_response({"ok": False, "erreur": "Connexion requise.", "connexion": True}, status=401)
        raise web.HTTPFound("/connexion")
    request[CLE_UTILISATEUR] = u
    if u["role"] != "admin" and (chemin in ADMIN_SEUL or chemin.startswith("/api/comptes")):
        return web.json_response({"ok": False, "erreur": "Réservé au compte administrateur."}, status=403)
    return await handler(request)


def _admin(request) -> bool:
    return (request.get(CLE_UTILISATEUR) or {}).get("role") == "admin"


def _sans_technique(d: dict) -> dict:
    return {k: v for k, v in d.items() if k not in CHAMPS_TECHNIQUES and not k.startswith("cout_")}


def creer_app(cfg: Config, carte: Carte) -> web.Application:
    if carte.reglages is None:
        carte.reglages = reglages.lire_tout
    g = Gestionnaire(cfg, carte)
    app = web.Application(middlewares=[garde_locale, garde_compte], client_max_size=1024 * 1024)
    app[CLE_GESTION] = g

    def json_err(e, statut=400):
        return web.json_response({"ok": False, "erreur": str(e)}, status=statut)

    async def lire_json(request) -> dict:
        try:
            d = await request.json()
        except ValueError:
            raise web.HTTPBadRequest(text="JSON invalide")
        if not isinstance(d, dict):
            raise web.HTTPBadRequest(text="JSON invalide")
        return d

    # ---------------------------------------------------------------- connexion et comptes
    async def page_connexion(request):
        return web.FileResponse(STATIC / "connexion.html")

    def _ouvrir_session(request, u, jeton):
        r = web.json_response({"ok": True, "utilisateur": u})
        r.set_cookie(COOKIE, jeton, max_age=int(comptes.DUREE_SESSION.total_seconds()), httponly=True,
                     samesite="Strict", path="/", secure=request.secure)
        return r

    async def connexion(request):
        d = await lire_json(request)
        try:
            res = comptes.connecter(str(d.get("identifiant") or ""), str(d.get("mot_de_passe") or ""),
                                    request.remote or "")
        except PermissionError as e:
            return json_err(e, 429)
        if not res:
            return json_err("Identifiant ou mot de passe incorrect.", 401)
        log.info("Connexion : %s", res[0]["identifiant"])
        return _ouvrir_session(request, *res)

    async def deconnexion(request):
        comptes.deconnecter(request.cookies.get(COOKIE))
        r = web.json_response({"ok": True})
        r.del_cookie(COOKIE, path="/")
        return r

    async def premier_demarrage_etat(request):
        c = carte.charger()
        return web.json_response({"necessaire": comptes.nombre() == 0,
                                  "restaurant": (c or {}).get("restaurant")})

    async def premier_demarrage(request):
        """Création des comptes au tout premier lancement (impossible ensuite)."""
        if comptes.nombre() > 0:
            return json_err("Les comptes existent déjà : connectez-vous.", 409)
        d = await lire_json(request)
        resto = ((carte.charger() or {}).get("restaurant") or "Restaurant")
        try:
            comptes.verifier_mot_de_passe(d.get("mot_de_passe"))
            if d.get("mot_de_passe_demo"):
                comptes.verifier_mot_de_passe(d.get("mot_de_passe_demo"))
            admin = comptes.creer(str(d.get("identifiant") or "admin"), d["mot_de_passe"], "admin", f"{resto} (admin)")
            if d.get("mot_de_passe_demo"):
                comptes.creer("demo", d["mot_de_passe_demo"], "restaurateur", resto)
        except ValueError as e:
            return json_err(e)
        log.info("Premier démarrage : compte %s créé%s", admin["identifiant"],
                 " et compte demo" if d.get("mot_de_passe_demo") else "")
        return _ouvrir_session(request, *comptes.connecter(admin["identifiant"], d["mot_de_passe"], request.remote or ""))

    async def mode_admin(request):
        d = await lire_json(request)
        try:
            ok = comptes.passer_admin(request.cookies.get(COOKIE), str(d.get("mot_de_passe") or ""), request.remote or "")
        except PermissionError as e:
            return json_err(e, 429)
        if not ok:
            return json_err("Mot de passe administrateur incorrect.", 401)
        log.info("Mode admin ouvert depuis le compte %s", request[CLE_UTILISATEUR]["identifiant"])
        return web.json_response({"ok": True, "utilisateur": comptes.utilisateur(request.cookies.get(COOKIE))})

    async def quitter_mode_admin(request):
        comptes.quitter_admin(request.cookies.get(COOKIE))
        return web.json_response({"ok": True, "utilisateur": comptes.utilisateur(request.cookies.get(COOKIE))})

    async def moi(request):
        return web.json_response({"ok": True, "utilisateur": request[CLE_UTILISATEUR]})

    async def comptes_liste(request):
        return web.json_response({"ok": True, "comptes": comptes.liste()})

    async def comptes_creer(request):
        d = await lire_json(request)
        try:
            u = comptes.creer(str(d.get("identifiant") or ""), d.get("mot_de_passe"), str(d.get("role") or ""),
                              d.get("nom_affiche"))
        except ValueError as e:
            return json_err(e)
        return web.json_response({"ok": True, "compte": u})

    async def comptes_supprimer(request):
        try:
            uid = int(request.match_info["id"])
            if uid == request[CLE_UTILISATEUR]["id"]:
                raise ValueError("Vous ne pouvez pas supprimer votre propre compte.")
            comptes.supprimer(uid)
        except ValueError as e:
            return json_err(e)
        return web.json_response({"ok": True})

    async def comptes_mdp(request):
        d = await lire_json(request)
        try:
            comptes.changer_mot_de_passe(int(request.match_info["id"]), d.get("mot_de_passe"))
        except ValueError as e:
            return json_err(e)
        return web.json_response({"ok": True})

    async def mon_mdp(request):
        d = await lire_json(request)
        u = request[CLE_UTILISATEUR]
        try:
            if not comptes.connecter(u["identifiant"], str(d.get("actuel") or ""), request.remote or ""):
                raise ValueError("Mot de passe actuel incorrect.")
            comptes.changer_mot_de_passe(u["id"], d.get("nouveau"))
        except (ValueError, PermissionError) as e:
            return json_err(e)
        return web.json_response({"ok": True})

    # ---------------------------------------------------------------- réglages, carte, ruptures, RGPD
    async def reglages_get(request):
        c = carte.charger() or {}
        return web.json_response({"ok": True, "reglages": reglages.public(cfg.service, c.get("restaurant"))})

    async def reglages_post(request):
        d = await lire_json(request)
        try:
            reglages.enregistrer(d)
        except ValueError as e:
            return json_err(e)
        carte.charger()
        log.info("Réglages modifiés par %s : %s", request[CLE_UTILISATEUR]["identifiant"], ", ".join(sorted(d)))
        return await reglages_get(request)

    async def carte_maison_get(request):
        maison = reglages.lire("carte_maison")
        base = maison
        if not base and carte.catalogue_fichier:
            base = depuis_catalogue(carte.catalogue_fichier)
        return web.json_response({"ok": True, "carte": base, "existe": bool(maison),
                                  "source": reglages.lire("source_carte", "excel")})

    async def carte_maison_post(request):
        d = await lire_json(request)
        try:
            propre = valider_carte_maison(d.get("carte"))
        except ValueError as e:
            return json_err(e)
        reglages.enregistrer_carte_maison(propre)
        reglages.enregistrer({"source_carte": "maison"})
        c = carte.charger()
        if c is None:
            return json_err(carte.erreur or "Carte illisible")
        log.info("Carte modifiée par %s : %d articles", request[CLE_UTILISATEUR]["identifiant"], len(propre["articles"]))
        return web.json_response({"ok": True, "carte": propre, "resume": carte.resume()})

    async def ruptures(request):
        d = await lire_json(request)
        aid = str(d.get("article_id") or "")
        c = carte.charger() or {"articles": []}
        if not any(a["id"] == aid for a in c["articles"]):
            return json_err("Article inconnu.")
        actuelles = set(reglages.lire("ruptures", []))
        (actuelles.discard if d.get("disponible") else actuelles.add)(aid)
        reglages.enregistrer({"ruptures": sorted(actuelles)})
        carte.charger()
        return web.json_response({"ok": True, "ruptures": sorted(actuelles)})

    async def purger(request):
        n = cuisine.purger_donnees_personnelles(g.service().conservation_jours)
        return web.json_response({"ok": True, "tickets_anonymises": n})

    async def page(request):
        return web.FileResponse(STATIC / "index.html")


    async def page_cuisine(request):
        return web.FileResponse(STATIC / "cuisine.html")

    async def etat(request):
        c = carte.charger()
        sv = g.service()
        commun = {"utilisateur": request[CLE_UTILISATEUR], "carte": carte.resume(),
                  "telephone": {"webhook": bool(cfg.secret_webhook), "transfert": bool(cfg.cible_transfert)},
                  "service": {"modes": list(sv.modes), "resume": resume_service(sv), "puces": puces_service(sv),
                              **reglages.etat_ouverture(sv, (c or {}).get("restaurant"))},
                  "voix": cfg.voix, "voix_disponibles": VOIX_REALTIME, "cle_configuree": bool(cfg.cle),
                  "appels_actifs": g.actifs(), "max_appels": cfg.max_appels, "duree_max_s": cfg.duree_max_s}
        if not _admin(request):
            return web.json_response(commun)
        return web.json_response({**commun,
            "carte": carte.resume(),
            "cle_configuree": bool(cfg.cle),
            "modele": cfg.modele, "transcription": cfg.transcription, "voix": cfg.voix,
            "voix_disponibles": VOIX_REALTIME,
            "salutation": consigne_salutation(c) if c else None,
            "appels_actifs": g.actifs(), "max_appels": cfg.max_appels, "duree_max_s": cfg.duree_max_s,
        })

    async def carte_api(request):
        c = carte.charger()
        if c is None:
            return web.json_response({"ok": False, "erreur": carte.erreur}, status=200)
        return web.json_response({"ok": True, "resume": carte.resume(), "articles": c["articles"],
                                  "a_verifier": c["a_verifier"]})

    async def recharger(request):
        carte.charger(forcer=True)
        r = carte.resume()
        log.info("Carte rechargée : %s", r.get("fichier") or r.get("erreur"))
        return web.json_response(r)

    async def verifier(request):
        """Chiffrage privé : ne touche ni au panier vocal, ni au modèle, ni aux tickets."""
        c = carte.charger()
        if c is None:
            return web.json_response({"ok": False, "erreur": carte.erreur})
        try:
            demandes = (await request.json()).get("lignes") or []
        except ValueError:
            return web.json_response({"ok": False, "erreur": "JSON invalide"}, status=400)
        r = chiffrer(c, demandes[:40])
        r["ok"] = True
        r["carte"] = {"fichier": c["source"]["fichier"], "sha256": c["source"].get("sha256")}
        return web.json_response(r)

    async def session(request):
        if request.content_type not in ("application/sdp", "text/plain"):
            return web.json_response({"ok": False, "erreur": "SDP attendu"}, status=415)
        offre = await request.text()
        if not offre.startswith("v=0") or len(offre) > 200_000:
            return web.json_response({"ok": False, "erreur": "Offre SDP invalide"}, status=400)
        try:
            reponse_sdp, appel = await g.session_navigateur(offre, request.query.get("voix") or None)
        except ErreurOpenAI as e:
            log.warning("Session refusée : %s", e.message)
            return web.json_response(e.en_dict(), status=502 if e.statut else 409)
        log.info("Appel navigateur démarré (%s, voix %s)", appel.id_local, request.query.get("voix") or cfg.voix)
        return web.Response(text=reponse_sdp, content_type="application/sdp",
                            headers={"X-Appel-Id": appel.id_local})

    async def appel_etat(request):
        a = g.trouver(request.match_info["id"])
        if a is None:
            return web.json_response({"ok": False, "erreur": "appel inconnu"}, status=404)
        e = a.etat()
        return web.json_response(e if _admin(request) else _sans_technique(e))

    async def raccrocher(request):
        a = g.trouver(request.match_info["id"])
        if a is None:
            return web.json_response({"ok": False, "erreur": "appel inconnu"}, status=404)
        await a.raccrocher("raccroché par le testeur")
        e = a.etat()
        return web.json_response({"ok": True, "etat": e if _admin(request) else _sans_technique(e)})

    async def tickets(request):
        jour = request.query.get("jour") or datetime.now().strftime("%Y-%m-%d")
        return web.json_response({"tickets": cuisine.tickets(jour=jour)})

    async def statut_ticket(request):
        try:
            corps = await request.json()
            ok = cuisine.changer_statut(int(request.match_info["id"]), corps.get("statut"))
        except (ValueError, TypeError) as e:
            return web.json_response({"ok": False, "erreur": str(e)}, status=400)
        return web.json_response({"ok": ok})

    async def appels(request):
        return web.json_response({"appels": cuisine.appels(20)})

    async def statistiques(request):
        try:
            jours = int(request.query.get("jours") or 1)
        except ValueError:
            jours = 1
        st = cuisine.statistiques(jours)
        if not _admin(request):
            st = _sans_technique(st)
            st["derniers"] = [_sans_technique(d) for d in st["derniers"]]
        return web.json_response(st)

    async def diagnostic(request):
        return web.json_response(await g.diagnostic())

    app.router.add_get("/", page)
    app.router.add_get("/cuisine", page_cuisine)
    app.router.add_static("/static/", STATIC, show_index=False)
    app.router.add_get("/api/etat", etat)
    app.router.add_get("/api/carte", carte_api)
    app.router.add_post("/api/carte/recharger", recharger)
    app.router.add_post("/api/verifier", verifier)
    app.router.add_post("/api/session", session)
    app.router.add_get("/api/appels", appels)
    app.router.add_get("/api/appels/{id}", appel_etat)
    app.router.add_post("/api/appels/{id}/raccrocher", raccrocher)
    app.router.add_get("/api/tickets", tickets)
    app.router.add_post("/api/tickets/{id}/statut", statut_ticket)
    app.router.add_get("/api/diagnostic", diagnostic)
    app.router.add_get("/api/statistiques", statistiques)
    app.router.add_get("/connexion", page_connexion)
    app.router.add_post("/api/connexion", connexion)
    app.router.add_post("/api/deconnexion", deconnexion)
    app.router.add_get("/api/premier-demarrage", premier_demarrage_etat)
    app.router.add_post("/api/premier-demarrage", premier_demarrage)
    app.router.add_get("/api/moi", moi)
    app.router.add_post("/api/mode-admin", mode_admin)
    app.router.add_post("/api/mode-admin/quitter", quitter_mode_admin)
    app.router.add_post("/api/moi/mot-de-passe", mon_mdp)
    app.router.add_get("/api/comptes", comptes_liste)
    app.router.add_post("/api/comptes", comptes_creer)
    app.router.add_delete("/api/comptes/{id}", comptes_supprimer)
    app.router.add_post("/api/comptes/{id}/mot-de-passe", comptes_mdp)
    app.router.add_get("/api/reglages", reglages_get)
    app.router.add_post("/api/reglages", reglages_post)
    app.router.add_get("/api/carte-maison", carte_maison_get)
    app.router.add_post("/api/carte-maison", carte_maison_post)
    app.router.add_post("/api/ruptures", ruptures)
    app.router.add_post("/api/purger", purger)

    async def purge_reguliere(app):
        async def boucle():
            while True:
                try:
                    n = cuisine.purger_donnees_personnelles(g.service().conservation_jours)
                    if n:
                        log.info("RGPD : %d ticket(s) anonymisé(s)", n)
                except Exception as e:  # la purge ne doit jamais arrêter le serveur
                    log.warning("Purge RGPD impossible : %s", masquer(e))
                await asyncio.sleep(6 * 3600)
        app[CLE_PURGE] = asyncio.ensure_future(boucle())

    async def arret_purge(app):
        app[CLE_PURGE].cancel()

    app.on_startup.append(purge_reguliere)
    app.on_cleanup.append(arret_purge)

    async def fermeture(app):
        await g.fermer()

    app.on_cleanup.append(fermeture)
    return app


def creer_app_webhook(g: Gestionnaire) -> web.Application:
    """Application séparée : seul POST /webhook existe sur ce port."""
    app = web.Application(client_max_size=256 * 1024)

    async def webhook(request):
        corps = await request.read()
        statut, texte = await g.webhook(request.headers, corps)
        return web.Response(status=statut, text=texte)

    app.router.add_post("/webhook", webhook)
    return app


def puces_service(sv) -> list[str]:
    """Résumé du service pour la page : court, sans jargon."""
    from commande import LIBELLES_MODE
    modes = [LIBELLES_MODE[m] for m in sv.modes]
    puces = [(", ".join(modes[:-1]) + " ou " + modes[-1] if len(modes) > 1 else modes[0]).capitalize()]
    if sv.delai_retrait_min and any(m != "livraison" for m in sv.modes):
        puces.append(f"Prêt en {sv.delai_retrait_min} min")
    if sv.livraison and sv.delai_livraison_min:
        puces.append(f"Livré en {sv.delai_livraison_min} min")
    return puces


def resume_service(sv) -> str:
    from commande import LIBELLES_MODE
    morceaux = [" / ".join(LIBELLES_MODE[m] for m in sv.modes),
                ("nom demandé" if sv.demander_nom else "nom non demandé"),
                (f"prêt en {sv.delai_retrait_min} min" if sv.delai_retrait_min else "pas d'heure annoncée")]
    if sv.livraison:
        morceaux.append(f"livraison en {sv.delai_livraison_min} min")
    if sv.horaires and any(sv.horaires.values()):
        morceaux.append("horaires réglés")
    if not sv.commandes_actives:
        morceaux.append("COMMANDES SUSPENDUES")
    return ", ".join(morceaux)


def bandeau(cfg: Config, carte: Carte, port: int, port_wh: int) -> str:
    r = carte.resume()
    lignes = ["", "=" * 66, " Assistant vocal Symp's — POC", "=" * 66]
    if r.get("type") == "fictif":
        lignes.append(" Carte : *** CARTE FICTIVE *** (aucun .xlsx à côté de serveur.py)")
    elif r.get("type") == "excel":
        lignes.append(f" Carte : {r['fichier']} (feuille « {r['feuille']} »)")
    if r.get("nb_articles") is not None:
        lignes.append(f"         {r['nb_articles']} articles importés, {r.get('nb_a_verifier', 0)} à vérifier")
    if r.get("erreur"):
        lignes.append(f" ERREUR CARTE : {r['erreur']}")
    lignes.append(f" Clé OpenAI : {'configurée' if cfg.cle else 'ABSENTE — renseignez OPENAI_API_KEY dans .env'}")
    lignes.append(f" Modèles : {cfg.modele} (voix {cfg.voix}), transcription {cfg.transcription}")
    lignes.append(f" Téléphone (SIP) : {'webhook actif sur le port ' + str(port_wh) if cfg.secret_webhook else 'désactivé (OPENAI_WEBHOOK_SECRET absent)'}")
    lignes.append(" Service : " + resume_service(reglages.service(cfg.service)))
    if comptes.nombre() == 0:
        lignes.append(" Premier lancement : ouvrez la page pour créer le compte administrateur.")
    lignes.append("")
    lignes.append(f" >>> Ouvrez http://localhost:{port}  (cuisine : http://localhost:{port}/cuisine)")
    lignes.append("=" * 66)
    return "\n".join(lignes)


async def _principal(port: int, port_wh: int, hote: str):
    cfg = Config.depuis_env()
    carte = Carte(reglages=reglages.lire_tout)
    carte.charger(forcer=True)
    app = creer_app(cfg, carte)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, hote, port).start()
    runner_wh = None
    if cfg.secret_webhook:
        runner_wh = web.AppRunner(creer_app_webhook(app[CLE_GESTION]), access_log=None)
        await runner_wh.setup()
        await web.TCPSite(runner_wh, hote, port_wh).start()
    print(bandeau(cfg, carte, port, port_wh), flush=True)
    if "--ouvrir" in sys.argv:  # utilisé par Lancer.bat / lancer.command
        webbrowser.open(f"http://localhost:{port}")
    try:
        await asyncio.Event().wait()
    finally:
        if runner_wh:
            await runner_wh.cleanup()
        await runner.cleanup()


def main():
    charger_env(DOSSIER / ".env")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for h in logging.getLogger().handlers:
        h.addFilter(FiltreSecrets())
    port = int(os.environ.get("PORT") or 8080)
    port_wh = int(os.environ.get("PORT_WEBHOOK") or 8081)
    hote = os.environ.get("HOTE") or "127.0.0.1"
    try:
        asyncio.run(_principal(port, port_wh, hote))
    except KeyboardInterrupt:
        print("\nServeur arrêté.")
    except OSError as e:
        print(f"Impossible de démarrer : {masquer(e)} (port {port} ou {port_wh} déjà utilisé ? "
              "Changez PORT / PORT_WEBHOOK dans .env)")
        sys.exit(1)


if __name__ == "__main__":
    main()

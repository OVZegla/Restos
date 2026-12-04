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

import cuisine
from menu import Carte, charger_env, euros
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


def creer_app(cfg: Config, carte: Carte) -> web.Application:
    g = Gestionnaire(cfg, carte)
    app = web.Application(middlewares=[garde_locale], client_max_size=1024 * 1024)
    app[CLE_GESTION] = g

    async def page(request):
        return web.FileResponse(STATIC / "index.html")

    async def page_cuisine(request):
        return web.FileResponse(STATIC / "cuisine.html")

    async def etat(request):
        c = carte.charger()
        return web.json_response({
            "carte": carte.resume(),
            "cle_configuree": bool(cfg.cle),
            "modele": cfg.modele, "transcription": cfg.transcription, "voix": cfg.voix,
            "voix_disponibles": VOIX_REALTIME,
            "salutation": consigne_salutation(c) if c else None,
            "telephone": {"webhook": bool(cfg.secret_webhook), "transfert": bool(cfg.cible_transfert)},
            "service": {**vars(cfg.service), "resume": resume_service(cfg)},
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
        return web.json_response(a.etat())

    async def raccrocher(request):
        a = g.trouver(request.match_info["id"])
        if a is None:
            return web.json_response({"ok": False, "erreur": "appel inconnu"}, status=404)
        await a.raccrocher("raccroché par le testeur")
        return web.json_response({"ok": True, "etat": a.etat()})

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
        return web.json_response(cuisine.statistiques(jours))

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


def resume_service(cfg: Config) -> str:
    sv = cfg.service
    morceaux = [("nom demandé" if sv.demander_nom else "nom non demandé"),
                (f"retrait annoncé dans {sv.delai_retrait_min} min" if sv.delai_retrait_min else "pas d'heure de retrait"),
                (f"livraison proposée ({sv.delai_livraison_min} min)" if sv.livraison else "pas de livraison")]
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
    lignes.append(" Service : " + resume_service(cfg))
    lignes.append("")
    lignes.append(f" >>> Ouvrez http://localhost:{port}  (cuisine : http://localhost:{port}/cuisine)")
    lignes.append("=" * 66)
    return "\n".join(lignes)


async def _principal(port: int, port_wh: int, hote: str):
    cfg = Config.depuis_env()
    carte = Carte()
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

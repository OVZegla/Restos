"""Faux serveur OpenAI Realtime pour les tests automatisés (aucun appel payant, aucune clé réelle).

Il reproduit les points d'entrée décrits dans la documentation officielle :
  POST /v1/realtime/calls                (multipart sdp + session -> 201, SDP, Location)
  GET  /v1/realtime?call_id=…            (WebSocket du canal de contrôle serveur)
  POST /v1/realtime/calls/{id}/accept|reject|refer|hangup
  GET  /v1/models/{modele}
Les tests pilotent la conversation en envoyant des événements serveur et lisent les
événements client reçus. Ce n'est PAS une validation de la voix : seulement du protocole.

Mode démonstration pour le test navigateur :  python outils/faux_openai.py --port 9900 --scenario demo
"""
from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import sys

from aiohttp import web

CLE_VALIDE = "sk-test-faux-0000000000000000"
SDP_REPONSE = "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=faux\r\nt=0 0\r\n"


class Canal:
    """Un appel côté faux OpenAI : WebSocket de contrôle + journal des événements client."""

    def __init__(self, call_id, session=None):
        self.call_id = call_id
        self.session = session
        self.ws: web.WebSocketResponse | None = None
        self.recus: list[dict] = []
        self.nouveau = asyncio.Event()
        self.connecte = asyncio.Event()
        self.ferme = asyncio.Event()
        self._n = itertools.count(1)

    async def envoyer(self, evt: dict, event_id: str | None = None):
        evt = dict(evt)
        evt.setdefault("event_id", event_id or f"evt_{self.call_id}_{next(self._n)}")
        await self.ws.send_str(json.dumps(evt))
        await asyncio.sleep(0.01)
        return evt

    async def attendre(self, pred, delai=5.0) -> dict:
        """Attend un événement client vérifiant pred (parmi ceux pas encore consommés)."""
        fin = asyncio.get_running_loop().time() + delai
        while True:
            for e in self.recus:
                if not e.get("_lu") and pred(e):
                    e["_lu"] = True
                    return e
            reste = fin - asyncio.get_running_loop().time()
            if reste <= 0:
                raise TimeoutError(f"événement client attendu non reçu ; reçus : {[x.get('type') for x in self.recus]}")
            self.nouveau.clear()
            try:
                await asyncio.wait_for(self.nouveau.wait(), reste)
            except asyncio.TimeoutError:
                pass

    # ---------------------------------------------------------------- briques de conversation
    async def client_dit(self, item, texte, transcrire=True):
        await self.envoyer({"type": "input_audio_buffer.speech_started", "item_id": item, "audio_start_ms": 1000})
        await self.envoyer({"type": "input_audio_buffer.speech_stopped", "item_id": item, "audio_end_ms": 2500})
        if transcrire:
            await self.envoyer({"type": "conversation.item.input_audio_transcription.completed", "item_id": item,
                                "content_index": 0, "transcript": texte})

    async def appels_outils(self, rid, appels: list[tuple[str, str, dict]], statut="completed", event_id=None):
        """response.created puis response.done contenant des function_call. Retourne l'événement envoyé."""
        await self.envoyer({"type": "response.created", "response": {"id": rid, "status": "in_progress", "metadata": None}})
        sortie = [{"type": "function_call", "id": f"item_{cid}", "status": "completed", "name": n,
                   "call_id": cid, "arguments": json.dumps(a)} for cid, n, a in appels]
        return await self.envoyer({"type": "response.done", "response": {
            "id": rid, "status": statut, "output": sortie,
            "usage": {"input_token_details": {"text_tokens": 3000, "audio_tokens": 200,
                                              "cached_tokens_details": {"text_tokens": 2500, "audio_tokens": 0}},
                      "output_token_details": {"text_tokens": 40, "audio_tokens": 0}}}}, event_id=event_id)

    async def reponse_vocale(self, rid, texte, metadata=None, couper_apres_debut=None):
        """Réponse audio complète, ou interrompue par une prise de parole du client (couper_apres_debut=item)."""
        await self.envoyer({"type": "response.created", "response": {"id": rid, "status": "in_progress", "metadata": metadata}})
        await self.envoyer({"type": "output_audio_buffer.started", "response_id": rid})
        if couper_apres_debut:
            await self.envoyer({"type": "input_audio_buffer.speech_started", "item_id": couper_apres_debut,
                                "audio_start_ms": 5000})
            await self.envoyer({"type": "output_audio_buffer.cleared", "response_id": rid})
            await self.envoyer({"type": "response.output_audio_transcript.done", "response_id": rid, "transcript": texte})
            await self.envoyer({"type": "response.done", "response": {"id": rid, "status": "cancelled", "output": [],
                                                                       "usage": _usage_audio()}})
            return
        await self.envoyer({"type": "response.output_audio_transcript.done", "response_id": rid, "transcript": texte})
        await self.envoyer({"type": "response.done", "response": {"id": rid, "status": "completed", "output": [
            {"type": "message", "role": "assistant", "content": [{"type": "output_audio", "transcript": texte}]}],
            "usage": _usage_audio()}})
        await self.envoyer({"type": "output_audio_buffer.stopped", "response_id": rid})

    def sorties_outils(self) -> dict:
        return {e["item"]["call_id"]: json.loads(e["item"]["output"])
                for e in self.recus if e.get("type") == "conversation.item.create"
                and e.get("item", {}).get("type") == "function_call_output"}


def _usage_audio():
    return {"input_token_details": {"text_tokens": 3200, "audio_tokens": 150,
                                    "cached_tokens_details": {"text_tokens": 3000, "audio_tokens": 0}},
            "output_token_details": {"text_tokens": 30, "audio_tokens": 120}}


class FauxOpenAI:
    def __init__(self, scenario: str | None = None):
        self.canaux: dict[str, Canal] = {}
        self.requetes: list[tuple[str, str, object]] = []  # (méthode, chemin, corps)
        self.erreur_creation: tuple[int, dict] | None = None
        self.scenario = scenario
        self._ids = itertools.count(1)

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/v1/realtime/calls", self.creer)
        app.router.add_get("/v1/realtime", self.ws)
        app.router.add_post("/v1/realtime/calls/{id}/{action}", self.action)
        app.router.add_get("/v1/models/{m}", self.modele)
        return app

    def _auth(self, request) -> bool:
        return request.headers.get("Authorization") == f"Bearer {CLE_VALIDE}"

    async def creer(self, request):
        if not self._auth(request):
            return web.json_response({"error": {"code": "invalid_api_key", "message": "Incorrect API key provided: sk-abc***xyz"}}, status=401)
        if self.erreur_creation:
            statut, corps = self.erreur_creation
            return web.json_response(corps, status=statut)
        champs = {}
        async for part in await request.multipart():
            champs[part.name] = (await part.read()).decode()
        sdp, session = champs.get("sdp"), champs.get("session")
        if not sdp or not str(sdp).startswith("v=0") or not session:
            return web.json_response({"error": {"message": "sdp et session requis"}}, status=400)
        session = json.loads(session)
        self.requetes.append(("POST", "/v1/realtime/calls", session))
        cid = f"rtc_test_{next(self._ids)}"
        self.canaux[cid] = Canal(cid, session)
        return web.Response(status=201, text=SDP_REPONSE, content_type="application/sdp",
                            headers={"Location": f"/v1/realtime/calls/{cid}"})

    async def ws(self, request):
        if not self._auth(request):
            return web.Response(status=401)
        cid = request.query.get("call_id")
        canal = self.canaux.get(cid)
        if canal is None:
            return web.Response(status=404)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        canal.ws = ws
        canal.connecte.set()
        if self.scenario == "demo":
            asyncio.ensure_future(scenario_demo(canal))
        async for msg in ws:
            try:
                canal.recus.append(json.loads(msg.data))
            except ValueError:
                pass
            canal.nouveau.set()
        canal.ferme.set()
        return ws

    async def action(self, request):
        if not self._auth(request):
            return web.Response(status=401)
        cid, action = request.match_info["id"], request.match_info["action"]
        corps = await request.json() if request.can_read_body else None
        self.requetes.append(("POST", f"/{cid}/{action}", corps))
        if action == "accept":
            self.canaux.setdefault(cid, Canal(cid, corps))
            self.canaux[cid].session = corps
        if action == "hangup" and cid in self.canaux and self.canaux[cid].ws is not None:
            await self.canaux[cid].ws.close()
        return web.Response(status=200)

    async def modele(self, request):
        if not self._auth(request):
            return web.json_response({"error": {"code": "invalid_api_key", "message": "bad key"}}, status=401)
        m = request.match_info["m"]
        if m in ("gpt-realtime-2.1-mini", "gpt-transcribe"):
            return web.json_response({"id": m, "object": "model"})
        return web.json_response({"error": {"code": "model_not_found", "message": f"The model `{m}` does not exist"}}, status=404)

    def actions(self, action: str) -> list:
        return [r for r in self.requetes if r[1].endswith("/" + action)]


async def scenario_demo(c: Canal):
    """Conversation scriptée pour le test navigateur (carte réelle Chez Toto)."""
    await asyncio.sleep(0.3)
    await c.reponse_vocale("r0", "Bonjour, ici l'assistante IA de Chez Toto. Qu'est-ce que je vous prépare ?")
    await asyncio.sleep(0.5)
    await c.client_dit("u1", "Je vais prendre un cheese burger sauce andalouse et deux canettes coca.")
    await c.appels_outils("r1", [("c1", "ajouter_article", {"article_id": "POC-013", "quantite": 1, "choix": {"sauce": "Andalouse"}}),
                                 ("c2", "ajouter_article", {"article_id": "POC-053", "quantite": 2, "choix": {"parfum": "Coca"}})])
    await c.attendre(lambda e: e.get("type") == "response.create")
    await c.reponse_vocale("r2", c.sorties_outils()["c2"]["dire"])  # « Oui, pas de problème. Vous le voulez en américain ? »
    await asyncio.sleep(0.5)
    for i, suivante in enumerate(c.sorties_outils()["c2"].get("si_non", [])):  # dessert, puis « Avec ceci ? »
        await c.client_dit(f"u{2 + i}", "Non merci.")
        await c.reponse_vocale(f"r3{i}", suivante["dire"])
        await asyncio.sleep(0.3)
    await c.client_dit("u9", "C'est tout.")
    await c.appels_outils("r4", [("c3", "terminer_commande", {})])
    rc = await c.attendre(lambda e: e.get("type") == "response.create")
    sortie, n = c.sorties_outils()["c3"], 0
    while sortie.get("pas_encore_fini") and n < 4:  # « À quel nom ? » (et mode / adresse si livraison)
        await c.reponse_vocale(f"r6{n}", sortie["dire"])
        await asyncio.sleep(0.3)
        reponse = {"À quel nom ?": ("Dupont.", {"nom": "Dupont"}),
                   "À emporter ou en livraison ?": ("À emporter.", {"mode": "emporter"})}.get(
            sortie["dire"], ("Non merci.", {}))
        await c.client_dit(f"u1{n}", reponse[0])
        await c.appels_outils(f"r7{n}", [(f"c4{n}", "terminer_commande", reponse[1])])
        rc = await c.attendre(lambda e: e.get("type") == "response.create")
        sortie, n = c.sorties_outils()[f"c4{n}"], n + 1
    await c.reponse_vocale("r5", sortie["dire"], metadata=(rc.get("response") or {}).get("metadata"))

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9900)
    ap.add_argument("--scenario", default=None)
    a = ap.parse_args()
    print(f"Faux OpenAI sur http://127.0.0.1:{a.port} (clé attendue : {CLE_VALIDE})", file=sys.stderr)
    web.run_app(FauxOpenAI(a.scenario).app(), host="127.0.0.1", port=a.port, print=None)

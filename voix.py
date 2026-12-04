"""Transport OpenAI Realtime : sessions WebRTC (navigateur) et SIP (téléphone), canal de contrôle serveur.

Flux navigateur (interface unifiée, doc « Realtime API with WebRTC ») :
    navigateur --offre SDP--> serveur Python --multipart sdp+session--> POST /v1/realtime/calls
    réponse 201 : SDP answer + en-tête Location: /v1/realtime/calls/rtc_xxx  (call_id)
    serveur --WebSocket--> wss://api.openai.com/v1/realtime?call_id=rtc_xxx  (outils, panier, ticket)

Flux téléphone (doc « Realtime API with SIP ») :
    Twilio Elastic SIP Trunk -> sip:proj_xxx@sip.api.openai.com;transport=tls
    webhook realtime.call.incoming (signé) -> POST /v1/realtime/calls/{call_id}/accept
    puis même canal de contrôle WebSocket et même MoteurCommande.

La clé API ne quitte jamais ce processus : ni navigateur, ni journaux, ni messages d'erreur.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
import urllib.request
import uuid
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import aiohttp

import cuisine
import reglages
from commande import MoteurCommande, Service, consigne_salutation, instructions, outils  # noqa: F401

log = logging.getLogger("symps")

# --------------------------------------------------------------------------- secrets dans les journaux
_MOTIFS_SECRETS = [
    (re.compile(r"sk-[A-Za-z0-9_\-*]{4,}"), "sk-…(masqué)"),
    (re.compile(r"whsec_[A-Za-z0-9+/=_\-]{4,}"), "whsec_…(masqué)"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{8,}"), "Bearer …(masqué)"),
]


def masquer(texte) -> str:
    s = str(texte)
    for motif, rempl in _MOTIFS_SECRETS:
        s = motif.sub(rempl, s)
    for nom in ("OPENAI_API_KEY", "OPENAI_WEBHOOK_SECRET"):
        v = os.environ.get(nom)
        if v and len(v) >= 8:
            s = s.replace(v, "…(masqué)")
    return s


def proxy_pour(url: str) -> str | None:
    """Proxy HTTPS de l'environnement (HTTPS_PROXY / NO_PROXY) ; None sur un poste sans proxy.
    Nécessaire pour le WebSocket : aiohttp ne l'applique pas tout seul à ws_connect."""
    hote = urlsplit(url).hostname or ""
    if urllib.request.proxy_bypass(hote):
        return None
    proxies = urllib.request.getproxies()
    return proxies.get("https") or proxies.get("wss") or None


class FiltreSecrets(logging.Filter):
    def filter(self, record):
        record.msg = masquer(record.getMessage())
        record.args = ()
        return True


# --------------------------------------------------------------------------- configuration
@dataclass
class Config:
    cle: str | None = None
    secret_webhook: str | None = None
    modele: str = "gpt-realtime-2.1-mini"
    transcription: str = "gpt-transcribe"
    voix: str = "marin"
    vad: str = "semantic_vad"
    numero_equipe: str | None = None
    max_appels: int = 2
    duree_max_s: int = 300
    raccrocher_apres_confirmation: bool = True
    recap_final: bool = True
    base_api: str = "https://api.openai.com"
    tarifs: dict = field(default_factory=dict)
    service: Service = field(default_factory=Service)

    @classmethod
    def depuis_env(cls, env=None) -> "Config":
        env = os.environ if env is None else env
        tarifs = {}
        for k in ("audio_entree", "audio_entree_cache", "audio_sortie", "texte_entree", "texte_entree_cache",
                  "texte_sortie", "transcription_minute"):
            v = env.get("TARIF_" + k.upper())
            if v:
                tarifs[k] = float(v.replace(",", "."))
        numero = (env.get("NUMERO_EQUIPE") or "").strip().replace(" ", "")
        return cls(
            cle=(env.get("OPENAI_API_KEY") or "").strip() or None,
            secret_webhook=(env.get("OPENAI_WEBHOOK_SECRET") or "").strip() or None,
            modele=(env.get("REALTIME_MODEL") or "gpt-realtime-2.1-mini").strip(),
            transcription=(env.get("TRANSCRIPTION_MODEL") or "gpt-transcribe").strip(),
            voix=(env.get("VOIX") or "marin").strip(),
            vad=(env.get("DETECTION_TOUR") or "semantic_vad").strip(),
            numero_equipe=numero or None,
            max_appels=int(env.get("MAX_APPELS_SIMULTANES") or 2),
            duree_max_s=int(env.get("DUREE_MAX_APPEL_S") or 300),
            raccrocher_apres_confirmation=(env.get("RACCROCHER_APRES_CONFIRMATION") or "1").strip() not in ("0", "non", "false"),
            recap_final=(env.get("RECAP_FINAL") or "1").strip().lower() not in ("0", "non", "false"),
            base_api=(env.get("OPENAI_BASE_URL") or "https://api.openai.com").rstrip("/"),
            tarifs=tarifs,
            service=Service.depuis_env(env),
        )

    @property
    def base_ws(self) -> str:
        return self.base_api.replace("https://", "wss://").replace("http://", "ws://")

    @property
    def cible_transfert(self) -> str | None:
        n = self.numero_equipe
        if not n:
            return None
        if n.startswith(("tel:", "sip:")):
            return n
        if re.fullmatch(r"\+\d{8,15}", n):
            return "tel:" + n
        return None


# Voix proposées par l'API Realtime ; marin et cedar sont les plus récentes.
VOIX_REALTIME = ["marin", "cedar", "coral", "shimmer", "sage", "alloy", "ash", "ballad", "echo", "verse"]


def vocabulaire(catalogue: dict) -> str:
    """Indice pour la transcription : noms de la carte (« andalouse » plutôt que « Hannibal »)."""
    noms = []
    for a in catalogue["articles"]:
        for n in [a["libelle"]] + [v for c in a["choix"] for v in c["valeurs"]]:
            if n and n not in noms and len(n) < 30:
                noms.append(n)
    return ("Commande au téléphone dans une friterie du Nord. Mots possibles : "
            + ", ".join(noms))[:800]


def config_annonce(cfg: Config, voix: str | None = None) -> dict:
    """Session minimale : une seule phrase (fermé, lignes occupées), aucun outil, aucune autre réponse."""
    return {"type": "realtime", "model": cfg.modele, "output_modalities": ["audio"],
            "instructions": "Tu es une assistante vocale française. Dis seulement la phrase demandée, puis plus rien.",
            "audio": {"input": {"turn_detection": {"type": cfg.vad, "create_response": False, "interrupt_response": False}},
                      "output": {"voice": voix or cfg.voix}},
            "tools": [], "max_output_tokens": 300}


def config_session(catalogue: dict, canal: str, cfg: Config, voix: str | None = None,
                   service: Service | None = None) -> dict:
    service = service or cfg.service
    td = {"type": cfg.vad, "interrupt_response": True, "create_response": True}
    if cfg.vad == "server_vad":
        td.update(silence_duration_ms=550, prefix_padding_ms=300)
    return {
        "type": "realtime",
        "model": cfg.modele,
        "instructions": instructions(catalogue, canal, service),
        "output_modalities": ["audio"],
        "audio": {
            "input": {
                "transcription": {"model": cfg.transcription, "language": "fr",
                                  "prompt": vocabulaire(catalogue)},
                "turn_detection": td,
                "noise_reduction": {"type": "near_field" if canal == "navigateur" else "far_field"},
            },
            "output": {"voice": voix or cfg.voix},
        },
        "tools": outils(service),
        "tool_choice": "auto",
        # Garde-fou : une réponse ne peut pas dépasser ~50 s de parole (aucune phrase normale n'en approche).
        "max_output_tokens": 1200,
    }


# --------------------------------------------------------------------------- erreurs OpenAI -> français
class ErreurOpenAI(Exception):
    def __init__(self, statut: int, code: str, message: str, action: str):
        super().__init__(message)
        self.statut, self.code, self.message, self.action = statut, code, message, action

    def en_dict(self):
        return {"ok": False, "code": self.code, "statut_http": self.statut, "erreur": self.message,
                "action": self.action}


def traduire_erreur(statut: int, corps: str, cfg: Config) -> ErreurOpenAI:
    corps = masquer(corps or "")
    code, msg = None, None
    try:
        e = json.loads(corps).get("error") or {}
        code, msg = e.get("code") or e.get("type"), e.get("message")
    except (ValueError, AttributeError):
        pass
    brut = msg or re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", corps)).strip()[:300] or f"HTTP {statut}"
    brut = masquer(brut)
    if statut == 401:
        return ErreurOpenAI(statut, code or "cle_invalide", f"Clé API refusée par OpenAI : {brut}",
                            "Vérifiez OPENAI_API_KEY dans le fichier .env (clé du bon projet), puis redémarrez le serveur.")
    if statut == 429 and (code == "insufficient_quota" or "quota" in brut.lower()):
        return ErreurOpenAI(statut, code or "insufficient_quota", f"Quota OpenAI épuisé : {brut}",
                            "Ajoutez du crédit sur platform.openai.com > Settings > Billing, puis cliquez « Tester au micro ».")
    if statut == 429:
        return ErreurOpenAI(statut, code or "rate_limit", f"Trop de requêtes : {brut}",
                            "Patientez une minute puis réessayez.")
    if statut in (403, 404) or (code and "model" in str(code)) or "model" in brut.lower():
        return ErreurOpenAI(statut, code or "modele_inaccessible",
                            f"Modèle ou accès refusé (modèles demandés : {cfg.modele}, transcription {cfg.transcription}) : {brut}",
                            "Vérifiez dans platform.openai.com > Settings > Project > Limits que ces modèles sont "
                            "autorisés pour le projet. Aucun autre modèle n'est utilisé à la place.")
    if statut >= 500:
        return ErreurOpenAI(statut, code or "erreur_openai", f"OpenAI indisponible ({statut}) : {brut}",
                            "Réessayez dans quelques secondes. Si cela persiste, vérifiez status.openai.com.")
    return ErreurOpenAI(statut, code or "requete_refusee", f"Requête refusée par OpenAI ({statut}) : {brut}",
                        "Vérifiez la configuration (.env) ; le détail exact est affiché ci-dessus.")


# --------------------------------------------------------------------------- webhook signé
def verifier_signature(secret: str, entetes, corps: bytes, tolerance_s: int = 300,
                       maintenant: float | None = None) -> bool:
    """Vérification « Standard Webhooks » utilisée par OpenAI (webhook-id / -timestamp / -signature)."""
    wid = entetes.get("webhook-id")
    ts = entetes.get("webhook-timestamp")
    sig = entetes.get("webhook-signature")
    if not (secret and wid and ts and sig):
        return False
    try:
        ts_i = int(ts)
    except ValueError:
        return False
    if abs((maintenant or time.time()) - ts_i) > tolerance_s:
        return False
    cle = secret[len("whsec_"):] if secret.startswith("whsec_") else secret
    try:
        cle_b = base64.b64decode(cle)
    except Exception:
        cle_b = cle.encode()
    signe = f"{wid}.{ts}.".encode() + corps
    attendu = base64.b64encode(hmac.new(cle_b, signe, hashlib.sha256).digest()).decode()
    for partie in sig.split():
        version, _, valeur = partie.partition(",")
        if version == "v1" and hmac.compare_digest(valeur, attendu):
            return True
    return False


# --------------------------------------------------------------------------- un appel
class Appel:
    def __init__(self, gestion: "Gestionnaire", call_id: str, canal: str, catalogue: dict, client: str | None = None,
                 annonce: str | None = None, apres_annonce: str = "raccrocher"):
        self.g = gestion
        self.call_id = call_id
        self.id_local = call_id if canal == "telephone" else "nav_" + uuid.uuid4().hex[:12]
        self.canal = canal
        self.moteur = MoteurCommande(call_id, canal, catalogue, client=client,
                                     transfert_possible=bool(gestion.cfg.cible_transfert),
                                     tarifs=gestion.cfg.tarifs, recap_final=gestion.cfg.recap_final,
                                     service=gestion.service())
        # Annonce seule (fermé, lignes occupées) : une phrase, puis raccrocher ou passer l'équipe.
        self.annonce, self.apres_annonce = annonce, apres_annonce
        if annonce:
            self.moteur.annonce = apres_annonce
        self.statut = "connexion"  # connexion | ecoute | client_parle | reflexion | assistante_parle | termine | erreur
        self.erreur: dict | None = None
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self.tache: asyncio.Task | None = None
        self.fin_demandee = False
        self.debut = time.monotonic()
        self._envoi = asyncio.Lock()
        self._transfert_fait = False
        self._fin_programmee = False

    def etat(self) -> dict:
        e = self.moteur.etat_public()
        e.update(id=self.id_local, statut=self.statut, erreur_connexion=self.erreur,
                 duree_max_s=self.g.cfg.duree_max_s)
        return e

    async def envoyer(self, evt: dict):
        if self.ws is None or self.ws.closed:
            return
        async with self._envoi:
            await self.ws.send_str(json.dumps(evt, ensure_ascii=False))

    async def piloter(self, saluer: bool = True):
        """Ouvre le canal de contrôle WebSocket et traite les événements jusqu'à la fin de l'appel."""
        cfg = self.g.cfg
        url = f"{cfg.base_ws}/v1/realtime?call_id={self.call_id}"
        cuisine.debut_appel(self.call_id, self.canal)
        try:
            async with self.g.http.ws_connect(url, headers={"Authorization": f"Bearer {cfg.cle}"},
                                              proxy=proxy_pour(cfg.base_api), heartbeat=20,
                                              max_msg_size=16 * 1024 * 1024) as ws:
                self.ws = ws
                self.statut = "ecoute"
                if self.annonce:
                    await self.envoyer({"type": "response.create", "response": {
                        "instructions": f"Dis exactement, d'un ton aimable : « {self.annonce} » Rien d'autre."}})
                elif saluer:
                    await self.envoyer({"type": "response.create",
                                        "response": {"instructions": consigne_salutation(self.moteur.catalogue)}})
                limite = asyncio.get_running_loop().call_later(cfg.duree_max_s, lambda: asyncio.ensure_future(
                    self.raccrocher("durée maximale atteinte")))
                try:
                    async for msg in ws:
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            if msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSED):
                                break
                            continue
                        try:
                            evt = json.loads(msg.data)
                        except ValueError:
                            continue
                        await self._traiter(evt)
                finally:
                    limite.cancel()
        except aiohttp.WSServerHandshakeError as e:
            self._echec(traduire_erreur(e.status, e.message, cfg).en_dict())
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            self._echec({"ok": False, "code": "connexion", "erreur": f"Canal de contrôle coupé : {masquer(e)}",
                         "action": "Vérifiez la connexion Internet puis relancez « Tester au micro »."})
        finally:
            if not self.fin_demandee and self.statut != "erreur":
                self.statut = "termine"
            self.moteur.terminer("connexion fermée")
            self._persister()
            self.g.liberer(self)

    def _echec(self, err: dict):
        self.erreur = err
        self.statut = "erreur"
        log.warning("Appel %s : %s", self.id_local, masquer(err.get("erreur")))

    async def _traiter(self, evt: dict):
        typ = evt.get("type", "")
        if typ == "input_audio_buffer.speech_started":
            self.statut = "client_parle"
        elif typ == "input_audio_buffer.speech_stopped":
            self.statut = "reflexion"
        elif typ == "output_audio_buffer.started":
            self.statut = "assistante_parle"
        elif typ in ("output_audio_buffer.stopped", "output_audio_buffer.cleared"):
            self.statut = "ecoute"
        elif typ == "error":
            err = evt.get("error") or {}
            log.warning("Realtime %s : %s", self.id_local, masquer(err.get("message")))
            if err.get("code") in ("model_not_found", "invalid_api_key", "insufficient_quota"):
                self._echec(traduire_erreur(400, json.dumps({"error": err}), self.g.cfg).en_dict())
        sorties = await self.moteur.recevoir(evt)
        for s in sorties:
            await self.envoyer(s)
        # Téléphone : une fois l'au revoir (réponse « final ») entièrement joué, on raccroche
        # (sinon la ligne reste ouverte et facturée tant que le client n'a pas raccroché).
        if typ in ("output_audio_buffer.stopped", "response.done") and self.canal == "telephone" \
                and self.g.cfg.raccrocher_apres_confirmation and self.moteur.etat == "confirme" \
                and not self._fin_programmee:
            rid = evt.get("response_id") or (evt.get("response") or {}).get("id")
            r = self.moteur.reponses.get(rid) or {}
            apres = (r.get("role") or "").startswith("final") or (
                self.moteur.confirme_le is not None and (r.get("cree") or 0) >= self.moteur.confirme_le)
            if apres and r.get("statut") in ("completed", None) and not r.get("interrompue") and (
                    typ == "output_audio_buffer.stopped" or not self.moteur.buffer_audio_observe):
                self._fin_programmee = True
                asyncio.get_running_loop().call_later(1.5, lambda: asyncio.ensure_future(
                    self.raccrocher("commande confirmée, au revoir joué")))
        # Trolls répétés : on raccroche après « Je vais raccrocher. Bonne journée ! » (navigateur et téléphone).
        if typ in ("output_audio_buffer.stopped", "response.done") and self.moteur.raccrocher_pour_abus \
                and not self._fin_programmee:
            rid = evt.get("response_id") or (evt.get("response") or {}).get("id")
            r = self.moteur.reponses.get(rid) or {}
            if r.get("role") == "abus" and (typ == "output_audio_buffer.stopped" or not self.moteur.buffer_audio_observe):
                self._fin_programmee = True
                asyncio.get_running_loop().call_later(1.0, lambda: asyncio.ensure_future(
                    self.raccrocher("propos hors sujet ou insultes répétés")))
        # Annonce seule (fermé, lignes occupées) : la phrase jouée, on raccroche ou on passe l'équipe.
        if self.annonce and not self._fin_programmee and (
                typ == "output_audio_buffer.stopped" or (typ == "response.done" and not self.moteur.buffer_audio_observe)):
            self._fin_programmee = True
            if self.apres_annonce == "transferer":
                self.moteur.transfert_demande = "toutes les lignes de l'assistante sont occupées"
                self._transfert_fait = True
                asyncio.ensure_future(self._transferer())
            else:
                asyncio.get_running_loop().call_later(1.0, lambda: asyncio.ensure_future(
                    self.raccrocher("restaurant fermé, annonce jouée")))
        if typ in ("output_audio_buffer.stopped", "response.done") and self.moteur.transfert_demande \
                and not self._transfert_fait:
            if typ == "output_audio_buffer.stopped" or not self.moteur.buffer_audio_observe:
                self._transfert_fait = True
                asyncio.ensure_future(self._transferer())

    async def _transferer(self):
        cible = self.g.cfg.cible_transfert
        if not cible or self.canal != "telephone":
            return
        await asyncio.sleep(0.8)
        try:
            await self.g.post_json(f"/v1/realtime/calls/{self.call_id}/refer", {"target_uri": cible})
            self.moteur.journal.append({"role": "systeme", "texte": "Appel transféré à l'équipe."})
        except ErreurOpenAI as e:
            self.moteur.erreurs.append(f"Transfert impossible : {e.message}")

    async def raccrocher(self, raison: str = "raccroché"):
        if self.fin_demandee:
            return
        self.fin_demandee = True
        self.moteur.terminer(raison)
        self.statut = "termine"
        try:
            await self.g.post_json(f"/v1/realtime/calls/{self.call_id}/hangup", None)
        except ErreurOpenAI as e:
            log.info("Raccrochage %s : %s", self.id_local, e.message)
        except Exception as e:  # réseau
            log.info("Raccrochage %s : %s", self.id_local, masquer(e))
        if self.ws is not None and not self.ws.closed:
            await self.ws.close()

    def _persister(self):
        m = self.moteur
        statut = {"confirme": "commande confirmée", "abandonne": "abandonné sans ticket",
                  "transfere": "transféré à l'équipe"}.get(m.etat, m.etat)
        if self.statut == "erreur":
            statut = "erreur"
        cuisine.maj_appel(self.call_id, fin=time.strftime("%Y-%m-%dT%H:%M:%S"), statut=statut,
                          duree_s=round(time.monotonic() - self.debut, 1), cout_usd=m.cout_usd(),
                          usage=m.usage, latences_ms=m.latences_ms, etape=m.etape(),
                          erreur=(self.erreur or {}).get("erreur") or ("; ".join(m.erreurs[-3:]) or None))


# --------------------------------------------------------------------------- gestionnaire
class Gestionnaire:
    def __init__(self, cfg: Config, carte):
        self.cfg = cfg
        self.carte = carte
        self.appels: dict[str, Appel] = {}
        self.termines: dict[str, Appel] = {}
        self.webhooks_vus: dict[str, float] = {}
        self.http: aiohttp.ClientSession | None = None

    async def ouvrir(self):
        if self.http is None:
            self.http = aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=40))

    async def fermer(self):
        for a in list(self.appels.values()):
            await a.raccrocher("arrêt du serveur")
        if self.http:
            await self.http.close()

    def _entetes(self):
        return {"Authorization": f"Bearer {self.cfg.cle}"}

    def actifs(self) -> int:
        return sum(1 for a in self.appels.values() if a.statut not in ("termine", "erreur"))

    def liberer(self, a: Appel):
        self.appels.pop(a.id_local, None)
        self.termines[a.id_local] = a
        while len(self.termines) > 30:
            self.termines.pop(next(iter(self.termines)))

    def trouver(self, id_local: str) -> Appel | None:
        return self.appels.get(id_local) or self.termines.get(id_local)

    async def post_json(self, chemin: str, corps: dict | None):
        await self.ouvrir()
        async with self.http.post(self.cfg.base_api + chemin, headers=self._entetes(), json=corps) as r:
            texte = await r.text()
            if r.status >= 300:
                raise traduire_erreur(r.status, texte, self.cfg)
            return texte

    def service(self) -> Service:
        """Service du moment : .env, puis réglages de la page (sans redémarrage)."""
        try:
            return reglages.service(self.cfg.service)
        except Exception as e:  # base illisible : on garde le .env plutôt que de perdre l'appel
            log.warning("Réglages illisibles, valeurs du .env utilisées : %s", masquer(e))
            return self.cfg.service

    def _catalogue(self):
        c = self.carte.charger()
        if c is None or self.carte.erreur:
            raise ErreurOpenAI(0, "carte", f"Carte indisponible : {self.carte.erreur}",
                               "Corrigez le classeur ou MENU_XLSX dans .env, puis cliquez « Recharger la carte ».")
        return c

    # ------------------------------------------------------------------ navigateur
    async def session_navigateur(self, offre_sdp: str, voix: str | None = None) -> tuple[str, Appel]:
        if voix and voix not in VOIX_REALTIME:
            raise ErreurOpenAI(0, "voix_inconnue", f"Voix inconnue : {voix}.",
                               "Choisissez une voix dans la liste de la page.")
        if not self.cfg.cle:
            raise ErreurOpenAI(0, "cle_absente", "Aucune clé OpenAI configurée.",
                               "Copiez config.exemple en .env, renseignez OPENAI_API_KEY, puis redémarrez le serveur.")
        if self.actifs() >= self.cfg.max_appels:
            raise ErreurOpenAI(0, "capacite", f"Déjà {self.actifs()} appel(s) en cours (limite {self.cfg.max_appels}).",
                               "Raccrochez l'appel en cours ou attendez qu'il se termine.")
        catalogue = self._catalogue()
        await self.ouvrir()
        form = aiohttp.FormData()
        form.add_field("sdp", offre_sdp, content_type="application/sdp")
        form.add_field("session", json.dumps(config_session(catalogue, "navigateur", self.cfg, voix, self.service()),
                                             ensure_ascii=False),
                       content_type="application/json")
        try:
            async with self.http.post(self.cfg.base_api + "/v1/realtime/calls", data=form,
                                      headers=self._entetes()) as r:
                texte = await r.text()
                if r.status >= 300:
                    raise traduire_erreur(r.status, texte, self.cfg)
                location = r.headers.get("Location", "")
        except aiohttp.ClientError as e:
            raise ErreurOpenAI(0, "reseau", f"Connexion à OpenAI impossible : {masquer(e)}",
                               "Vérifiez la connexion Internet (ou le pare-feu) puis réessayez.")
        call_id = location.rstrip("/").split("/")[-1] if location else ""
        if not call_id:
            raise ErreurOpenAI(r.status, "location_absente", "Réponse OpenAI sans identifiant d'appel (Location).",
                               "Réessayez ; si cela persiste, signalez-le avec l'heure de l'essai.")
        appel = Appel(self, call_id, "navigateur", catalogue)
        self.appels[appel.id_local] = appel
        # La salutation est déclenchée par le navigateur à l'ouverture du canal de données
        # (audio WebRTC alors connecté) : aucun mot perdu en début d'appel.
        appel.tache = asyncio.ensure_future(appel.piloter(saluer=False))
        return texte, appel

    # ------------------------------------------------------------------ téléphone
    async def webhook(self, entetes, corps: bytes) -> tuple[int, str]:
        if not self.cfg.secret_webhook:
            return 503, "SIP désactivé : OPENAI_WEBHOOK_SECRET absent du .env"
        if not verifier_signature(self.cfg.secret_webhook, entetes, corps):
            log.warning("Webhook rejeté : signature invalide")
            return 400, "signature invalide"
        wid = entetes.get("webhook-id")
        maintenant = time.time()
        for k, t in list(self.webhooks_vus.items()):
            if maintenant - t > 3600:
                del self.webhooks_vus[k]
        if wid in self.webhooks_vus:
            return 200, "déjà reçu"
        self.webhooks_vus[wid] = maintenant
        try:
            evt = json.loads(corps)
        except ValueError:
            return 400, "JSON invalide"
        if evt.get("type") != "realtime.call.incoming":
            return 200, "ignoré"
        data = evt.get("data") or {}
        call_id = data.get("call_id")
        if not call_id or call_id in self.appels or call_id in self.termines:
            return 200, "déjà traité"
        de = next((h.get("value") for h in data.get("sip_headers") or [] if str(h.get("name")).lower() == "from"), None)
        client = None
        if de:
            m = re.search(r"(\+?\d{6,15})", de)
            client = m.group(1) if m else None
        asyncio.ensure_future(self._prendre_appel(call_id, client))
        return 200, "ok"

    async def _prendre_appel(self, call_id: str, client: str | None):
        try:
            if not self.cfg.cle:
                raise ErreurOpenAI(0, "cle_absente", "OPENAI_API_KEY absente", "")
            catalogue = self._catalogue()
            sv = self.service()
            annonce, apres = None, "raccrocher"
            if self.actifs() >= self.cfg.max_appels:
                if not self.cfg.cible_transfert:
                    await self.post_json(f"/v1/realtime/calls/{call_id}/reject", {"status_code": 486})
                    log.info("Appel %s refusé : capacité atteinte", call_id)
                    return
                annonce, apres = "Toutes nos lignes sont occupées, je vous passe le restaurant.", "transferer"
            elif not reglages.est_ouvert(sv):
                annonce = reglages.phrase_fermeture(sv, catalogue["restaurant"])
            appel = Appel(self, call_id, "telephone", catalogue, client=client, annonce=annonce, apres_annonce=apres)
            self.appels[appel.id_local] = appel
            await self.post_json(f"/v1/realtime/calls/{call_id}/accept",
                                 config_annonce(self.cfg) if annonce else
                                 config_session(catalogue, "telephone", self.cfg, service=sv))
            appel.tache = asyncio.ensure_future(appel.piloter())
        except ErreurOpenAI as e:
            log.warning("Appel téléphonique %s non pris : %s", call_id, e.message)
            a = self.appels.get(call_id)
            if a:
                a._echec(e.en_dict())
                self.liberer(a)
            try:
                await self.post_json(f"/v1/realtime/calls/{call_id}/reject", {"status_code": 503})
            except Exception:
                pass

    # ------------------------------------------------------------------ diagnostic sans session payante
    async def diagnostic(self) -> dict:
        if not self.cfg.cle:
            return {"ok": False, "erreur": "OPENAI_API_KEY absente du .env",
                    "action": "Copiez config.exemple en .env et renseignez la clé."}
        await self.ouvrir()
        res = {"ok": True, "modeles": {}}
        for m in (self.cfg.modele, self.cfg.transcription):
            try:
                async with self.http.get(f"{self.cfg.base_api}/v1/models/{m}", headers=self._entetes()) as r:
                    t = await r.text()
                    if r.status == 200:
                        res["modeles"][m] = "accessible"
                    else:
                        e = traduire_erreur(r.status, t, self.cfg)
                        res["modeles"][m] = e.message
                        res.update(ok=False, erreur=e.message, action=e.action)
            except aiohttp.ClientError as e:
                res.update(ok=False, erreur=f"Connexion à OpenAI impossible : {masquer(e)}",
                           action="Vérifiez la connexion Internet.")
                break
        return res

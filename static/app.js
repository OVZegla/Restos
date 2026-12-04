// Page de test au micro. Aucune clé ici : le navigateur envoie son offre SDP au serveur Python,
// qui ouvre la session OpenAI Realtime et pilote les outils. Le canal de données ne sert qu'à
// afficher qui parle ; les prix, le panier et le ticket viennent uniquement du serveur.
"use strict";

const $ = (id) => document.getElementById(id);
const euros = (c) => (c < 0 ? "-" : "") + Math.floor(Math.abs(c) / 100) + "," + String(Math.abs(c) % 100).padStart(2, "0") + " €";

let pc = null, dc = null, flux = null, audioEl = null, appelId = null, sondage = null, analyse = null;
let etatGeneral = null;
let dernierDc = 0, dernierEtat = null, carteArticles = [], verifLignes = [], verifResultat = null;

const STATUTS = {
  repos: ["●", "Prêt à prendre un appel"],
  connexion: ["◌", "Connexion…"],
  ecoute: ["🎙️", "Appel en cours"],
  client_parle: ["🗣️", "Le client parle"],
  reflexion: ["…", "L'assistante réfléchit"],
  assistante_parle: ["🔊", "L'assistante parle"],
  termine: ["■", "Appel terminé"],
  erreur: ["⚠️", "Erreur — voir ci-dessous"],
};

function statut(cle, texte) {
  const s = $("statut");
  s.className = "statut " + cle;
  const [icone, defaut] = STATUTS[cle] || STATUTS.repos;
  $("statut-icone").textContent = icone;
  $("statut-texte").textContent = texte || defaut;
}

function erreur(titre, action) {
  $("erreur").hidden = false;
  $("erreur-titre").textContent = titre;
  $("erreur-action").textContent = action || "";
  statut("erreur");
}
function effacerErreur() { $("erreur").hidden = true; }

function el(tag, attrs = {}, ...enfants) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v);
  }
  for (const c of enfants) if (c !== null && c !== undefined) e.append(c instanceof Node ? c : String(c));
  return e;
}

async function api(chemin, options = {}) {
  const r = await fetch(chemin, options);
  const t = await r.text();
  let j = null;
  try { j = JSON.parse(t); } catch (_) { j = { ok: false, erreur: t }; }
  if (!r.ok && j.ok === undefined) j.ok = false;
  return j;
}

// ---------------------------------------------------------------- choix de la voix (mémorisé dans ce navigateur)
function remplirVoix(e) {
  const s = $("voix");
  if (!e.voix_disponibles || s.options.length) return;
  const memo = localStorage.getItem("symps-voix");
  for (const v of e.voix_disponibles) s.append(el("option", { value: v }, v + (v === e.voix ? " (par défaut)" : "")));
  s.value = e.voix_disponibles.includes(memo) ? memo : e.voix;
}

// ---------------------------------------------------------------- état général et carte
async function chargerEtat() {
  const e = await api("/api/etat");
  etatGeneral = e;
  remplirVoix(e);
  const c = e.carte || {};
  const b = $("carte-bandeau");
  if (!c.ok && c.erreur && !c.type) {
    b.className = "bandeau erreur"; b.textContent = "Carte indisponible : " + c.erreur;
  } else if (c.fictive) {
    b.className = "bandeau fictive";
    b.textContent = `Carte fictive — ${c.restaurant} — ${c.nb_articles} articles (aucun classeur Excel trouvé)`;
  } else {
    b.className = c.erreur ? "bandeau erreur" : "bandeau";
    b.textContent = `Carte active : ${c.fichier} — feuille « ${c.feuille} » — ${c.nb_articles} articles importés` +
      (c.nb_a_verifier ? `, ${c.nb_a_verifier} à vérifier` : "") + (c.modifie_le ? ` — modifié le ${c.modifie_le.replace("T", " à ")}` : "") +
      (c.erreur ? " — ERREUR : " + c.erreur : "");
  }
  if (c.restaurant) { $("titre").textContent = c.restaurant; document.title = "Symp's — " + c.restaurant; }
  const cfg = $("config");
  cfg.replaceChildren(
    el("li", {}, "Clé OpenAI : ", e.cle_configuree ? "configurée (jamais affichée)" : "ABSENTE — ajoutez OPENAI_API_KEY dans .env puis redémarrez"),
    el("li", {}, `Modèle : ${e.modele} — voix ${e.voix} — transcription ${e.transcription}`),
    el("li", {}, "Téléphone : ", e.telephone.webhook ? "webhook SIP actif" : "non configuré (micro local uniquement)",
      e.telephone.transfert ? " — transfert vers l'équipe configuré" : ""),
    el("li", {}, `Appels en cours : ${e.appels_actifs}/${e.max_appels} — durée max ${e.duree_max_s} s`),
    e.service ? el("li", {}, "Service : " + e.service.resume + " (réglable dans .env)") : null,
  );
  if (!e.cle_configuree) $("btn-micro").title = "Clé OpenAI absente";
  return e;
}

async function chargerCarte() {
  const r = await api("/api/carte");
  carteArticles = r.ok ? r.articles : [];
  const sel = $("v-article");
  sel.replaceChildren(el("option", { value: "" }, "— article —"));
  let groupe = null, cat = null;
  for (const a of carteArticles) {
    if (!a.disponible) continue;
    if (a.categorie !== cat) { cat = a.categorie; groupe = el("optgroup", { label: cat }); sel.append(groupe); }
    groupe.append(el("option", { value: a.id }, `${a.nom}`));
  }
  majChampsVerif();
  afficherCarte();
  const av = $("a-verifier");
  av.replaceChildren(...(r.a_verifier || []).map((a) => el("li", {}, `${a.id} ${a.nom} — ${a.raison}`)));
  if (!(r.a_verifier || []).length) av.append(el("li", {}, "Aucun."));
}

// Onglet « Carte » : les articles vendus, par rubrique, avec leurs prix (ceux du classeur).
function afficherCarte() {
  const div = $("carte-liste");
  const rub = new Map();
  for (const a of carteArticles) {
    if (!a.disponible) continue;
    if (!rub.has(a.categorie)) rub.set(a.categorie, []);
    rub.get(a.categorie).push(a);
  }
  if (!rub.size) { div.textContent = "Aucun article vendable."; return; }
  div.replaceChildren(...[...rub].map(([cat, arts]) => el("div", { class: "rubrique" }, el("h3", {}, cat),
    ...arts.map((a) => {
      const prix = a.variantes.map((v) => (a.variantes.length > 1 && v.libelle ? v.libelle + " " : "") + euros(v.prix)).join(" · ");
      const det = [...a.options.map((o) => `${o.libelle} +${euros(o.prix)}`), ...a.choix.filter((c) => c.id !== "sauce").map((c) => c.valeurs.join(", "))];
      return el("div", { class: "article", title: a.id }, el("span", { class: "nom" }, a.nom, det.length ? el("span", { class: "detail" }, det.join(" · ")) : null),
        el("span", { class: "points" }), el("span", { class: "prix" }, prix));
    }))));
}

function majChampsVerif() {
  const a = carteArticles.find((x) => x.id === $("v-article").value);
  const v = $("v-variante"), o = $("v-options"), c = $("v-choix");
  v.replaceChildren(); o.replaceChildren(); c.replaceChildren(); c.hidden = true;
  if (!a) { v.hidden = true; return; }
  v.hidden = a.variantes.length < 2;
  for (const x of a.variantes) v.append(el("option", { value: x.id }, `${x.libelle || "prix"} ${euros(x.prix)}`));
  for (const x of a.options) o.append(el("label", {}, el("input", { type: "checkbox", value: x.id }), ` ${x.libelle} +${euros(x.prix)} `));
  if (a.choix.length) {
    c.hidden = false;
    for (const x of a.choix[0].valeurs) c.append(el("option", { value: x }, x));
  }
}

async function recalculerVerif() {
  const r = await api("/api/verifier", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ lignes: verifLignes }) });
  verifResultat = r.ok ? r : null;
  const tb = $("v-table").querySelector("tbody");
  tb.replaceChildren();
  if (r.ok) {
    for (const l of r.lignes) {
      tb.append(el("tr", {}, el("td", {}, l.quantite), el("td", {}, l.designation), el("td", {}, l.prix_unitaire_texte),
        el("td", {}, l.sous_total_texte), el("td", { class: "petit" }, l.sources),
        el("td", {}, el("button", { class: "discret", onclick: () => { retirerVerif(l); } }, "✕"))));
    }
    for (const e of r.erreurs) tb.append(el("tr", {}, el("td", { colspan: 6, class: "petit" }, "⚠️ " + e.erreur)));
    $("v-total").textContent = r.total_texte;
  }
  majControle();
}

// Les choix (sauce, boisson du menu, plat du menu enfant) ne changent pas le prix : ils ne comptent pas
// dans la comparaison attendu / ticket.
function cleLigne(l) {
  const opts = [...(l.options || [])].sort().join("+");
  return `${l.article_id}|${l.variante || ""}|${opts}`;
}

function retirerVerif(ligne) {
  const k = cleLigne(ligne);
  verifLignes = verifLignes.filter((d) => {
    const a = carteArticles.find((x) => x.id === d.article_id);
    const variante = d.variante || (a && a.variantes[0].id);
    return cleLigne({ article_id: d.article_id, variante, options: d.options, choix: d.choix ? { c: d.choix } : {} }) !== k;
  });
  recalculerVerif();
}

// ---------------------------------------------------------------- appel micro
async function demarrer() {
  effacerErreur();
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    return erreur("Ce navigateur ne donne pas accès au micro.", "Ouvrez la page avec Chrome, Edge ou Firefox à l'adresse http://localhost:8080 (pas via une adresse IP du réseau).");
  }
  $("btn-micro").disabled = true;
  $("voix").disabled = true;
  statut("connexion", "Autorisation du micro…");
  $("chrono").textContent = "00:00";
  try {
    flux = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
  } catch (e) {
    $("btn-micro").disabled = false;
    $("voix").disabled = false;
    if (e.name === "NotAllowedError") return erreur("Micro refusé.", "Cliquez sur l'icône du cadenas ou du micro dans la barre d'adresse, autorisez le micro pour localhost, puis « Réessayer ».");
    if (e.name === "NotFoundError") return erreur("Aucun micro détecté.", "Branchez un micro ou un casque, puis « Réessayer ».");
    if (e.name === "NotReadableError") return erreur("Le micro est utilisé par une autre application.", "Fermez Teams, Zoom ou l'enregistreur en cours, puis « Réessayer ».");
    return erreur("Micro inaccessible : " + e.message, "Vérifiez les réglages son du système, puis « Réessayer ».");
  }
  statut("connexion");
  try {
    pc = new RTCPeerConnection();
    audioEl = new Audio(); audioEl.autoplay = true;
    pc.ontrack = (ev) => { audioEl.srcObject = ev.streams[0]; mesurer(ev.streams[0], "niv-voix"); };
    pc.addTrack(flux.getAudioTracks()[0], flux);
    mesurer(flux, "niv-micro");
    dc = pc.createDataChannel("oai-events");
    dc.addEventListener("message", (m) => { try { evenement(JSON.parse(m.data)); } catch (_) { } });
    // Seul événement envoyé par le navigateur : « parle en premier » une fois l'audio connecté.
    // La consigne de salutation vient du serveur (une seule fois, au début de l'appel).
    dc.addEventListener("open", () => {
      const sal = etatGeneral && etatGeneral.salutation;
      dc.send(JSON.stringify(sal ? { type: "response.create", response: { instructions: sal } } : { type: "response.create" }));
    }, { once: true });
    pc.addEventListener("connectionstatechange", () => {
      if (!pc) return;
      if (pc.connectionState === "failed" || pc.connectionState === "disconnected") {
        erreur("Connexion audio perdue.", "Le panier non confirmé est abandonné (aucun ticket). Vérifiez Internet puis cliquez « Réessayer » pour un nouvel appel.");
        raccrocher(true);
      }
    });
    const offre = await pc.createOffer();
    await pc.setLocalDescription(offre);
    const voix = $("voix").value;
    const r = await fetch("/api/session" + (voix ? "?voix=" + encodeURIComponent(voix) : ""), { method: "POST", body: offre.sdp, headers: { "Content-Type": "application/sdp" } });
    if (!r.ok) {
      let j; try { j = await r.json(); } catch (_) { j = { erreur: "Réponse inattendue du serveur (" + r.status + ")" }; }
      nettoyer();
      $("btn-micro").disabled = false;
      return erreur(j.erreur || "Session refusée.", j.action || "");
    }
    appelId = r.headers.get("X-Appel-Id");
    await pc.setRemoteDescription({ type: "answer", sdp: await r.text() });
    $("btn-raccrocher").disabled = false;
    $("journal").replaceChildren();
    demarrerChrono();
    statut("ecoute");
    sondage = setInterval(suivre, 500);
  } catch (e) {
    nettoyer();
    $("btn-micro").disabled = false;
    erreur("Connexion impossible : " + e.message, "Vérifiez que le serveur tourne (fenêtre de commande ouverte), puis « Réessayer ».");
  }
}

function evenement(ev) {
  dernierDc = Date.now();
  switch (ev.type) {
    case "input_audio_buffer.speech_started": statut("client_parle"); break;
    case "input_audio_buffer.speech_stopped": statut("reflexion"); break;
    case "output_audio_buffer.started": statut("assistante_parle"); break;
    case "output_audio_buffer.stopped": case "output_audio_buffer.cleared": statut("ecoute"); break;
    case "error": if (ev.error) ajouterJournal({ role: "systeme", texte: "Erreur OpenAI : " + (ev.error.message || ev.error.code) }); break;
  }
}

function mesurer(stream, idMeter) {
  try {
    analyse = analyse || new (window.AudioContext || window.webkitAudioContext)();
    const src = analyse.createMediaStreamSource(stream);
    const an = analyse.createAnalyser(); an.fftSize = 512; src.connect(an);
    const buf = new Uint8Array(an.fftSize);
    const tick = () => {
      if (!pc) { $(idMeter).value = 0; return; }
      an.getByteTimeDomainData(buf);
      let m = 0; for (const v of buf) m = Math.max(m, Math.abs(v - 128));
      $(idMeter).value = Math.min(1, m / 64);
      requestAnimationFrame(tick);
    };
    tick();
  } catch (_) { }
}

async function suivre() {
  if (!appelId) return;
  const e = await api("/api/appels/" + encodeURIComponent(appelId));
  if (!e || e.ok === false) return;
  dernierEtat = e;
  afficherAppel(e);
  if (e.statut === "erreur" && e.erreur_connexion) {
    erreur(e.erreur_connexion.erreur, e.erreur_connexion.action);
    raccrocher(true);
  } else if (e.statut === "termine" && pc) {
    raccrocher(true);
    statut("termine", e.ticket ? `Appel terminé — ticket n°${e.ticket.numero} enregistré.` : "Appel terminé sans commande confirmée (aucun ticket).");
  }
}

function ajouterJournal(j) {
  const qui = j.role === "client" ? "Client" : j.role === "assistante" ? "Assistante" : "Info";
  $("journal").append(el("div", { class: "tour " + j.role + (j.interrompue ? " interrompue" : "") },
    el("span", { class: "qui" }, qui), el("span", { class: "quoi" }, j.texte + (j.interrompue ? " (interrompue)" : ""))));
}

// ---------------------------------------------------------------- chrono et onde
let chronoDebut = null, chronoTimer = null;
function demarrerChrono() {
  chronoDebut = Date.now();
  clearInterval(chronoTimer);
  const maj = () => {
    const s = Math.floor((Date.now() - chronoDebut) / 1000);
    $("chrono").textContent = String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");
  };
  maj(); chronoTimer = setInterval(maj, 1000);
}
function arreterChrono() { clearInterval(chronoTimer); chronoTimer = null; }

// Onde façon oscilloscope : barres qui défilent, hauteur = niveau du micro ou de l'assistante.
const onde = { niveaux: new Array(120).fill(0), phase: 0 };
function dessinerOnde() {
  const c = $("onde");
  const w = c.clientWidth, h = c.clientHeight, r = window.devicePixelRatio || 1;
  if (c.width !== w * r || c.height !== h * r) { c.width = w * r; c.height = h * r; }
  const g = c.getContext("2d");
  g.setTransform(r, 0, 0, r, 0, 0);
  g.clearRect(0, 0, w, h);
  const actif = !!pc;
  const niv = actif ? Math.max($("niv-micro").value, $("niv-voix").value) : 0;
  onde.phase += 0.06;
  // au repos : légère respiration pour que la carte ne paraisse pas figée
  const repos = 0.035 + 0.025 * Math.sin(onde.phase);
  onde.niveaux.push(Math.max(niv, actif ? 0.03 : repos));
  const pas = 9, n = Math.ceil(w / pas);
  while (onde.niveaux.length > n) onde.niveaux.shift();
  const voix = actif && $("niv-voix").value > $("niv-micro").value;
  for (let i = 0; i < onde.niveaux.length; i++) {
    const x = w - (onde.niveaux.length - i) * pas + pas / 2;
    const a = Math.min(1, onde.niveaux[i] * 1.6);
    const hb = Math.max(4, a * (h - 20));
    const lum = 0.55 + 0.45 * a;
    g.fillStyle = voix ? `rgba(255,255,255,${lum})` : `rgba(150,200,255,${lum})`;
    g.beginPath();
    g.roundRect ? g.roundRect(x - 2, h / 2 - hb / 2, 4, hb, 2) : g.rect(x - 2, h / 2 - hb / 2, 4, hb);
    g.fill();
  }
  requestAnimationFrame(dessinerOnde);
}

// ---------------------------------------------------------------- onglets
function ouvrirOnglet(nom) {
  for (const b of document.querySelectorAll(".onglet")) b.classList.toggle("actif", b.dataset.onglet === nom);
  for (const p of document.querySelectorAll(".panneau")) p.hidden = p.id !== "onglet-" + nom;
  if (nom === "tickets") chargerTickets();
  if (nom === "bord") chargerBord();
  history.replaceState(null, "", nom === "appels" ? location.pathname : "#" + nom);
}

function afficherAppel(e) {
  const tb = $("panier").querySelector("tbody");
  tb.replaceChildren(...e.panier.lignes.map((l) => el("tr", { title: `${l.prix_unitaire_texte} l'unité — ${l.sources}` },
    el("td", {}, `${l.quantite} ×`), el("td", {}, l.designation), el("td", {}, l.sous_total_texte))));
  $("panier-total").textContent = e.panier.total_texte;
  const te = $("ticket-etat");
  te.className = "ticket-etat" + (e.ticket ? " envoye" : "");
  te.textContent = e.ticket ? `Envoyé en cuisine — n°${e.ticket.numero}` :
    e.recap && !e.recap.complet ? "À confirmer" :
    ["abandonne", "termine"].includes(e.etat) ? "Non envoyé (appel terminé)" :
    e.panier.lignes.length ? "En cours" : "En attente de la commande";
  const ic = e.infos_client || {};
  const tc = $("ticket-client");
  const client = e.ticket ? e.ticket : { nom: ic.nom, mode: ic.mode, adresse: ic.adresse, heure_prevue: ic.heure_prevue };
  tc.hidden = !(client.nom || client.mode || client.adresse || client.heure_prevue);
  tc.replaceChildren(...lignesClient(client));
  const j = $("journal");
  j.replaceChildren();
  for (const x of e.journal) ajouterJournal(x);
  j.scrollTop = j.scrollHeight;
  const lat = e.latence_mediane_ms != null ? `${e.latence_mediane_ms} ms (médiane sur ${e.latences_ms.length})` : "—";
  $("appel-infos").textContent = `Durée ${Math.round(e.duree_s)} s / ${e.duree_max_s} s — coût IA estimé ${e.cout_usd.toFixed(4)} $ — ` +
    `délai fin de parole → début de réponse : ${lat}` + (e.recap ? ` — récapitulatif ${e.recap.complet ? "entendu en entier" : e.recap.interrompu ? "interrompu" : "en cours"}` : "") +
    (e.erreurs && e.erreurs.length ? " — " + e.erreurs.join(" ; ") : "") +
    (e.cout_detail && e.usage && e.usage.reponses ? `\nDétail du coût (${e.usage.reponses} réponses de l'IA) : ` + [
      ["voix de l'assistante", e.cout_detail.voix_assistante], ["voix du client", e.cout_detail.voix_client_nouvelle],
      ["voix relue (cache)", e.cout_detail.voix_relue_en_cache], ["consignes et texte", e.cout_detail.consignes_et_texte],
      ["transcription", e.cout_detail.transcription]].map(([n, v]) => `${n} ${v.toFixed(4)} $`).join(" · ") : "");
  // Indicateur : canal de données WebRTC en priorité, sinon état vu par le serveur.
  if (pc && Date.now() - dernierDc > 1500 && STATUTS[e.statut] && !["termine", "erreur"].includes(e.statut)
      && !$("statut").className.includes(e.statut)) statut(e.statut);
  majControle();
}

function nettoyer() {
  $("voix").disabled = false;
  arreterChrono();
  if (sondage) { clearInterval(sondage); sondage = null; }
  try { if (dc) dc.close(); } catch (_) { }
  try { if (pc) pc.close(); } catch (_) { }
  if (flux) flux.getTracks().forEach((t) => t.stop());
  if (audioEl) { audioEl.srcObject = null; }
  pc = null; dc = null; flux = null;
}

async function raccrocher(deja) {
  const id = appelId;
  nettoyer();
  $("btn-raccrocher").disabled = true;
  $("btn-micro").disabled = false;
  if (!$("statut").className.includes("erreur")) statut("termine", "Fin de l'appel…");
  if (id && !deja) {
    const r = await api("/api/appels/" + encodeURIComponent(id) + "/raccrocher", { method: "POST" });
    if (r.etat) { dernierEtat = r.etat; afficherAppel(r.etat); }
  } else if (id) {
    const e = await api("/api/appels/" + encodeURIComponent(id));
    if (e && e.ok !== false) { dernierEtat = e; afficherAppel(e); }
  }
  if (!$("statut").className.includes("erreur")) {
    statut("termine", dernierEtat && dernierEtat.ticket ? `Appel terminé — ticket n°${dernierEtat.ticket.numero}.` : "Appel terminé sans commande confirmée : aucun ticket.");
  }
  chargerTickets();
}

// ---------------------------------------------------------------- contrôle attendu / entendu / ticket
function lireSaisie() {
  const v = $("saisie-entendu").value.trim().replace("€", "").replace(/\s/g, "").replace(",", ".");
  if (!v) return null;
  if (!/^\d+(\.\d{1,2})?$/.test(v)) return NaN;
  return Math.round(parseFloat(v) * 100);
}

function majControle() {
  const e = dernierEtat;
  const attendu = verifResultat && verifResultat.lignes.length ? verifResultat.total : null;
  $("ctrl-attendu").textContent = attendu != null ? euros(attendu) : "—";
  let entendu = lireSaisie();
  let source = "saisi par vous";
  if (entendu === null && e && e.entendu && e.entendu.montant != null) {
    entendu = e.entendu.montant;
    source = `d'après la transcription de la ${e.entendu.source} : « ${e.entendu.texte} »`;
  } else if (entendu === null && e && e.entendu && e.entendu.texte) {
    source = `Transcription ambiguë (${e.entendu.raison}) : « ${e.entendu.texte} ». Saisissez le montant entendu.`;
  } else if (entendu === null) {
    source = "Pas de transcription exploitable : saisissez le montant entendu.";
  }
  $("ctrl-entendu").textContent = entendu != null && !isNaN(entendu) ? euros(entendu) : "—";
  $("ctrl-entendu-source").textContent = isNaN(entendu) ? "Montant saisi illisible (ex. 12,50)." : source;
  const t = e && e.ticket;
  $("ctrl-ticket").textContent = t ? euros(t.total) : "—";
  $("ctrl-ticket-num").textContent = t ? `Ticket n°${t.numero} (${t.lignes.length} ligne(s))` : (e ? "Aucun ticket pour cet appel." : "");
  const ul = $("ctrl-ecarts");
  ul.replaceChildren();
  const ko = (txt) => ul.append(el("li", { class: "ko" }, "✗ " + txt));
  const ok = (txt) => ul.append(el("li", { class: "ok" }, "✓ " + txt));
  if (attendu != null && t) {
    const d = t.total - attendu;
    d === 0 ? ok("Ticket = total attendu d'après Excel.") : ko(`Écart ticket − attendu : ${euros(d)}.`);
    const att = new Map(), tic = new Map();
    for (const l of verifResultat.lignes) att.set(cleLigne(l), { q: (att.get(cleLigne(l))?.q || 0) + l.quantite, d: l.designation });
    for (const l of t.lignes) tic.set(cleLigne(l), { q: (tic.get(cleLigne(l))?.q || 0) + l.quantite, d: l.designation });
    for (const [k, v] of att) {
      const w = tic.get(k);
      if (!w) ko(`Attendu mais absent du ticket : ${v.q} × ${v.d}.`);
      else if (w.q !== v.q) ko(`Quantité différente pour ${v.d} : attendu ${v.q}, ticket ${w.q}.`);
    }
    for (const [k, w] of tic) if (!att.has(k)) ko(`Sur le ticket mais pas attendu : ${w.q} × ${w.d} (article, variante ou option différente).`);
    if (![...att].some(([k, v]) => !tic.has(k) || tic.get(k).q !== v.q) && ![...tic.keys()].some((k) => !att.has(k))) ok("Mêmes articles, variantes, options et quantités.");
  }
  if (entendu != null && !isNaN(entendu) && t) {
    entendu === t.total ? ok("Montant entendu = ticket.") : ko(`Écart entendu − ticket : ${euros(entendu - t.total)}.`);
  }
  if (entendu != null && !isNaN(entendu) && attendu != null) {
    entendu === attendu ? ok("Montant entendu = attendu Excel.") : ko(`Écart entendu − attendu : ${euros(entendu - attendu)}.`);
  }
}

// ---------------------------------------------------------------- tickets
function lignesClient(t) {
  const out = [];
  if (t.nom) out.push(el("div", {}, "Au nom de ", el("b", {}, t.nom)));
  const livraison = t.mode === "livraison";
  if (livraison || t.heure_prevue) out.push(el("div", {}, el("span", { class: "badge" + (livraison ? " livraison" : "") }, livraison ? "Livraison" : "À emporter"),
    t.heure_prevue ? ` ${livraison ? "vers" : "pour"} ${t.heure_prevue.replace(":", " h ")}` : ""));
  if (livraison && t.adresse) out.push(el("div", {}, t.adresse));
  return out;
}

async function chargerTickets() {
  const r = await api("/api/tickets");
  const div = $("tickets");
  const nb = $("nb-tickets");
  nb.hidden = !(r.tickets && r.tickets.length);
  nb.textContent = r.tickets ? r.tickets.length : "";
  if (!r.tickets || !r.tickets.length) { div.textContent = "Aucun ticket aujourd'hui."; return; }
  div.replaceChildren(...r.tickets.slice(0, 24).map((t) => el("div", { class: "ticket" },
    el("strong", {}, `n°${t.numero} — ${euros(t.total)}`),
    el("div", { class: "meta" }, `${t.cree_le.slice(11, 16)} — ${t.canal === "telephone" ? "téléphone" + (t.client ? " " + t.client : "") : "test micro"} — ${t.statut}`),
    ...(t.nom || t.mode === "livraison" || t.heure_prevue ? [el("div", { class: "client" }, ...lignesClient(t))] : []),
    el("div", { class: "lignes" }, ...t.lignes.map((l) => el("div", {}, `${l.quantite} × ${l.designation}`))))));
}

// ---------------------------------------------------------------- tableau de bord
let bordJours = 1;
const fmtDuree = (s) => s == null ? "—" : s < 60 ? `${Math.round(s)} s` : `${Math.floor(s / 60)} min ${String(Math.round(s % 60)).padStart(2, "0")}`;
const fmtUsd = (v, n = 2) => v == null ? "—" : `${v.toFixed(n).replace(".", ",")} $`;

function tuile(titre, valeur, sous) {
  return el("div", { class: "tuile" }, el("h3", {}, titre), el("div", { class: "valeur" }, valeur), el("div", { class: "sous" }, sous || "\u00a0"));
}

function barres(div, items, texte, vide) {
  if (!items.length) { div.replaceChildren(el("p", { class: "vide" }, vide)); return; }
  const max = Math.max(...items.map((x) => x.valeur), 1);
  div.replaceChildren(...items.map((x) => el("div", { class: "barre-ligne", title: x.titre || "" },
    el("span", {}, x.libelle),
    el("div", { class: "piste" }, el("div", { class: "rempli", style: `width:${(100 * x.valeur / max).toFixed(1)}%` })),
    el("span", { class: "chiffre" }, texte(x)))));
}

async function chargerBord() {
  const st = await api("/api/statistiques?jours=" + bordJours);
  if (st.ok === false) return;
  const taux = st.taux_commande == null ? "—" : Math.round(st.taux_commande * 100) + " %";
  $("bord-kpis").replaceChildren(
    tuile("Appels", st.appels, `${st.canaux.telephone} au téléphone, ${st.canaux.navigateur} en test micro` + (st.en_cours ? ` — ${st.en_cours} en cours` : "")),
    tuile("Commandes", st.commandes, `${taux} des appels terminés` + (st.modes.livraison ? ` — ${st.modes.livraison} en livraison` : "")),
    tuile("Chiffre d'affaires", euros(st.chiffre_affaires), st.panier_moyen != null ? `panier moyen ${euros(st.panier_moyen)}` : "aucune commande"),
    tuile("Coût IA", fmtUsd(st.cout_total_usd), st.cout_par_commande_usd != null ? `${fmtUsd(st.cout_par_commande_usd, 3)} par commande` : `${fmtUsd(st.cout_par_appel_usd, 3)} par appel`),
    tuile("Durée moyenne", fmtDuree(st.duree_moyenne_s), st.duree_moyenne_commande_s != null ? `${fmtDuree(st.duree_moyenne_commande_s)} pour une commande` : ""),
    tuile("Temps de réponse", st.latence_mediane_ms != null ? `${(st.latence_mediane_ms / 1000).toFixed(1).replace(".", ",")} s` : "—", "médiane, fin de parole → réponse"),
  );
  // Appels par heure : plage des heures actives (au moins 11 h – 22 h).
  const actives = st.heures.filter((h) => h.appels).map((h) => h.heure);
  const de = Math.min(11, ...actives), a = Math.max(22, ...actives);
  const heures = st.heures.slice(de, a + 1);
  const max = Math.max(...heures.map((h) => h.appels), 1);
  $("bord-heures").replaceChildren(...heures.map((h) => {
    const col = el("div", { class: "col", title: `${h.heure} h : ${h.appels} appel${h.appels > 1 ? "s" : ""}, ${h.commandes} commande${h.commandes > 1 ? "s" : ""}` });
    if (h.appels) {
      const autres = h.appels - h.commandes;
      if (autres) col.append(el("div", { class: "seg autres", style: `height:${(100 * autres / max).toFixed(1)}%` }));
      if (h.commandes) col.append(el("div", { class: "seg commandes", style: `height:${(100 * h.commandes / max).toFixed(1)}%` }));
      col.append(el("span", { class: "nb", style: `bottom:calc(${(100 * h.appels / max).toFixed(1)}% + 4px)` }, h.appels));
    }
    return col;
  }));
  const axe = el("div", { class: "histo-axe" }, ...heures.map((h) => el("span", {}, h.heure % 2 === 0 ? `${h.heure}h` : "")));
  $("bord-heures").nextElementSibling?.classList.contains("histo-axe") ? $("bord-heures").nextElementSibling.replaceWith(axe) : $("bord-heures").after(axe);
  const termines = st.termines || 0;
  barres($("bord-etapes"), st.etapes.map((e) => ({ libelle: e.libelle, valeur: e.nombre })),
    (x) => `${x.valeur} (${Math.round(100 * x.valeur / Math.max(termines, 1))} %)`, "Aucun appel terminé sur la période.");
  barres($("bord-articles"), st.articles.map((x) => ({ libelle: x.nom, valeur: x.quantite, ventes: x.ventes })),
    (x) => `${x.valeur} — ${euros(x.ventes)}`, "Aucun article vendu sur la période.");
  const tb = $("bord-derniers").querySelector("tbody");
  tb.replaceChildren(...(st.derniers.length ? st.derniers.map((d) => el("tr", {},
    el("td", {}, (bordJours > 1 ? d.debut.slice(8, 10) + "/" + d.debut.slice(5, 7) + " " : "") + d.debut.slice(11, 16)),
    el("td", {}, d.canal === "telephone" ? "Téléphone" : "Test micro"),
    el("td", {}, fmtDuree(d.duree_s)),
    el("td", {}, d.etape_libelle),
    el("td", {}, d.ticket ? `n°${d.ticket} — ${euros(d.total)}` + (d.nom ? ` — ${d.nom}` : "") : "—"),
    el("td", {}, d.cout_usd != null ? d.cout_usd.toFixed(3).replace(".", ",") + " $" : "—"))) :
    [el("tr", {}, el("td", { colspan: "6", class: "vide" }, "Aucun appel sur la période."))]));
}

for (const b of document.querySelectorAll(".periode")) b.addEventListener("click", () => {
  bordJours = parseInt(b.dataset.jours, 10);
  for (const x of document.querySelectorAll(".periode")) x.classList.toggle("actif", x === b);
  chargerBord();
});
setInterval(() => { if (!$("onglet-bord").hidden) chargerBord(); }, 10000);

// ---------------------------------------------------------------- branchements
$("btn-micro").addEventListener("click", demarrer);
$("voix").addEventListener("change", () => localStorage.setItem("symps-voix", $("voix").value));
$("btn-reessayer").addEventListener("click", () => { effacerErreur(); demarrer(); });
$("btn-raccrocher").addEventListener("click", () => raccrocher(false));
$("v-article").addEventListener("change", majChampsVerif);
$("saisie-entendu").addEventListener("input", majControle);
$("v-ajouter").addEventListener("click", () => {
  const a = carteArticles.find((x) => x.id === $("v-article").value);
  if (!a) return;
  const opts = [...$("v-options").querySelectorAll("input:checked")].map((i) => i.value);
  const q = Math.max(1, Math.min(20, parseInt($("v-qte").value || "1", 10)));
  verifLignes.push({ article_id: a.id, quantite: q, variante: $("v-variante").value || a.variantes[0].id, options: opts,
    choix: a.choix.length ? $("v-choix").value : undefined });
  recalculerVerif();
});
$("v-vider").addEventListener("click", () => { verifLignes = []; recalculerVerif(); });
$("btn-diag").addEventListener("click", async () => {
  $("diag").textContent = "Vérification…";
  const r = await api("/api/diagnostic");
  $("diag").textContent = r.ok ? "OK : " + Object.entries(r.modeles).map(([m, s]) => `${m} ${s}`).join(", ")
    : `Problème : ${r.erreur} — ${r.action || ""}`;
});
$("btn-recharger").addEventListener("click", async () => {
  const r = await api("/api/carte/recharger", { method: "POST" });
  $("diag").textContent = r.erreur ? "Erreur carte : " + r.erreur : `Carte rechargée : ${r.fichier} — ${r.nb_articles} articles.`;
  await chargerEtat(); await chargerCarte(); recalculerVerif();
});
window.addEventListener("beforeunload", () => { if (appelId && pc) navigator.sendBeacon && fetch("/api/appels/" + appelId + "/raccrocher", { method: "POST", keepalive: true }); });

for (const b of document.querySelectorAll(".onglet")) b.addEventListener("click", () => ouvrirOnglet(b.dataset.onglet));
if (["#carte", "#tickets", "#bord"].includes(location.hash)) ouvrirOnglet(location.hash.slice(1));
requestAnimationFrame(dessinerOnde);
chargerEtat(); chargerCarte(); chargerTickets();
setInterval(chargerTickets, 5000);
setInterval(chargerEtat, 15000);

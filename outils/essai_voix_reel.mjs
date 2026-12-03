// Essai voix RÉEL de bout en bout (sans micro physique) :
// Chromium remplace le micro par un flux WebAudio et y joue des phrases enregistrées (.wav),
// le son part en WebRTC vers OpenAI Realtime via serveur.py, exactement comme un vrai micro.
// Usage : node outils/essai_voix_reel.mjs outils/phrases commande   (serveur.py doit tourner)
// Les phrases de outils/phrases sont des voix de synthèse (OpenAI TTS), pas des enregistrements réels.
// Scénarios : commande | abandon | hors_sujet
import { createRequire } from "module";
import fs from "fs";
import path from "path";
const require = createRequire(import.meta.url);
let pw;
try { pw = require("playwright"); } catch { pw = require(process.env.PLAYWRIGHT_PATH || "/opt/node-tools/node_modules/playwright"); }

const [dossier = "outils/phrases", scenario = "commande"] = process.argv.slice(2);
const URL = process.env.URL_POC || "http://localhost:8080/";
const log = (...a) => console.log(new Date().toISOString().slice(11, 19), ...a);

const browser = await pw.chromium.launch({ args: ["--autoplay-policy=no-user-gesture-required", "--use-fake-ui-for-media-stream"] });
const page = await browser.newPage();
await page.route("**/__audio/*", (route) => {
  const f = path.join(dossier, path.basename(new URL(route.request().url()).pathname));
  route.fulfill({ status: 200, contentType: "audio/wav", body: fs.readFileSync(f) });
});
await page.addInitScript(() => {
  const ctx = new AudioContext({ sampleRate: 48000 });
  const dest = ctx.createMediaStreamDestination();
  window.__jouer = async (nom) => {
    await ctx.resume();
    const buf = await (await fetch("/__audio/" + nom)).arrayBuffer();
    const audio = await ctx.decodeAudioData(buf);
    const src = ctx.createBufferSource(); src.buffer = audio; src.connect(dest); src.start();
    return new Promise((r) => (src.onended = () => r(audio.duration)));
  };
  navigator.mediaDevices.getUserMedia = async () => dest.stream;
});
page.on("console", (m) => { if (m.type() === "error") log("console:", m.text()); });
await page.goto(URL);
await page.waitForTimeout(800);
await page.click("#btn-micro");

const etat = () => page.evaluate(async () => {
  if (!window.appelId && typeof appelId === "undefined") return null;
  const id = typeof appelId !== "undefined" ? appelId : null;
  if (!id) return null;
  return (await fetch("/api/appels/" + id)).json();
});
async function attendre(pred, max = 45000, quoi = "") {
  const t0 = Date.now();
  while (Date.now() - t0 < max) {
    const e = await etat();
    if (e && pred(e)) return e;
    if (e && e.statut === "erreur") throw new Error("Erreur appel : " + JSON.stringify(e.erreur_connexion));
    await page.waitForTimeout(250);
  }
  const e = await etat();
  throw new Error("Délai dépassé : " + quoi + " — statut " + (e && e.statut) + " erreurs " + JSON.stringify(e && e.erreurs) +
    " UI: " + (await page.textContent("#statut-texte")) + " / " + (await page.textContent("#erreur-titre")));
}
// attendre que l'assistante ait fini de parler et que l'écoute soit stable
async function silence(max = 45000, quoi = "fin de réponse") {
  let stable = 0;
  return attendre((e) => {
    const repos = e.statut === "ecoute";
    stable = repos ? stable + 1 : 0;
    return stable >= 8; // ~2 s
  }, max, quoi);
}
async function dire(nom) { log("CLIENT >", nom); const d = await page.evaluate((n) => window.__jouer(n), nom + ".wav"); log("  (", d.toFixed(1), "s )"); }
const resume = (e) => e.panier.lignes.map((l) => `${l.quantite}×${l.designation}`).join(", ") + ` = ${e.panier.total_texte}`;

let e;
try {
  e = await attendre((x) => x.journal.some((j) => j.role === "assistante"), 30000, "salutation");
  e = await silence(30000, "fin salutation");
  log("ASSISTANTE >", e.journal.filter((j) => j.role === "assistante").map((j) => j.texte).join(" | "));
  if (scenario === "commande") {
    // Le client répond à ce que l'assistante attend, jusqu'à la phrase de fin.
    const derniere = (x) => (x.journal.filter((j) => j.role === "assistante").pop() || {}).texte || "";
    const repondre = async (x) => {
      const t = derniere(x).toLowerCase();
      if (/coca|fanta|sprite/.test(t)) return dire("coca");
      if (/avec ceci \?/.test(t) && !/boisson|dessert|frite/.test(t)) return dire("cest_tout");
      return dire("non_merci");
    };
    await dire("p1");
    e = await silence(60000, "réponse tour 1");
    log("PANIER après tour 1 :", resume(e));
    let coupe = false;
    for (let i = 0; i < 6 && !e.ticket; i++) {
      await repondre(e);
      // couper la phrase de fin une fois, pour vérifier qu'aucun ticket ne part
      if (!coupe) {
        try {
          e = await attendre((x) => x.recap && x.statut === "assistante_parle", 15000, "phrase de fin");
          log("PHRASE DE FIN :", e.recap.texte);
          await page.waitForTimeout(1500);
          await dire("p2");
          coupe = true;
          e = await silence(60000, "après correction");
          log("PANIER après correction :", resume(e), "| ticket :", !!e.ticket);
          continue;
        } catch { /* pas encore la fin : nouvelle question */ }
      }
      e = await silence(45000, "réponse");
    }
    e = await attendre((x) => x.ticket, 40000, "ticket");
    e = await silence(40000, "au revoir");
  } else if (scenario === "abandon") {
    await dire("p1");
    e = await silence(60000, "réponse tour 1");
    log("PANIER :", resume(e));
    await page.click("#btn-raccrocher");
    await page.waitForTimeout(2500);
    e = await etat();
  } else if (scenario === "hors_sujet") {
    for (const n of ["thon", "sandwich", "remise", "sushi", "allergie"]) {
      await dire(n);
      e = await silence(60000, "réponse " + n);
      log("  PANIER :", resume(e));
    }
    await page.click("#btn-raccrocher");
    await page.waitForTimeout(2500);
    e = await etat();
  }
} catch (err) {
  log("ÉCHEC :", err.message);
  e = await etat();
} finally {
  if (e) {
    log("---- JOURNAL ----");
    for (const j of e.journal) log(`${j.role.padEnd(10)} ${j.interrompue ? "[interrompue] " : ""}${j.texte}`);
    log("---- RÉSULTAT ----");
    log("état:", e.etat, "| statut:", e.statut, "| panier:", resume(e));
    log("ticket:", e.ticket ? `n°${e.ticket.numero} ${e.ticket.lignes.map((l) => l.quantite + "×" + l.designation).join(", ")} = ${e.ticket.total} cts` : "aucun");
    log("entendu:", JSON.stringify(e.entendu));
    log("latences ms:", JSON.stringify(e.latences_ms), "| coût $:", e.cout_usd, "| erreurs:", JSON.stringify(e.erreurs));
  }
  const ui = await page.textContent("#statut-texte");
  log("UI statut:", ui, "| bouton micro actif:", !(await page.isDisabled("#btn-micro")));
  if (scenario === "commande") {
    await page.screenshot({ path: path.join(dossier, "capture_" + scenario + ".png"), fullPage: true });
  }
  await page.evaluate(() => typeof raccrocher === "function" && pc && raccrocher(false)).catch(() => {});
  await browser.close();
}

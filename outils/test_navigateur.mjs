// Test navigateur automatisé (Playwright + Chromium) de la page locale.
// Il utilise la vraie page, le vrai serveur.py et le vrai classeur, mais un faux OpenAI
// (outils/faux_openai.py --scenario demo) et un RTCPeerConnection simulé : il vérifie
// l'interface (boutons, états, erreurs, panier, contrôle des totaux, cuisine, absence de clé),
// PAS la voix.  Usage : node outils/test_navigateur.mjs   (lance lui-même les serveurs)
import { createRequire } from "module";
import { spawn } from "child_process";
import fs from "fs";
import os from "os";
import path from "path";
import { fileURLToPath } from "url";
const require = createRequire(import.meta.url);
let pw;
try { pw = require("playwright"); } catch { pw = require(process.env.PLAYWRIGHT_PATH || "/opt/node-tools/node_modules/playwright"); }

const RACINE = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const PORT = 8091, PORT_FAUX = 9901;
const CLE = "sk-test-faux-0000000000000000";
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "symps-nav-"));
const sortie = process.env.CAPTURES || tmp;
const py = process.platform === "win32" ? "python" : "python3";
let echecs = 0;
const ok = (cond, msg) => { console.log((cond ? "  ✓ " : "  ✗ ") + msg); if (!cond) echecs++; };

const env = { ...process.env, OPENAI_API_KEY: CLE, OPENAI_BASE_URL: `http://127.0.0.1:${PORT_FAUX}`, PORT: String(PORT),
  BASE_SQLITE: path.join(tmp, "nav.db"), NO_PROXY: "127.0.0.1,localhost", no_proxy: "127.0.0.1,localhost" };
delete env.OPENAI_WEBHOOK_SECRET;
const faux = spawn(py, [path.join(RACINE, "outils", "faux_openai.py"), "--port", String(PORT_FAUX), "--scenario", "demo"], { env, stdio: "ignore" });
const serveur = spawn(py, [path.join(RACINE, "serveur.py")], { env, cwd: RACINE, stdio: ["ignore", "pipe", "pipe"] });
let journalServeur = "";
serveur.stdout.on("data", (d) => (journalServeur += d));
serveur.stderr.on("data", (d) => (journalServeur += d));

async function pret(url) {
  for (let i = 0; i < 60; i++) { try { const r = await fetch(url); if (r.ok) return; } catch { } await new Promise((r) => setTimeout(r, 200)); }
  throw new Error("serveur non démarré : " + journalServeur);
}

const FAUX_RTC = () => {
  class FauxCanal extends EventTarget {
    constructor() { super(); this.readyState = "connecting"; this.envoyes = []; window.__canal = this; }
    send(m) { this.envoyes.push(JSON.parse(m)); }
    close() { this.readyState = "closed"; }
  }
  class FauxPC extends EventTarget {
    constructor() { super(); this.connectionState = "new"; window.__pc = this; }
    addTrack(t) { this.piste = t; }
    createDataChannel() { this.canal = new FauxCanal(); return this.canal; }
    async createOffer() { return { type: "offer", sdp: "v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\ns=-\r\nt=0 0\r\n" }; }
    async setLocalDescription() { }
    async setRemoteDescription(d) {
      this.reponse = d.sdp; this.connectionState = "connected";
      setTimeout(() => { this.canal.readyState = "open"; this.canal.dispatchEvent(new Event("open")); }, 50);
    }
    close() { this.connectionState = "closed"; window.__pcFerme = true; }
  }
  window.RTCPeerConnection = FauxPC;
};

try {
  await pret(`http://127.0.0.1:${PORT_FAUX}/v1/models/gpt-transcribe`).catch(() => {});
  await pret(`http://localhost:${PORT}/api/etat`);
  const browser = await pw.chromium.launch({ args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"] });
  const ctx = await browser.newContext({ viewport: { width: 1200, height: 1000 } });
  const page = await ctx.newPage();
  const reponses = [];
  page.on("response", async (r) => { try { reponses.push(await r.text()); } catch { } });
  await page.addInitScript(FAUX_RTC);

  console.log("1. Page d'accueil et carte active");
  await page.goto(`http://localhost:${PORT}/`);
  await page.waitForFunction(() => document.getElementById("carte-bandeau").textContent.includes("articles"));
  const bandeau = await page.textContent("#carte-bandeau");
  ok(bandeau.includes("Menu_Chez_Toto.xlsx") && bandeau.includes("39 articles importés"), "bandeau : " + bandeau);
  for (const t of ["Tester au micro", "Raccrocher", "Voir les tickets"]) ok(await page.isVisible(`text=${t}`), `bouton « ${t} » visible`);
  ok(await page.isDisabled("#btn-raccrocher"), "« Raccrocher » inactif avant l'appel");

  console.log("2. Vérifier une commande (privé, onglet Carte)");
  await page.click("[data-onglet=carte]");
  ok(await page.isVisible("#carte-liste .rubrique"), "onglet Carte : " + (await page.$$eval("#carte-liste .rubrique", (r) => r.length)) + " rubriques affichées");
  await page.click("#verif summary");
  await page.selectOption("#v-article", "POC-013");
  await page.click("#v-ajouter");
  await page.selectOption("#v-article", "POC-053");
  await page.fill("#v-qte", "2");
  await page.click("#v-ajouter");
  await page.waitForFunction(() => document.getElementById("v-total").textContent === "9,00 €");
  ok(true, "total attendu Excel 9,00 € avec cellules " + (await page.textContent("#v-table tbody")).match(/Menu POC![A-Z]+\d+/g).join(", "));
  ok((await page.textContent("#panier-total")) === "0,00 €", "le panier vocal reste vide");
  await page.screenshot({ path: path.join(sortie, "onglet_carte.png"), fullPage: true });
  await page.click("[data-onglet=appels]");

  console.log("3. Appel (faux OpenAI, conversation scriptée)");
  await page.selectOption("#voix", "coral");
  await page.click("#btn-micro");
  await page.waitForFunction(() => !document.getElementById("btn-raccrocher").disabled);
  ok(await page.isDisabled("#voix"), "choix de la voix verrouillé pendant l'appel");
  ok(journalServeur.includes("voix coral"), "voix choisie transmise au serveur (coral)");
  const sdpEnvoye = await page.evaluate(() => window.__pc.reponse);
  ok(sdpEnvoye.startsWith("v=0"), "réponse SDP reçue du serveur Python");
  await page.waitForFunction(() => document.getElementById("ctrl-ticket").textContent === "9,00 €", null, { timeout: 15000 });
  ok(true, "ticket cuisine 9,00 € affiché");
  ok((await page.textContent("#panier-total")) === "9,00 €", "panier serveur 9,00 €");
  await page.waitForFunction(() => document.getElementById("ctrl-entendu").textContent === "9,00 €", null, { timeout: 8000 });
  ok(true, "montant entendu 9,00 € (" + (await page.textContent("#ctrl-entendu-source")).slice(0, 70) + "…)");
  const ecarts = await page.textContent("#ctrl-ecarts");
  ok(ecarts.includes("Ticket = total attendu") && ecarts.includes("Mêmes articles") && !ecarts.includes("✗"), "aucun écart : " + ecarts.replace(/\s+/g, " "));
  const envoyes = await page.evaluate(() => window.__canal.envoyes.map((e) => e.type));
  ok(JSON.stringify(envoyes) === '["response.create"]', "le navigateur n'envoie que la demande de salutation : " + JSON.stringify(envoyes));
  const sal = await page.evaluate(() => window.__canal.envoyes[0].response.instructions);
  ok(sal.includes("Bonjour, ici l'assistante IA de Chez Toto"), "consigne de salutation envoyée une seule fois");
  await page.fill("#saisie-entendu", "9,50");
  ok((await page.textContent("#ctrl-ecarts")).includes("Écart entendu − ticket : 0,50 €"), "écart signalé si on saisit 9,50 €");
  await page.fill("#saisie-entendu", "");
  await page.screenshot({ path: path.join(sortie, "page_test.png"), fullPage: true });

  console.log("4. Raccrocher");
  await page.click("#btn-raccrocher");
  await page.waitForFunction(() => window.__pcFerme === true);
  ok(await page.evaluate(() => window.__pc && window.__pcFerme), "connexion WebRTC fermée");
  ok(await page.evaluate(() => !window.__pc.piste || window.__pc.piste.readyState === "ended"), "piste micro arrêtée");
  await page.waitForFunction(() => document.getElementById("statut-texte").textContent.startsWith("Appel terminé"), null, { timeout: 5000 }).catch(() => {});
  ok((await page.textContent("#statut-texte")).includes("ticket n°1"), "statut : " + (await page.textContent("#statut-texte")));
  ok((await page.textContent("#ticket-etat")).includes("Envoyé en cuisine — n°1"), "ticket : " + (await page.textContent("#ticket-etat")));
  ok(/^\d\d:\d\d$/.test(await page.textContent("#chrono")), "chrono : " + (await page.textContent("#chrono")));
  const client = await page.textContent("#ticket-client");
  ok(client.includes("Au nom de Dupont") && /pour \d\d h \d\d/.test(client), "nom et heure de retrait sur le ticket : " + client);
  await page.click("[data-onglet=tickets]");
  await page.waitForSelector("#tickets .ticket");
  ok((await page.textContent("#tickets .ticket")).includes("9,00 €"), "onglet Tickets : ticket n°1 affiché");
  ok((await page.textContent("#tickets .ticket")).includes("Dupont"), "onglet Tickets : nom du client");
  await page.screenshot({ path: path.join(sortie, "onglet_tickets.png"), fullPage: true });
  await page.click("[data-onglet=bord]");
  await page.waitForFunction(() => document.querySelectorAll("#bord-kpis .tuile").length === 6);
  const kpis = await page.textContent("#bord-kpis");
  ok(kpis.includes("Commandes1") && kpis.includes("9,00 €"), "tableau de bord : " + kpis.replace(/\s+/g, " ").slice(0, 160));
  ok((await page.textContent("#bord-articles")).includes("Cheese Burger"), "tableau de bord : articles vendus");
  ok((await page.textContent("#bord-derniers")).includes("n°1"), "tableau de bord : derniers appels");
  await page.screenshot({ path: path.join(sortie, "tableau_de_bord.png"), fullPage: true });
  await page.click("[data-onglet=appels]");
  ok(!(await page.isDisabled("#btn-micro")), "« Tester au micro » réactivé");

  console.log("5. Vue cuisine (deuxième onglet, actualisation automatique)");
  const cuisine = await ctx.newPage();
  await cuisine.goto(`http://localhost:${PORT}/cuisine`);
  await cuisine.waitForSelector(".tk");
  const tk = await cuisine.textContent(".tk");
  ok(tk.includes("Au nom de Dupont") && tk.includes("n° 1") && tk.includes("Cheese Burger") && tk.includes("2 × Canettes") && tk.includes("9,00 €"), "ticket : " + tk.replace(/\s+/g, " "));
  await cuisine.click(".tk button:has-text('Prêt')");
  await cuisine.waitForSelector(".tk.pret");
  ok(true, "ticket passé à « prêt »");
  await cuisine.screenshot({ path: path.join(sortie, "cuisine.png") });

  console.log("6. Micro refusé");
  const p2 = await ctx.newPage();
  await p2.addInitScript(() => { navigator.mediaDevices.getUserMedia = async () => { throw new DOMException("refus", "NotAllowedError"); }; });
  await p2.goto(`http://localhost:${PORT}/`);
  await p2.click("#btn-micro");
  await p2.waitForSelector("#erreur:not([hidden])");
  ok((await p2.textContent("#erreur")).includes("Micro refusé") && (await p2.textContent("#erreur")).includes("autorisez le micro"), "message + action de récupération");

  console.log("7. Aucune clé côté navigateur");
  const tout = reponses.join("\n") + (await page.content()) + (await cuisine.content());
  ok(!tout.includes(CLE) && !/sk-[A-Za-z0-9]{6,}/.test(tout), "aucune clé dans les pages ni dans les réponses de l'API locale");
  ok(!journalServeur.includes(CLE), "aucune clé dans le journal du serveur");

  await browser.close();
} catch (e) {
  console.error("ERREUR :", e.message);
  echecs++;
} finally {
  serveur.kill(); faux.kill();
  console.log(echecs ? `\n${echecs} échec(s).` : `\nTest navigateur OK. Captures : ${sortie}`);
  process.exit(echecs ? 1 : 0);
}

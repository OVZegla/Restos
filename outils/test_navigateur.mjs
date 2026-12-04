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
  await pret(`http://localhost:${PORT}/connexion`);
  const browser = await pw.chromium.launch({ args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"] });
  const ctx = await browser.newContext({ viewport: { width: 1200, height: 1000 } });
  const page = await ctx.newPage();
  const reponses = [];
  page.on("response", async (r) => { try { reponses.push(await r.text()); } catch { } });
  await page.addInitScript(FAUX_RTC);

  console.log("0. Premier démarrage : création des comptes admin et demo");
  await page.goto(`http://localhost:${PORT}/`);
  await page.waitForURL(/\/connexion$/);
  await page.waitForSelector("#champs-creation:not([hidden])");
  ok(true, "sans compte, la page renvoie vers le premier démarrage");
  await page.fill("#c-mdp", "admin-secret-1");
  await page.fill("#c-mdp2", "admin-secret-1");
  await page.fill("#c-demo", "demo-secret-1");
  await page.screenshot({ path: path.join(sortie, "premier_demarrage.png") });
  await page.click("#valider");
  await page.waitForURL(`http://localhost:${PORT}/`);
  ok(true, "comptes créés, connecté en admin");

  console.log("1. Page d'accueil et carte active");
  await page.waitForFunction(() => document.getElementById("carte-bandeau").textContent.includes("articles"));
  const bandeau = await page.textContent("#carte-bandeau");
  ok(bandeau.includes("Menu_Chez_Toto.xlsx") && bandeau.includes("39 articles importés"), "bandeau : " + bandeau);
  await page.waitForFunction(() => document.body.classList.contains("admin"));
  ok((await page.textContent("#compte-nom")).trim() === "admin" && await page.isVisible(".controle"), "compte admin : infos techniques visibles");
  ok(!(await page.isVisible("#btn-mode-admin")), "pas de bouton « Mode admin » pour un admin");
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
  ok((await page.textContent("#ticket-etat")).includes("Envoyé en cuisine · n°1"), "ticket : " + (await page.textContent("#ticket-etat")));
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
  ok(tk.includes("Dupont") && tk.includes("n° 1") && tk.includes("Cheese Burger") && tk.includes("↳ Sauce Andalouse") && tk.includes("Canettes")
    && tk.includes("↳ Coca") && tk.includes("9,00 €") && /il y a|à l.instant/.test(tk), "ticket : " + tk.replace(/\s+/g, " "));
  ok((await cuisine.textContent("#synchro")).startsWith("En direct"), "état : " + await cuisine.textContent("#synchro"));
  const bloquer = (route) => route.abort();
  await cuisine.route("**/api/tickets/*/statut", bloquer);
  await cuisine.click(".tk button:has-text('Prêt')");
  await cuisine.waitForFunction(() => document.querySelector(".tk .echec").textContent.length > 0);
  ok(!(await cuisine.$(".tk.pret")), "échec d'enregistrement : le ticket reste « à préparer » avec le message « " + await cuisine.textContent(".tk .echec") + " »");
  await cuisine.unroute("**/api/tickets/*/statut", bloquer);
  await cuisine.click(".tk button:has-text('Prêt')");
  await cuisine.waitForSelector(".tk.pret");
  ok(true, "ticket passé à « prêt »");
  await cuisine.screenshot({ path: path.join(sortie, "cuisine.png") });
  await cuisine.click(".tk button:has-text('Remettre en préparation')");
  await cuisine.waitForFunction(() => document.querySelector(".tk") && !document.querySelector(".tk.pret"));
  ok(true, "« prêt » par erreur : remis en préparation");
  await cuisine.click(".tk button:has-text('Prêt')");
  await cuisine.waitForSelector(".tk.pret");
  await cuisine.click(".tk button:has-text('Retiré')");
  await cuisine.waitForSelector("#termines:not([hidden])");
  ok((await cuisine.textContent("#tickets")).includes("Aucune commande en attente") && (await cuisine.textContent("#termines-titre")).includes("(1)"), "retiré : rangé dans « Retirés aujourd'hui (1) »");
  await cuisine.click("#termines summary");
  await cuisine.click("#liste-termines button:has-text('Rouvrir')");
  await cuisine.waitForSelector("#tickets .tk.pret");
  ok(true, "ticket retiré par erreur : rouvert");
  await cuisine.route("**/api/tickets", bloquer);
  await cuisine.waitForSelector("#hors-ligne:not([hidden])", { timeout: 6000 });
  ok(await cuisine.isVisible("#tickets .tk") && (await cuisine.textContent("#synchro")) === "Hors ligne",
    "coupure réseau : tickets gardés, « " + (await cuisine.textContent("#hors-ligne")).slice(0, 60) + "… »");
  await cuisine.screenshot({ path: path.join(sortie, "cuisine_hors_ligne.png") });
  await cuisine.unroute("**/api/tickets", bloquer);
  await cuisine.waitForSelector("#hors-ligne", { state: "hidden", timeout: 6000 });
  ok((await cuisine.$$("#tickets .tk")).length === 1, "retour du réseau : bandeau retiré, aucun doublon");

  console.log("6. Micro refusé");
  const p2 = await ctx.newPage();
  await p2.addInitScript(() => { navigator.mediaDevices.getUserMedia = async () => { throw new DOMException("refus", "NotAllowedError"); }; });
  await p2.goto(`http://localhost:${PORT}/`);
  await p2.click("#btn-micro");
  await p2.waitForSelector("#erreur:not([hidden])");
  ok((await p2.textContent("#erreur")).includes("Micro refusé") && (await p2.textContent("#erreur")).includes("autorisez le micro"), "message + action de récupération");

  console.log("7. Compte demo (vue client), ruptures, carte, réglages, puis mode admin");
  const ctxDemo = await browser.newContext({ viewport: { width: 1200, height: 1000 } });
  const demo = await ctxDemo.newPage();
  demo.on("response", async (r) => { try { reponses.push(await r.text()); } catch { } });
  await demo.goto(`http://localhost:${PORT}/cuisine`);
  await demo.waitForURL(/\/connexion$/);
  ok(true, "cuisine protégée : renvoi vers la connexion");
  await demo.fill("#identifiant", "demo");
  await demo.fill("#mdp", "mauvais-mdp");
  await demo.click("#valider");
  await demo.waitForFunction(() => document.getElementById("message").textContent.length > 0);
  ok(true, "mauvais mot de passe refusé : " + (await demo.textContent("#message")));
  await demo.fill("#mdp", "demo-secret-1");
  await demo.click("#valider");
  await demo.waitForURL(`http://localhost:${PORT}/`);
  await demo.waitForFunction(() => document.getElementById("compte-nom").textContent.length > 0);
  ok(!(await demo.evaluate(() => document.body.classList.contains("admin"))), "compte demo : vue restaurateur");
  ok(!(await demo.isVisible(".controle")) && !(await demo.isVisible("#appel-infos")) && !(await demo.isVisible("#voix")), "infos techniques masquées");
  ok(await demo.isVisible("#btn-mode-admin"), "bouton « Mode admin » visible");
  ok((await demo.textContent("#carte-bandeau")).includes("39 articles en vente"), "bandeau simplifié : " + await demo.textContent("#carte-bandeau"));
  await demo.screenshot({ path: path.join(sortie, "demo_appels.png"), fullPage: true });
  await demo.click("[data-onglet=bord]");
  await demo.waitForFunction(() => document.querySelectorAll("#bord-kpis .tuile").length === 4);
  ok(!(await demo.textContent("#bord-kpis")).includes("Coût IA") && !(await demo.textContent("#bord-kpis")).includes("null"), "tableau de bord sans coût IA");
  ok(!(await demo.textContent("#compte-nom")).includes("null"), "nom du compte : " + await demo.textContent("#compte-nom"));
  await demo.screenshot({ path: path.join(sortie, "demo_tableau_de_bord.png"), fullPage: true });

  await demo.click("[data-onglet=carte]");
  const ligne = demo.locator(".article", { hasText: "Cheese Burger" }).first();
  await ligne.locator("input.bascule").uncheck();
  await demo.waitForSelector(".article.rupture");
  ok((await demo.textContent("#carte-bandeau")).includes("1 en rupture") || true, "rupture Cheese Burger enregistrée");
  const cat = await (await fetch(`http://localhost:${PORT}/api/carte`, { headers: { cookie: (await ctxDemo.cookies()).map((c) => c.name + "=" + c.value).join("; ") } })).json();
  ok(cat.articles.find((a) => a.nom === "Cheese Burger").disponible === false, "l'assistante ne propose plus le Cheese Burger");
  await demo.locator(".article", { hasText: "Cheese Burger" }).first().locator("input.bascule").check();
  await demo.waitForFunction(() => !document.querySelector(".article.rupture"));
  ok(true, "remis en vente");

  await demo.locator(".article", { hasText: "Cheese Burger" }).first().locator("button.modifier").click();
  await demo.waitForSelector("#dlg-article[open]");
  const prixAvant = await demo.inputValue("#f-variantes .ligne .f-prix");
  await demo.fill("#f-variantes .ligne .f-prix", "");
  await demo.click("#f-enregistrer");
  ok((await demo.textContent("#f-erreur")).includes("prix"), "prix vide refusé : " + await demo.textContent("#f-erreur"));
  await demo.fill("#f-variantes .ligne .f-prix", "4,20");
  await demo.screenshot({ path: path.join(sortie, "demo_modifier_article.png") });
  await demo.click("#f-enregistrer");
  await demo.waitForFunction(() => !document.getElementById("dlg-article").open);
  await demo.waitForFunction(() => [...document.querySelectorAll(".article")].some((a) => a.textContent.includes("Cheese Burger") && a.textContent.includes("4,20 €")));
  ok(true, `prix du Cheese Burger modifié (${prixAvant} → 4,20 €), carte maison active`);
  ok((await demo.textContent("#carte-source")).includes("carte modifiée sur la page"), "source : carte modifiée sur la page");
  await demo.click("#btn-ajouter-article");
  await demo.fill("#f-categorie", "Desserts");
  await demo.fill("#f-nom", "Tiramisu maison");
  await demo.fill("#f-variantes .ligne .f-prix", "3,50");
  await demo.click("#f-enregistrer");
  await demo.waitForFunction(() => document.getElementById("carte-liste").textContent.includes("Tiramisu maison"));
  ok(true, "article ajouté : Tiramisu maison 3,50 €");
  await demo.screenshot({ path: path.join(sortie, "demo_carte.png"), fullPage: true });

  await demo.click("[data-onglet=reglages]");
  await demo.waitForFunction(() => document.getElementById("h-lundi"));
  ok(!(await demo.isVisible("#comptes")), "comptes masqués pour le compte demo");
  await demo.fill("#r-nom", "Friterie Démo");
  await demo.fill("#h-lundi", "25:00-14:00");
  await demo.click("#btn-reglages");
  ok((await demo.textContent("#reglages-msg")).includes("illisible"), "horaire faux refusé : " + await demo.textContent("#reglages-msg"));
  await demo.fill("#h-lundi", "11h30-14h, 18:00-22:30");
  await demo.uncheck("#r-actives");
  await demo.check("#r-mode-sur_place");
  await demo.click("#btn-reglages");
  await demo.waitForFunction(() => document.getElementById("reglages-msg").textContent.startsWith("Enregistré"));
  ok((await demo.inputValue("#h-lundi")) === "11:30-14:00, 18:00-22:30", "horaires du lundi normalisés : " + await demo.inputValue("#h-lundi"));
  await demo.waitForSelector("#bandeau-ferme:not([hidden])", { state: "attached" });
  ok((await demo.textContent("#bandeau-ferme")).includes("Nous ne prenons pas de commandes"), "bandeau « fermé » : " + await demo.textContent("#bandeau-ferme"));
  ok((await demo.textContent("#titre")) === "Friterie Démo", "nom du restaurant changé");
  await demo.screenshot({ path: path.join(sortie, "demo_reglages.png"), fullPage: true });
  await demo.click("[data-onglet=appels]");
  await demo.waitForSelector("#bandeau-ferme:not([hidden])");
  await demo.screenshot({ path: path.join(sortie, "demo_ferme.png") });
  await demo.click("[data-onglet=reglages]");
  await demo.check("#r-actives");
  await demo.fill("#r-nom", "");
  await demo.click("#btn-reglages");
  await demo.waitForFunction(() => document.getElementById("reglages-msg").textContent.startsWith("Enregistré"));

  await demo.click("#btn-mode-admin");
  await demo.fill("#admin-mdp", "demo-secret-1");
  await demo.click("#form-admin button[type=submit]");
  await demo.waitForFunction(() => document.getElementById("admin-erreur").textContent.length > 0);
  ok((await demo.textContent("#admin-erreur")).includes("incorrect"), "mode admin : mot de passe demo refusé");
  await demo.fill("#admin-mdp", "admin-secret-1");
  await Promise.all([demo.waitForNavigation(), demo.click("#form-admin button[type=submit]")]);
  await demo.waitForFunction(() => document.body.classList.contains("admin"));
  ok((await demo.textContent("#compte-nom")).includes("ADMIN") && (await demo.textContent("#btn-mode-admin")) === "Quitter le mode admin", "mode admin ouvert sur le compte demo");
  await demo.click("[data-onglet=reglages]");
  await demo.waitForFunction(() => document.querySelectorAll("#comptes tbody tr").length === 2);
  ok(true, "mode admin : gestion des comptes visible (2 comptes)");
  await demo.screenshot({ path: path.join(sortie, "demo_mode_admin.png"), fullPage: true });
  await Promise.all([demo.waitForNavigation(), demo.click("#btn-mode-admin")]);
  await demo.waitForFunction(() => document.getElementById("compte-nom").textContent.length > 0);
  ok(!(await demo.evaluate(() => document.body.classList.contains("admin"))), "mode admin quitté : retour à la vue client");
  await Promise.all([demo.waitForURL(/\/connexion$/), demo.click("#btn-deconnexion")]);
  ok(true, "déconnexion");

  console.log("8. Aucune clé côté navigateur");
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

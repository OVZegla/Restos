# Assistant vocal restaurant — POC Symp's

Prise de commande sur place, à emporter ou en livraison, au micro (navigateur) ou au téléphone
(Twilio → OpenAI SIP), avec panier, prix et ticket cuisine décidés **par le serveur Python** à partir
de la carte du restaurant (classeur Excel ou carte modifiée sur la page).

---

## 1. Démarrage : l'Excel, la clé OpenAI, le micro

### 1.1 Où déposer l'Excel

Déposez le classeur `.xlsx` **dans le même dossier que `serveur.py`**, sous son nom actuel
(ici `Menu_Chez_Toto.xlsx`, déjà présent).

* Un seul `.xlsx` dans le dossier : il est pris automatiquement.
* Plusieurs `.xlsx` : la page affiche une erreur rouge. Désignez celui du menu dans `.env`,
  par exemple `MENU_XLSX=Menu_Chez_Toto.xlsx`.
* Les fichiers temporaires d'Excel (`~$…xlsx`) sont ignorés. Le classeur peut rester ouvert
  dans Excel : il est lu en lecture seule et n'est jamais modifié.
* Aucun `.xlsx` : la démo tourne sur la carte d'essai `menu.json`, avec un bandeau jaune
  **« Carte fictive »**.

### 1.2 Reconnaître la carte active

En haut de la page `http://localhost:8080` :

| Bandeau | Signification |
|---|---|
| 🟩 `Carte active : Menu_Chez_Toto.xlsx — feuille « Menu POC » — 39 articles importés, 31 à vérifier — modifié le …` | La démo utilise uniquement les lignes validées de ce classeur. |
| 🟨 `Carte fictive — Friterie de la Place …` | Aucun classeur trouvé : jeu d'essai. |
| 🟥 `Carte indisponible : …` | Erreur de lecture (le message dit laquelle) : le test au micro est bloqué. |

Le même résumé s'affiche dans la fenêtre de commande au démarrage. Le détail ligne par ligne
(avec les cellules) s'obtient avec `python menu.py`.

**Après un changement de prix** : enregistrez l'Excel, puis cliquez sur **« Recharger la carte »**,
ou lancez `python menu.py` pour voir le nouveau rapport. Le serveur recharge aussi de lui-même
au prochain appel. Un appel en cours garde les prix du début d'appel.

### 1.3 Le plus simple : double-cliquer

1. Récupérez le dossier : sur GitHub, choisissez la branche `claude/symps-vocal-restaurant-poc-4grand`,
   puis « Code → Download ZIP », et dézippez-le (ou `git clone`, voir plus bas).
2. **Windows** : double-cliquez **`Lancer.bat`**. **macOS** : clic droit sur **`lancer.command`** →
   « Ouvrir » (la première fois, macOS demande confirmation pour un script téléchargé).
3. Le premier lancement prépare tout seul l'environnement Python et installe les dépendances
   (environ une minute), puis crée `.env` et l'ouvre dans le Bloc-notes (ou TextEdit) :
   collez la clé après `OPENAI_API_KEY=`, enregistrez et fermez.
4. Le serveur démarre et la page http://localhost:8080 s'ouvre dans le navigateur.
   Laissez la fenêtre noire ouverte pendant les essais ; fermez-la pour tout arrêter.

Les lancements suivants démarrent directement. Il faut seulement que Python 3.11 ou plus récent
soit installé (le script ouvre la page de téléchargement s'il ne le trouve pas). Si Windows affiche
« Windows a protégé votre ordinateur », cliquez sur « Informations complémentaires » puis
« Exécuter quand même ». Les scripts n'affichent jamais la clé.

### 1.3 bis Installation à la main

Il faut Python 3.11 ou plus récent :
* Windows : python.org, en cochant « Add python.exe to PATH », ou `winget install Python.Python.3.12` ;
* macOS : python.org ou `brew install python@3.12`.

**Windows (PowerShell ou Invite de commandes)**

```bat
git clone -b claude/symps-vocal-restaurant-poc-4grand https://github.com/OVZegla/Restos.git
cd Restos
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy config.exemple .env
notepad .env
.venv\Scripts\python serveur.py
```

**macOS (Terminal)**

```bash
git clone -b claude/symps-vocal-restaurant-poc-4grand https://github.com/OVZegla/Restos.git
cd Restos
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp config.exemple .env
open -e .env
.venv/bin/python serveur.py
```

Sans Git : sur GitHub, choisissez la branche puis « Code → Download ZIP », dézippez et
ouvrez un terminal dans le dossier.

### 1.4 La seule variable à remplir

Dans `.env` (exclu de Git, jamais affiché ni journalisé) :

```
OPENAI_API_KEY=sk-...votre clé...
```

C'est tout pour le test au micro. Le téléphone (section 6) est facultatif. Sur Windows, si
le Bloc-notes propose d'enregistrer sous `.env.txt`, choisissez « Type : Tous les fichiers ».

### 1.5 Lancer le test au micro

1. Double-cliquez `Lancer.bat` / `lancer.command`, ou lancez `python serveur.py` (ou `.venv\Scripts\python serveur.py`). Laissez la fenêtre ouverte.
2. Ouvrez **http://localhost:8080** dans Chrome, Edge ou Firefox (`localhost`, pas une adresse IP).
   Au premier lancement, la page crée les comptes (voir 1.6), puis demande de se connecter.
3. Facultatif : cliquez sur « Vérifier la clé et les modèles (gratuit) ». La réponse attendue est
   `gpt-realtime-2.1-mini accessible, gpt-transcribe accessible`.
4. Cliquez sur **🎙️ Tester au micro** et autorisez le micro. Un casque évite l'écho.
5. L'assistante répond : « Bonjour, ici l'assistante IA de Chez Toto. Qu'est-ce que je vous prépare ? »
6. Commandez librement. **⏹ Raccrocher** coupe le micro et la session OpenAI. **🧾 Voir les tickets**
   ouvre la vue cuisine dans un autre onglet ; elle s'actualise seule.

Le bandeau d'état indique en permanence : *Le micro écoute*, *Vous parlez*,
*L'assistante parle (vous pouvez l'interrompre)*, *Connexion…* ou *Erreur*, avec une action
de récupération (micro refusé, clé invalide, quota épuisé, modèle inaccessible, connexion perdue).

### 1.6 Comptes, compte démo et mode admin

Tout est derrière une connexion (identifiant et mot de passe, 8 caractères minimum). Au **premier
lancement**, la page propose de créer :

| Compte | Rôle | Ce qu'il voit |
|---|---|---|
| `admin` (modifiable) | Admin | tout : coûts IA, vérification Excel, diagnostic, voix, gestion des comptes |
| `demo` (facultatif) | Restaurateur | la vue du client : appels, carte, ruptures, tickets, tableau de bord sans coûts, réglages |

**Mode admin depuis le compte démo** : connecté en `demo`, cliquez sur « Mode admin » (en haut à
droite) et tapez le mot de passe d'un compte admin. La session passe en vue admin (pastille ADMIN)
pendant 12 heures au plus ; « Quitter le mode admin » revient à la vue client. Pratique pour une
démonstration : on montre la vue du restaurateur, puis on ouvre les coulisses sans se déconnecter.

- Mots de passe hachés (PBKDF2-SHA256), jamais stockés en clair ; 5 essais ratés en 5 minutes bloquent 5 minutes.
- Session de 30 jours dans un cookie protégé (HttpOnly, SameSite=Strict).
- Réglages > Comptes (admin) : créer, supprimer, changer le mot de passe d'un compte.
- Mot de passe oublié : un admin le change depuis Réglages > Comptes. Si plus aucun admin ne peut
  se connecter, supprimez `commandes.db` (les tickets sont perdus) ou demandez de l'aide.

### 1.7 Utilisation au quotidien (vue restaurateur)

| Onglet | Usage |
|---|---|
| **Carte** | interrupteur « en vente » par article (rupture immédiate), « Modifier » (nom, prix, tailles, suppléments, sauce, choix), « + Ajouter un article », liste des sauces |
| **Réglages** | nom annoncé, pause des commandes, horaires par jour, modes (sur place, à emporter, livraison), « À quel nom ? », délais, conservation des données |
| **Tableau de bord** | appels, commandes, chiffre d'affaires, heures de pointe, articles vendus |
| **Cuisine** (`/cuisine`) | tickets en direct, « Prêt » puis « Retiré », panneau « Ruptures » |

Écran cuisine (pensé pour une tablette) :
- chaque ligne en gros (« 2 × Grande frite »), les précisions dessous (« ↳ Sauce Andalouse ») ;
- le plus ancien d'abord, avec son âge (« il y a 18 min » encadré au-delà de 15 min) ;
- « Prêt » par erreur : « Remettre en préparation » ; « Retiré » par erreur : « Rouvrir » (section « Retirés aujourd'hui ») ;
- si l'enregistrement échoue, le ticket ne change pas et un message le dit ;
- coupure réseau : les tickets restent affichés, un bandeau rouge donne l'heure de la dernière mise à jour, tout revient seul au retour du réseau (sans doublon) ;
- un client qui rappelle crée un nouveau ticket, signalé « Même numéro que le n° X » ; un ticket envoyé n'est jamais modifié en silence ;
- « Activer le son » : un bip à chaque nouvelle commande.
- Pas d'intégration caisse pour l'instant : le ticket est à ressaisir en caisse si le restaurant encaisse par ce moyen.

- **Carte** : la première modification copie la carte Excel en « carte maison », modifiable sur la
  page ; le classeur n'est plus lu ensuite (un admin peut y revenir : Carte > Configuration). Un prix
  vide ou nul est refusé. Une taille nommée « en menu » déclenche la question de la boisson ; un
  supplément « en américain » déclenche la proposition « Vous le voulez en américain ? ».
- **Horaires** : hors plages, l'assistante répond « Nous sommes fermés pour le moment. Nous ouvrons
  demain à 11 heures 30. » puis raccroche. Tout vide = toujours ouvert. Le test au micro ignore les horaires.
- **Pause** : décocher « Prendre les commandes par téléphone » (rush, fermeture exceptionnelle) ;
  un bandeau le rappelle sur la page avec un bouton « Reprendre les commandes ».
- **Données personnelles (RGPD)** : nom, numéro et adresse sont effacés des tickets après le
  nombre de jours choisi (30 par défaut), au démarrage puis toutes les 6 heures. Articles et
  montants restent pour les statistiques. Les conversations ne sont jamais écrites sur disque.
- Ce qui est enregistré sur la page remplace les valeurs du `.env`, sans redémarrage.

---

## 2. Conversation type (vraie carte Chez Toto)

C'est le serveur qui décide de chaque phrase de l'assistante (champ `dire` des outils) ; le
modèle la prononce telle quelle. Résultat : court, naturel, sans répétition, et moins de jetons.

| Client | Assistante |
|---|---|
| « Bonjour, il me faudrait un Toto Burger. » | « Oui, pas de problème. Et la sauce ? » (sans lire la liste) |
| « Ketchup. » | « Vous le voulez en américain ? » |
| « Non merci. » | « Avec ceci, une boisson ? » (+ « ou un dessert » si des desserts sont vendables) |
| « Oui, une canette. » | « Très bien. Coca, Fanta, Sprite ou eau ? » |
| « Coca. » | « Avec ceci ? » |
| « Non, c'est tout. » | « À quel nom ? » |
| « Dupont. » | « Parfait ! 1 Toto Burger sauce Ketchup et 1 Canette Coca. Ce sera prêt vers 19 heures 50, au nom de Dupont. Ça fera 9 euros 50 à régler au retrait. À bientôt ! » |

Le ticket part en cuisine quand cette dernière phrase a été entendue **jusqu'au bout**. Si le
client la coupe pour corriger (« attendez, deux canettes »), rien n'est envoyé : l'assistante
corrige et redit la phrase de fin. S'il la coupe juste pour dire « merci, au revoir », la
commande part quand même. Au téléphone, l'appel est raccroché ensuite.

Calcul : Toto Burger 8,00 € (`Menu POC!D20`) + Canettes 1,50 € (`Menu POC!D54`) = **9,50 €**.

### Nom, heure de retrait et livraison (onglet Réglages, valeurs de départ dans `.env`)

| Réglage | Par défaut | Effet |
|---|---|---|
| `DEMANDER_NOM` | `1` | « À quel nom ? » juste avant la phrase de fin ; le nom est sur le ticket |
| `DELAI_RETRAIT_MIN` | `15` | heure annoncée = maintenant + délai, arrondie aux 5 minutes (`0` : aucune heure) |
| `MODES` | `emporter` | parmi `sur_place,emporter,livraison` ; plusieurs : « Sur place ou à emporter ? » ; livraison : l'adresse est demandée |
| `LIVRAISON` | `0` | ancien réglage, équivaut à `MODES=emporter,livraison` |
| `DELAI_LIVRAISON_MIN` | `40` | heure de livraison annoncée |

- Si le client demande une heure (« pour 20 h 30 »), elle est reprise si la cuisine peut tenir ;
  sinon l'assistante annonce « au plus tôt vers… ». L'heure vient de l'horloge de l'ordinateur.
- Livraison : « Livraison vers 20 heures 15 au 12 rue des Lilas, au nom de Durand. Ça fera … à
  régler à la livraison. » Le numéro de l'appelant est aussi sur le ticket (téléphone).
- Le client peut corriger son nom ou son adresse pendant la phrase de fin : rien ne part,
  l'assistante redit la phrase corrigée.
- Pas encore géré : frais et zone de livraison.
- Une base `commandes.db` existante est complétée automatiquement (aucun ticket perdu).

`RECAP_FINAL=0` dans `.env` raccourcit la phrase de fin à « Parfait ! Ça fera 9 euros 50 à
régler au retrait. À bientôt ! » (déconseillé : le récapitulatif permet au client de repérer une
erreur d'écoute avant que la cuisine prépare).

---

## 3. Comment ça marche

```
Navigateur ──offre SDP──▶ serveur.py ──multipart sdp+session──▶ POST /v1/realtime/calls (OpenAI)
   ▲  audio WebRTC (micro/haut-parleurs)                    ◀── SDP answer + Location: …/rtc_xxx
   └──────────────────────────────────────────────▶ gpt-realtime-2.1-mini (voix marin)
serveur.py ──WebSocket wss://api.openai.com/v1/realtime?call_id=rtc_xxx──▶ outils, panier, ticket
Téléphone : Twilio ─▶ sip:proj_…@sip.api.openai.com ─▶ webhook realtime.call.incoming ─▶ accept ─▶ même WebSocket
```

* **Un seul moteur** (`commande.py`) pour le navigateur et le téléphone. Le modèle n'appelle
  que des outils : `ajouter_article`, `modifier_ligne`, `retirer_ligne`, `voir_panier`,
  `terminer_commande`, `transferer_equipe`. Le serveur valide
  produit, variante, option, choix, quantité et disponibilité, et calcule en centimes.
* **Le navigateur n'a jamais la clé.** Il envoie seulement son offre SDP, puis un unique
  `response.create` à l'ouverture de l'audio, pour que l'assistante parle en premier sans
  perdre les premiers mots.
* **Interruption** : en WebRTC et en SIP, OpenAI coupe et tronque l'audio non joué dès que le
  client parle (VAD sémantique, `interrupt_response`). Le serveur note la coupure.
* **Fin de commande sans accident** : le ticket n'est écrit que si
  1. le client a dit qu'il avait fini (« c'est tout », « non merci » à « Avec ceci ? ») sans
     demander de changement ; un « non, rajoutez une canette » n'est pas une fin ;
  2. la phrase de fin fournie par le serveur (récapitulatif + total) a été jouée **jusqu'au bout**
     (`output_audio_buffer.stopped`, sans coupure), ou coupée seulement par « merci, au revoir » ;
  3. le panier n'a pas changé depuis.

  Un appel ne peut produire qu'**un seul ticket** (contrainte SQLite). Les événements reçus deux
  fois (même `event_id`, même `call_id` d'outil, même `webhook-id`) sont ignorés. Raccrocher
  avant la fin n'écrit rien.
* **Trolls** : insulte, provocation, politique ou sujet sans rapport → outil `hors_sujet`, réponse
  fixe et courte (« On reste poli, s'il vous plaît. Qu'est-ce que je vous prépare ? » ou « Je suis là
  pour les commandes. »), sans débat. À la 2ᵉ insulte (ou au 4ᵉ hors-sujet), « Je vais raccrocher.
  Bonne journée ! » puis l'appel est coupé, au téléphone comme dans la page de test.
* **Détail d'une rubrique** : listes courtes préparées par le serveur, sans répéter le nom de la
  rubrique ni inventer d'article (« cheese, bacon, chèvre, raclette… » au lieu de « Cheese Burger,
  Bacon Burger… »).
* **Bruit** : si un « tour de parole » ne contient aucun mot (souffle, bruit de fond), la réponse
  qu'il a déclenchée est coupée : l'assistante ne répète pas sa question pour rien.
* **Limites** : 2 appels simultanés et 5 minutes par appel, réglables par
  `MAX_APPELS_SIMULTANES` et `DUREE_MAX_APPEL_S`. Au-delà, l'appel est raccroché côté OpenAI.
* **Modèles** : `gpt-realtime-2.1-mini`, voix `marin` par défaut, transcription `gpt-transcribe`
  (avec les noms de la carte comme vocabulaire, pour entendre « andalouse » et pas « Hannibal »).
  Si l'un est inaccessible au projet, l'erreur exacte d'OpenAI s'affiche ; aucun autre modèle
  n'est essayé.
* **Voix** : la liste « Voix » à côté des boutons propose les 10 voix Realtime (marin, cedar,
  coral, shimmer, sage, alloy, ash, ballad, echo, verse). Le choix se fait avant l'appel et reste
  mémorisé dans le navigateur ; `VOIX=` dans `.env` change la voix par défaut (et celle du
  téléphone). Le ton (enjoué, accent de France, phrases courtes) est fixé par la consigne.
* **Questions obligatoires** : « Et la sauce ? » (sauce comprise des sandwichs, burgers, tacos…)
  sans lire la liste, sauf si le client la demande ; « Coca, Fanta, Sprite ou eau ? » pour les
  canettes (liste réglable avec `CANETTES=` dans `.env`). Si le client a déjà dit la sauce et que
  le modèle oublie de la transmettre, le serveur la reprend dans la transcription de la phrase
  (seulement s'il n'y a qu'une sauce citée).
* **Propositions** : décidées après tous les ajouts d'une même phrase (pas de « une boisson ? »
  si le client vient d'en demander une) ; « en américain » compte comme frites comprises.
  Accepter « en américain » modifie la ligne existante, sans nouvel article.
* **Raccrochage automatique (téléphone)** : une fois la commande confirmée et l'au revoir joué en
  entier, le serveur raccroche (la ligne Twilio n'est plus facturée pendant que le client traîne).
  `RACCROCHER_APRES_CONFIRMATION=0` pour désactiver. Pas de raccrochage après un transfert.
* **Concision** : une ou deux phrases par réponse, pas de phrase d'attente, salutation dite une
  seule fois, total annoncé seulement au récapitulatif ou sur demande. L'audio de sortie est le
  poste le plus cher (20 $/M jetons) : moins de mots, c'est moins cher et plus rapide.
* **Mesures par appel**, affichées sur la page et dans `python cuisine.py appels` :
  * coût IA estimé : tarifs OpenAI relevés le 2 décembre 2026 — audio 10 $/M en entrée et
    20 $/M en sortie, texte 0,60 $/M (0,06 $/M en cache) et 2,40 $/M, transcription
    0,0045 $/min ; modifiables par `TARIF_*` ;
  * délai entre la fin de parole détectée (`speech_stopped`) et le début de la réponse audio
    (`output_audio_buffer.started`), vu côté serveur.

---

### Vente additionnelle (décidée par le serveur)

L'assistante est commerçante, sans être lourde : chaque sujet n'est proposé **qu'une fois par
appel**, et jamais après un refus. Après chaque ajout, le serveur renvoie au modèle la phrase à
dire (`dire`), quoi faire si le client accepte (`si_oui`), et les phrases suivantes s'il refuse
(`si_non`), dans cet ordre :

| Ordre | Proposition |
|---|---|
| 1 | « Vous le prenez en menu ? » si l'article existe en menu, sinon « Vous le voulez en américain ? » (+1,80 €, prix dit seulement si on le demande) |
| 2 | « Une sauce avec la frite ? » quand il y a des frites (Sauce supplémentaire 0,50 €) |
| 3 | « Avec ceci, une boisson ? » ou « Avec ceci, je vous propose une boisson ou un dessert ? » s'il n'y en a pas déjà |
| 4 | « Avec ceci ? » ; si le client a fini → phrase de fin |

Le dessert n'est proposé que si des desserts sont vendables. Dans « Menu POC », les desserts sont
« À valider — carte noire » ; ils sont vendus quand même par défaut (`MENU_VENDRE_A_VALIDER=Desserts`)
pour que l'assistante propose Mars, Magnum, Kinder, Tarte Daim ou Brownies. **Vérifiez leurs prix
dans l'Excel** (1,00 € à 2,00 €) avant d'ouvrir au public.

### Coût par appel et voix française (relevé le 2 décembre 2026)

Tarifs OpenAI (page Pricing) : `gpt-realtime-2.1-mini` audio 10 $/M jetons en entrée, 20 $/M en
sortie, 0,30 $/M en cache ; la version complète `gpt-realtime-2.1` coûte 32 / 64 $/M (environ
3 fois plus). OpenAI compte 1 jeton par 100 ms de voix du client et 1 jeton par 50 ms de voix de
l'assistante, soit environ **2,4 centimes de dollar par minute où l'assistante parle**. Le silence
n'est pas facturé (la détection de parole l'écarte). Le coût réel de chaque appel s'affiche sur la
page (« coût IA estimé ») et dans `python cuisine.py appels`.

* **Le moins cher qui marche : `gpt-realtime-2.1-mini`** (réglage actuel), avec les voix Realtime
  (marin, cedar, coral…). Aucune n'est une voix française native : choisissez à l'oreille.
* **La meilleure voix française : GPT-Live (`gpt-live-1.1`)**, nouveau modèle d'OpenAI avec deux
  voix françaises natives, `brise` (féminine) et `sillage` (masculine), refusées par l'API Realtime.
  Il est facturé à la durée : 0,05 $/min actif, 0,02 $/min en veille, plus le modèle texte qui
  exécute les outils. Probablement un peu plus cher que la mini pour une commande, et c'est une
  autre API (sessions `v1/live`, délégation des outils au serveur), avec WebRTC et SIP. À évaluer
  après la démo : ce n'est pas un simple changement de réglage.

Économies déjà en place : modèle mini, réponses d'une ou deux phrases, pas de liste lue sans
demande, salutation unique, propositions en phrases toutes faites, consigne identique pendant
tout l'appel (mise en cache automatique), durée maximale de 5 minutes (`DUREE_MAX_APPEL_S`),
raccrochage automatique au téléphone après l'au revoir.

## 4. Règles d'import du classeur

Feuille lue : **« Menu POC »**, la carte consolidée. « Carte rouge et blanche » et « Carte noire »
sont des sources : elles sont ignorées et signalées. `MENU_FEUILLE=…` permet d'en choisir une autre.

* **Lignes vendues** : statut « Lu sur la photo », vide ou « validé ». Les statuts « À valider »,
  « à confirmer », « prix incertain », « illisible » ou « non visible » mettent la ligne en
  **« à vérifier »**, visible dans la page et dans `python menu.py`. Résultat : 39 vendables,
  31 à vérifier (plats, salades et américains de la carte noire, Tiramisu au prix incertain,
  sauces sans prix, gratiné). Exception voulue : les **desserts** « À valider » au prix lisible
  sont vendus par défaut, pour que l'assistante puisse en proposer (`MENU_VENDRE_A_VALIDER=Desserts` ;
  mettez `MENU_VENDRE_A_VALIDER=` vide pour revenir aux seules lignes validées). Pour la démo, `MENU_ACCEPTER_A_VALIDER=1` vend aussi les lignes « À valider »
  dont le prix est lisible (61 articles), mais jamais celles au « prix incertain ».
* **Prix** : nombres Excel, ou textes `4,50 €` / `4.50` / `3€50`, convertis en centimes. Une cellule
  vide, illisible, nulle ou une formule sans valeur calculée envoie la ligne en « à vérifier ».
  Aucun prix n'est mis à zéro par défaut.
* **Traçabilité** : chaque prix garde sa feuille et sa cellule (`Menu POC!D14`), affichée dans
  « Vérifier une commande » et enregistrée sur le ticket.
* **« en américain »** : supplément = cellule E, contrôlé contre le « Prix en américain » (F = D + E).
  Il n'est proposé que si E est rempli, donc pas pour le Panini Nutella ni pour le Kebab barquette.
* **Menu enfant** : choix obligatoire Hamburger / nuggets / saucisse, avec frites, Caprisun et
  jouet inclus, donc jamais refacturés.
* **Variantes** (colonnes « Prix + frites », « Prix menu », « Viande seule ») : prises en charge
  si elles sont remplies. Quand un article a plusieurs versions, l'assistante fait préciser.
* **Sauce comprise** (règle de comptoir, ajoutée après l'import ; l'Excel n'est pas modifié) :
  pour les rubriques Sandwichs, Hamburgers, Tacos, Kebabs, Américains et Naans, l'assistante
  demande toujours la sauce. Liste = noms de la rubrique « Sauces » (`Menu POC!C63:C69` : Ch’ti,
  Oignon, Cocktail halal, Andalouse, Ketchup, Poivre, Américaine), ou « sans sauce ». Elle ne
  change pas le prix. **Hypothèse à confirmer avec le restaurant** : l'Excel n'affiche aucun prix
  par sauce, seulement « sauce supplémentaire : 0,50 € » ; on en déduit qu'une sauce est comprise.
  Une deuxième sauce se facture avec « Sauce supplémentaire » (`D70`), dont on demande laquelle.
  Paninis et Panini Nutella : pas de question de sauce. Réglable dans `.env` :
  `SAUCE_CATEGORIES=Sandwichs,Hamburgers,…` (vide = jamais de question de sauce) et
  `SAUCE_EXCLURE=nutella|chocolat` (articles exclus).
* **Boisson du menu** : quand un article est pris « en menu » (colonne « Prix menu » remplie),
  l'assistante demande la boisson parmi la rubrique « Boissons ». Dans « Menu POC », cette colonne
  est vide pour tous les articles : il n'y a donc **pas de menu adulte à vendre** tant que le
  restaurant ne l'a pas rempli (la carte noire montre des prix « menu » pour les burgers, mais
  ce ne sont pas ceux de la carte consolidée). Le menu enfant garde son Caprisun inclus.
* **Noms ambigus** : « Thon » existe en sandwich, panini et salade. Les noms affichés deviennent
  « Sandwich Thon » et « Panini Thon », mais le libellé exact de l'Excel est conservé.

---

## 5. Tests et résultats

| Type | Commande | Résultat au 2 décembre 2026 |
|---|---|---|
| Tests automatisés, carte fictive + faux OpenAI | `python -m pytest -q test_poc.py` | **52 réussis** |
| Contrôles du classeur réel | `python -m pytest -q test_menu_excel.py` | **21 réussis** |
| Test navigateur (Chromium, faux OpenAI, vraie page et vrai Excel) | `node outils/test_navigateur.mjs` (facultatif, Node + Playwright) | **réussi** |
| Accès réel OpenAI avec la clé du projet | bouton « Vérifier la clé et les modèles » | les deux modèles sont accessibles ; la création de session WebRTC avec la configuration complète est acceptée (201, `Location` reçu) et le raccrochage répond 200 |
| **Essai réel au micro** | section 1.5 | **à faire par Loïc** : l'environnement de développement bloque l'audio WebRTC (UDP) et les WebSockets, donc ni son ni canal de contrôle n'ont pu être testés en réel |
| **Appel téléphonique réel** | section 6 | **non fait** : pas de compte ni de numéro Twilio |

Les tests automatisés couvrent :
* le panier : variantes, options, choix, inclus, quantités, ruptures, refus ;
* la fin de commande : phrase de fin coupée par une correction (pas de ticket) ou par
  « merci, au revoir » (ticket), « non, rajoutez… » refusé comme fin, bruit sans paroles ;
* le déroulé de vente : « Et la sauce ? » sans liste, une question à la fois, chaque proposition
  une seule fois, rien de reproposé après un refus ;
* les doublons d'événements et de webhooks, l'isolation de deux appels simultanés et la limite d'appels ;
* la durée maximale, l'abandon sans ticket et le nouvel appel qui repart d'un panier vide ;
* la signature du webhook, `accept` SIP et le transfert vers le numéro configuré uniquement ;
* le démarrage sans Twilio, la page et la cuisine ;
* l'absence de clé dans le navigateur et dans les journaux ;
* le refus des requêtes arrivées par tunnel ou d'une autre origine ;
* la traduction des erreurs (clé invalide, quota, modèle inaccessible) ;
* l'extraction du montant entendu.

Ils ne valident **pas** la voix. `outils/essai_voix_reel.mjs` joue des phrases enregistrées dans
un vrai Chromium relié au vrai OpenAI. Il demande un réseau qui laisse passer WebRTC (UDP),
comme celui de Loïc. Avec `serveur.py` lancé : `node outils/essai_voix_reel.mjs outils/phrases commande`
(scénarios : `commande`, `abandon`, `hors_sujet` ; phrases en voix de synthèse OpenAI ; coût de
quelques centimes ; il faut Node.js et `npm install playwright` puis `npx playwright install chromium`).

### Valider l'audio en deux minutes (Loïc)

1. `python serveur.py`, puis ouvrir http://localhost:8080 : bandeau vert, 39 articles.
2. Cliquer « Vérifier la clé et les modèles » : les deux modèles sont accessibles.
3. Avec un casque, cliquer « Tester au micro » : la salutation s'entend après quelques secondes.
4. Suivre la conversation de la section 2. Le panier se remplit à l'écran.
5. À « Avec ceci ? », dire « c'est tout » : récapitulatif + total, puis le ticket apparaît.
6. Refaire un appel et couper la phrase de fin (« attendez, deux canettes ») : pas de ticket,
   elle corrige et redit la phrase de fin.
7. Regarder sous le panier le délai de réponse et le coût estimé de l'appel.

---

## 6. Téléphone : Twilio → OpenAI SIP (facultatif)

Parcours : numéro français Twilio → Elastic SIP Trunk → OpenAI Realtime (SIP) → webhook vers
ce serveur → même panier et même cuisine. **N'achetez rien pour la démo micro.**

**Côté OpenAI** (platform.openai.com) :
1. *Settings → Project → General* : notez l'ID du projet (`proj_…`).
2. Exposez **uniquement le port du webhook (8081)** en HTTPS, par exemple
   `cloudflared tunnel --url http://localhost:8081` ou `ngrok http 8081`.
   URL du webhook : `https://VOTRE-TUNNEL/webhook`.
3. *Settings → Project → Webhooks → Create* : collez cette URL et abonnez l'événement
   **`realtime.call.incoming`**. Copiez le **secret de signature** (`whsec_…`) dans `.env` :
   `OPENAI_WEBHOOK_SECRET=whsec_…`.
4. Facultatif : `NUMERO_EQUIPE=+33…`. C'est le seul numéro vers lequel l'assistante transfère
   (allergie, demande d'un humain). Sans lui, aucun transfert n'est promis.
5. Redémarrez `serveur.py`. Le bandeau indique `Téléphone (SIP) : webhook actif sur le port 8081`.
   Sans secret, le webhook répond 503 et le mode micro marche normalement.

**Côté Twilio** (console.twilio.com) :
6. Numéro français : *Phone Numbers → Buy a number*, pays France. Twilio exige un dossier
   réglementaire (identité et adresse selon le type de numéro, voir « Twilio Regulatory
   Guidelines — France »). À faire par le restaurant.
7. *Elastic SIP Trunking → Trunks → Create new SIP Trunk*.
8. *Origination → Add new Origination URI* :
   `sip:proj_VOTRE_ID@sip.api.openai.com;transport=tls` (ou `sip-eu.api.openai.com` pour une
   résidence des données en Europe), Priority 10, Weight 10.
9. *General* : activez **Call Transfers**, plus **PSTN transfer** si `NUMERO_EQUIPE` est un numéro
   de téléphone. *Secure Trunking* (TLS/SRTP) est recommandé.
10. *Numbers* : ajoutez le numéro français au trunk.
11. Appelez le numéro : l'assistante répond, et le ticket arrive dans la même vue cuisine,
    marqué « téléphone » avec le numéro de l'appelant.

La page `:8080`, la cuisine et la création de sessions payantes restent privées : le tunnel
ne voit que `:8081/webhook`. Même pointée par erreur sur 8080, la page refuse les requêtes venues
d'un tunnel (403). Périmètre : un établissement, commandes à emporter, paiement au retrait.

**Reste à faire pour un vrai appel** : compte Twilio, dossier réglementaire et numéro français,
trunk configuré (étapes 7 à 10), tunnel HTTPS, webhook OpenAI et `OPENAI_WEBHOOK_SECRET`.

---

### Coût de la ligne et alternatives à Twilio (relevé le 2 décembre 2026, à revérifier)

| Opérateur | Numéro français | Appel entrant | Compatible OpenAI SIP |
|---|---|---|---|
| Twilio Elastic SIP Trunking | 1,35 $/mois (+ dossier identité/adresse) | 0,006 $/min | oui, tutoriel officiel Twilio et OpenAI |
| Telnyx | à partir de 1 $/mois | tarif France non publié (« à partir de » 0,0032 $/min aux États-Unis) | oui, guide Telnyx pour GPT-Live (TLS + SRTP obligatoire) |
| OVH SIP Trunk | 4 € HT/mois + 9,99 € HT de mise en service | à la consommation | non vérifié (SRTP non confirmé) |
| Zadarma | non relevé | non relevé | annonce TLS et SRTP, non testé avec OpenAI |

Ordre de grandeur pour 100 commandes de 2 minutes par mois avec Twilio : 1,35 $ + 200 min × 0,006 $
≈ **2,55 $/mois**, contre environ 4 à 5 $ d'IA. La ligne n'est donc pas le gros poste ; changer
d'opérateur ferait gagner environ 1 $ par mois, au prix d'une configuration moins documentée.
Le renvoi de la ligne du restaurant vers ce numéro est facturé par l'opérateur du restaurant
(souvent inclus vers un fixe français) : à vérifier sur son forfait, sans modifier la ligne pour le POC.

## 7. Fichiers et commandes

| Fichier | Rôle |
|---|---|
| `Lancer.bat`, `lancer.command` | lancement en double-clic (Windows, macOS) : installation la 1re fois, `.env`, serveur, navigateur |
| `serveur.py` | serveur aiohttp : page `:8080`, API locale, webhook `:8081` |
| `voix.py` | sessions OpenAI Realtime (WebRTC, SIP), canal de contrôle, erreurs, signature du webhook |
| `commande.py` | moteur commun : outils, consigne vocale, règles de confirmation, coûts, montant entendu |
| `panier.py` | règles du panier, calcul en centimes |
| `menu.py` | lecture du classeur (ou de `menu.json`), rapport d'import |
| `cuisine.py` | tickets et journal d'appels SQLite (`commandes.db`) |
| `static/` | page de test, vue cuisine, tableau de bord, logo |
| `test_poc.py`, `test_menu_excel.py`, `references_excel.json` | tests |
| `outils/` | faux OpenAI, test navigateur, essai voix réel |

```
python serveur.py                     démarre (http://localhost:8080)
python menu.py                        rapport d'import de la carte (après un changement de prix)
python cuisine.py                     tickets du jour
python cuisine.py appels              derniers appels : durée, coût estimé, latence, ticket
python cuisine.py pret 3              ticket n°3 « prêt »
python cuisine.py reinitialiser --oui vide tickets et appels (avant une démo)
python -m pytest -q                   tous les tests
```

### Tableau de bord (onglet « Tableau de bord »)

Aujourd'hui, 7 jours ou 30 jours : appels (téléphone / test micro), commandes et taux de
commande, chiffre d'affaires et panier moyen, coût IA total et par commande, durée moyenne,
temps de réponse, appels par heure, **où les appels s'arrêtent** (raccroché sans parler, sans
rien commander, pendant la commande, au nom ou à l'adresse, pendant la phrase de fin, abus,
passé à l'équipe), articles les plus vendus et derniers appels. Comme la page, il reste privé
(refusé derrière un tunnel). Les appels passés avant cette version apparaissent en
« Non renseigné ».

## 8. Dépannage

| Symptôme | Action |
|---|---|
| « Micro refusé » | cadenas de la barre d'adresse → autoriser le micro pour localhost → « Réessayer » |
| « Clé API refusée » | corriger `OPENAI_API_KEY` dans `.env`, redémarrer |
| « Quota OpenAI épuisé » | platform.openai.com → Settings → Billing : ajouter du crédit |
| « Modèle ou accès refusé » | Settings → Project → Limits : autoriser `gpt-realtime-2.1-mini` et `gpt-transcribe` |
| « Connexion audio perdue » | vérifier Internet ; le panier non confirmé est abandonné ; relancer |
| Pas de son | vérifier la sortie audio du système ; utiliser Chrome ou Edge |
| L'assistante s'entend elle-même | utiliser un casque |
| « Plusieurs classeurs trouvés » | `MENU_XLSX=nom.xlsx` dans `.env` |
| Port occupé | `PORT=8090` dans `.env` |

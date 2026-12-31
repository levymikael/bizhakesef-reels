"""Monte un reel « motion design » 1080x1920 à partir des slides d'un carrousel Bizhakesef.

Étapes :
1. Gemini lit les slides et écrit, pour chaque scène, la phrase de voix off et le contenu à animer
   (sur-titre, titre, chiffre, tendance), et nomme la société ou la personne principale.
2. Photo de cette société ou personne récupérée sur Wikipédia (Wikimedia Commons), affichée en couverture.
3. Synthèse vocale Gemini, détection des pauses : chaque scène démarre au début de SA phrase.
4. Animation HTML (reel.html) filmée image par image dans Chromium (Playwright), puis FFmpeg :
   voix, fond rythmé qui s'efface sous la voix, whoosh à chaque transition.

Usage :
  python render_reel.py job.json sortie.mp4
job.json : {"id": "...", "slides": ["https://.../1.jpg", ...], "caption": "...", "titre": "..."}
Variables : GEMINI_API_KEY (obligatoire), FFMPEG (défaut « ffmpeg »), PW_CHANNEL (ex. « msedge » en local).
Musique : un fichier music.mp3 posé à côté de ce script remplace le fond rythmé synthétisé.
"""
import hashlib, base64, json, os, re, subprocess, sys, tempfile, unicodedata, urllib.parse, urllib.request, wave
from pathlib import Path

FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
KEY = os.environ["GEMINI_API_KEY"]
TEXT_MODELS = ["gemini-flash-lite-latest", "gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-flash-latest",
               "gemini-3.1-flash-lite", "gemini-3.8-flash", "gemma-4-31b-it"]  # Lite d'abord (Flash limité à 20 requêtes/jour) ; relais sur d'autres générations
# Relais ajoutés le 30/11 : Gemini 3.8 Flash (génération récente), puis Gemma 4 (quota séparé, remplace Cerebras devenu payant)
# Choix des photos : le modèle le plus exigeant d'abord (peu d'appels par jour), puis les modèles habituels
RANK_MODELS = ["gemini-flash-latest", "gemini-3.6-flash"] + [m for m in TEXT_MODELS if m not in ("gemini-flash-latest", "gemini-3.6-flash")]
TTS_MODELS = ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"]
VOICE = os.environ.get("REEL_VOICE", "Charon")
W, H, FPS = 1080, 1920, 30
SPEED = 1.0        # vitesse naturelle (retour des abonnés : 1,1 était trop rapide)
LEAD = 0.15        # la voix démarre presque immédiatement (accroche)
TAIL = 0.9
MUSIC_VOL = 0.5    # fond musical, atténué automatiquement quand la voix parle
UA = {"User-Agent": "BizhakesefReel/1.0 (https://github.com/levymikael/bizhakesef-reels)"}
NAV = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"}


def _url_sure(u):
    """Adresse utilisable telle quelle : espaces et caractères non ASCII encodés (« URL can't contain control
    characters » sur des photos de presse dont le nom de fichier contient des espaces), le reste inchangé."""
    return urllib.parse.quote(u or "", safe="%/:=&?~#+!$,;'@()*[]")

PROMPT = """Tu prépares un reel Instagram de @bizhakesef, un média d'information en français sur l'économie israélienne.
Les {N} images jointes sont les slides du carrousel, dans l'ordre. Le reel aura exactement {N} scènes : la scène n°k reprend la slide n°k.

Pour chaque scène :
- `phrase` : la phrase de voix off lue pendant la scène, 5 à 9 mots (limite stricte : le reel entier doit durer moins de 22 secondes, car les spectateurs décrochent vite), courte et rythmée. Ton de présentateur de journal économique : factuel, neutre, pas de tutoiement, pas de question. Nombres en toutes lettres comme ils se prononcent (« quatre virgule quatre milliards de dollars »). La phrase 1 est une accroche forte avec le fait ou le chiffre le plus marquant.
- `kicker` : sur-titre de 1 à 3 mots en majuscules (ex. « RÉSULTATS », « CHIFFRE D'AFFAIRES »).
- `titre` : le message de la scène, 50 caractères maximum, sous forme de PHRASE COMPLÈTE avec un sujet et un verbe conjugué (« L'action tombe à 41 ₪ », « La valeur de la banque ne change pas »), jamais un groupe nominal (« Chute du nominal unitaire », « Capitalisation boursière stable », « Tendance annuelle négative » sont interdits). Aucun qualificatif absent de la source (« historique », « record », « inédit », « massif »), nombres écrits en chiffres (« 237,8 Md$ », jamais en lettres), le shekel écrit ₪ (« 6 Md₪ », jamais NIS). Ne recopie pas le texte de la slide : résume-le. Jamais un libellé générique comme « À retenir » ou « Baisse » : le titre énonce l'information elle-même.
- `texte` : précision utile en 85 caractères maximum, qui apporte un fait de plus (ne répète ni le titre ni le chiffre), ou "". Ici, les nombres s'écrivent en chiffres (« 185 M$ », « 1,82 $ »).
- `chiffre` : le chiffre clé tel qu'affiché, court, avec unité et signe (ex. « 670 M$ », « -45 % », « +3,2 % »), ou "".
- `tendance` : « hausse », « baisse » ou « neutre ».
- `garder` : « oui » si la scène apporte un FAIT CONCRET nouveau (un chiffre, une date, un nom, une décision précise) ; « non » si elle n'apporte qu'une formule générale ou un commentaire (« Un tournant pour le secteur », « Une décision très commentée ») ou répète une autre scène. Toujours « oui » pour la scène 1 et la scène de fin.
- `avant` : "" sauf pour la scène 1 (voir plus bas).
- `emoji` : l'emoji « sticker » de la slide quand elle en affiche un (pastille ronde), sinon un seul emoji qui montre l'OBJET concret de la scène (🍔 prix du Big Mac, 👟 chaussures, ⛽ carburant, 🛒 supermarché, ✈️ vols, 🏠 logement, 💊 pharmacie, 📱 téléphonie, 💵 dollar), ou "" quand la scène n'a pas d'objet concret. Jamais d'émotion, de drapeau ni de flèche ou graphique ; jamais deux fois le même ; "" pour la scène 1 et la scène de fin.
- `entite_wikipedia` : si la scène parle surtout d'une autre société ou personne que l'entité principale, son titre exact sur Wikipédia en anglais ; sinon "".
La scène 1 est l'accroche, décisive : la plupart des spectateurs décident de rester ou de passer en moins de 3 secondes. Pour elle seule :
- `chiffre` obligatoire dès que l'information comporte un nombre (montant, pourcentage, prix, record, date) : le plus frappant.
- Un MONTANT en millions ou en milliards (prix d'un rachat, levée de fonds, fortune, amende, contrat, valorisation) est prioritaire pour `chiffre` : il attire l'œil plus que tout autre nombre. Seule exception : un effet concret chiffré pour le public (prix, salaire, impôt, loyer), qui passe avant. Ce montant ne suffit jamais seul : le `titre` et la `phrase` le rattachent à ce que le public connaît, une marque, une personne, ou ce que fait la société (« l'équipementier du char Merkava », « le géant israélien du transport maritime »), jamais au seul nom d'une société inconnue du public (« Elbit veut 300 M$ pour Kinetics » est raté ; « Elbit met en vente un équipementier du Merkava » convient).
- `titre` : le fait et sa conséquence concrète, jamais un simple sujet. « Taxe sur les billets d'avion » est interdit ; « Une nouvelle taxe sur chaque billet d'avion » convient. Quand l'information comporte deux nombres qui se comparent (avant et après, demandé et obtenu, prévu et réalisé, un chiffre et son record précédent), montre ce CONTRASTE : les deux nombres vont dans `avant` et `chiffre`, qui s'affichent en grand (« 30 ₪ → 45 ₪ ») ; c'est la formule qui retient le mieux (« de 38 m² à 6 Md₪ »). Les deux nombres ont la même unité et mesurent la même chose, et la source les oppose vraiment : la même grandeur à deux moments (« 544 ventes contre 1 221 le trimestre précédent », « passe de 30 à 45 ₪ ») ou pour deux sujets qu'elle compare (« le salaire d'un ministre, quatre fois le salaire moyen »). Une FOURCHETTE n'est jamais un avant/après : « entre 76 et 92 ₪ », « 76-92 ₪ de l'heure », « de 76 à 92 ₪ selon l'ancienneté » décrivent des valeurs qui coexistent, pas une hausse ; dans ce cas `avant` reste "". Le titre dit alors ce que ce contraste signifie, sans répéter ces deux nombres et sans rien changer au sens de la source (qui gagne, qui perd, qui paie) : pour un abonnement qui passe de 30 à 45 ₪, « L'abonnement augmente de moitié ». Dans tous les cas, le titre ne répète jamais le nombre de `chiffre`, mais il doit se comprendre SEUL, en une seconde : il nomme l'objet (le beignet, le salaire, le litre d'essence) et dit ce que le chiffre ou le contraste signifie (« Un beignet peut coûter vingt fois plus cher », « L'essence baisse pour le deuxième mois »). Interdit : tout renvoi vague au chiffre affiché, comme « ce montant », « ce prix », « ce niveau », « autant de… », « des sommets », « en trombe » ; un titre qui n'a de sens qu'en lisant le chiffre est raté.
- `avant` : le nombre de comparaison quand il existe (« 205 ₪ », « 2,5 M₪ »), écrit comme `chiffre`, qui reste la valeur d'arrivée ou la plus frappante ; sinon "". Les deux nombres doivent figurer dans les slides ou la légende.
- `kicker` : le sujet précis en 1 à 3 mots (« BILLETS D'AVION », « EL AL », « SHEKEL »), jamais une rubrique (« MACRO », « TECH », « ENTREPRISES », « MARCHÉS », « BOURSE »). Quand l'information porte sur une société ou une personne, c'est son nom (« MIZRAHI TEFAHOT »), et le titre la nomme aussi.
- `phrase` : 5 à 9 mots, qui commence directement par le fait ou le chiffre, sans préambule (« Israël envisage », « Selon », « Voici »).
- Quand le sujet a un nom que le public connaît (une marque, une société, une personne, une ville, la Bourse de Tel-Aviv, la TVA), ce nom ouvre le `titre` et la `phrase` : le spectateur sait de quoi il s'agit dès le premier mot (« Carrefour Israël va passer aux mains des frères Sapir »).
- Quand l'information est un CLASSEMENT (top, palmarès, « les 5 villes où… »), la scène 1 l'annonce comme tel (« Le top 5 des villes où l'on gagne le plus »), sans donner d'avance le n°1 : le spectateur reste pour le découvrir.
- Les termes forts (record mondial, première, le plus grand, le seul, le chiffre clé) vont TOUJOURS dans le `titre`, qui s'affiche en grand, jamais seulement dans le `texte`, écrit en petit : si un `texte` contient un mot plus fort que son `titre`, échange-les. Un titre vague (« bat tous les records ») ne remplace pas le terme exact (« Record mondial pour un seul vol »).
- Si les slides ou la légende présentent le fait comme un record, une première, le plus grand ou le seul, le `titre` et la `phrase` de la scène 1 le disent avec ce mot exact (« Record mondial pour un seul vol », « Une première mondiale ») : le chiffre seul ne dit pas au spectateur qu'il est exceptionnel.
Quand l'information touche le quotidien du public (prix, shekel, impôts, salaires, logement, crédit, voyages), la scène 1 annonce d'abord cet EFFET CONCRET pour les gens, avec son chiffre (« 45 ₪ de plus par billet d'avion »), plutôt que la décision ou l'acteur qui la prend : c'est ce qui retient au-delà de 3 secondes. Toujours à la troisième personne, sans exagération.
Le public ne connaît pas les sociétés israéliennes : à sa première apparition (scène 1 ou 2), chaque société ou personne au cœur de l'information est présentée par son activité et, quand les slides ou la légende le donnent, sa taille (« l'enseigne de chaussures TO GO », « Scoop et ses 75 magasins », « le groupe américain F5 »), dans le `texte` de la scène ou dans sa `phrase`. Reprends uniquement les présentations des slides et de la légende, sans en ajouter. Un rôle (fondateur, cofondateur, PDG, actionnaire, investisseur, acheteur) n'est attribué à une personne ou à une société que s'il est écrit tel quel dans les slides ou la légende : celui qui finance une société n'en est pas le fondateur, une levée de fonds en cours n'est pas une levée réalisée.
La dernière scène est la scène de fin : `phrase` exactement « Suivez Bizhakesef pour l'actualité économique d'Israël. », les autres champs vides.

`entite` : la société, la personnalité ou l'institution au cœur de l'information. Jamais la SOURCE d'une prévision, d'une étude, d'une analyse ou d'un commentaire (les économistes d'une banque, un cabinet d'analystes, une agence de notation qui commente, un institut de sondage, un média) : quand l'information est « selon la banque X, le dollar tombera à 3 ₪ », le sujet est le shekel (type « aucune »), pas la banque X. La source n'est l'entité que si l'information porte sur elle-même (ses résultats, son rachat, sa décision). Quand une personnalité est nommée dans le titre parce que l'information dépend d'elle (« un dollar à 3 ₪ en cas de gouvernement Eisenkot »), c'est elle l'entité (type « personne ») : son visage attire l'œil, et `theme_photo` apporte l'image du sujet (les billets, etc.). `nom` : son nom usuel. `wikipedia` : son titre exact sur Wikipédia en anglais (ex. « Teva Pharmaceuticals », « Bezalel Smotrich », « Bank of Israel »). `type` : « entreprise », « personne », « institution », ou « aucune » pour un sujet général. `site` : pour une société ou une institution, le domaine de son site officiel (« biocatch.com », « boi.org.il »), seulement si tu en es certain ; sinon "".
`acteurs` : les AUTRES sociétés ou personnes au cœur de l'information, en plus de `entite` (l'acheteur et la cible d'un rachat, les deux partenaires d'un accord, deux concurrents comparés, le dirigeant qui part et celui qui arrive), au plus 2, avec `nom`, `wikipedia`, `type`, `recherche_photo` et `site` comme pour `entite` ; [] si l'information ne concerne vraiment qu'un acteur. Jamais une institution qui se contente d'autoriser, de commenter ou de prévoir, ni la source d'une étude ou d'une prévision, ni un importateur, distributeur ou prestataire inconnu du grand public. Quand l'information associe une personnalité ou une société à un PHÉNOMÈNE distinct qui se montre en image (un taux de change, une chute de prix, une hausse des taux, une vague de licenciements), ajoute ce phénomène comme acteur de type « theme » : `nom` court et exact (« Baisse du dollar »), `wikipedia` "", `recherche_photo` deux requêtes d'images concrètes en anglais (« falling chart red arrow | US dollar banknotes »), `illustration` une description en anglais pour un générateur d'images, sans texte ni chiffres (« red downward arrow chart over a pile of US dollar banknotes, editorial financial photography »). Attention au sens : un dollar à 3 ₪, c'est le dollar qui baisse et le shekel qui monte.
`recherche_photo` : deux ou trois requêtes en anglais séparées par « | », de la plus précise à la plus large, pour trouver la meilleure photo de couverture dans une banque d'images : le sujet lui-même s'il se photographie, sinon une image concrète qui l'illustre. Pour une société ou une institution, commence par une photo concrète et reconnaissable qui la montre en activité (son dirigeant nommé, son produit phare, un de ses magasins, avions, navires ou usines), puis son logo en dernière requête : la couverture s'affiche en plein écran et une vraie photo retient bien mieux qu'un logo ; pour une personne, son nom. Jamais de bureaux ni de siège. Pour un sujet général (type « aucune »), mêmes règles que `theme_photo` ci-dessous : une scène concrète qui montre le fait, jamais une requête vague (« Israel tech ecosystem », « Israel economy »). Exemples : « El Al logo | El Al Boeing 787 », « Bank of Israel logo | Bank of Israel emblem », « Benjamin Netanyahu », « new israeli shekel | shekel coins », « Tel Aviv construction cranes | apartment construction Israel ».
`vedette` (dans `entite`) : ce que le public doit VOIR : la marque, l'enseigne, le produit ou le magasin dont parle l'information, en caractères latins. Quand une société lance, relance, rachète ou vend une marque ou une enseigne, c'est cette marque, pas la société mère (Shufersal relance son enseigne Hyper Neto : « Hyper Neto » ; Rami Levy lance le cola ColamaX : « ColamaX » ; la franchise KFC est vendue : « KFC »). "" quand aucune marque ni aucun produit n'est en jeu (taux, monnaie, budget, statistiques). `vedette_he` : deux à quatre mots en hébreu pour retrouver ce sujet dans la presse israélienne, le nom de la marque puis celui de la société (« היפר נטו שופרסל »), ou "".
`theme_photo` : trois requêtes en anglais séparées par « | » pour une image concrète et spectaculaire de l'OBJET de l'information (le secteur, le produit, l'activité touchée), indépendamment de l'entité, ancrée en Israël quand c'est possible (compagnie, lieu ou objet israélien), et précise (« passenger airliner », pas « airplane », qui ramène des avions militaires). Exemples : taxe sur les vols → « El Al Boeing 787 | Ben Gurion airport | passenger airliner takeoff » ; gaz → « offshore gas platform | gas rig Mediterranean » ; immobilier → « construction cranes Tel Aviv | apartment towers construction » ; shekel → « shekel banknotes | shekel coins » ; puces → « semiconductor wafer | computer chip ». Quand le sujet est abstrait ou social (licenciements, salaires, chômage, inflation, impôts, budget, coût de la vie), décris une SCÈNE HUMAINE concrète qui montre le fait, comme dans une banque de photos d'agence : licenciements tech → « employee carrying cardboard box leaving office | empty office desks | worker packing belongings desk » ; salaires → « payslip salary | worker counting money » ; impôts → « tax form calculator | paying taxes » ; coût de la vie → « supermarket shopping cart prices | grocery receipt ». Jamais de requête vague comme « Israel economy » ou « tel aviv startup ». La troisième requête est toujours un ou deux mots-clés simples, comme on les tape dans une banque d'images (« layoffs », « unemployment », « salary », « inflation »).
`illustration` : une description en anglais (25 à 45 mots) d'une photo réaliste qui montre LE FAIT annoncé, pour un générateur d'images : une scène concrète, son lieu (en Israël quand c'est pertinent : Tel-Aviv, Jérusalem, Haïfa, le port d'Ashdod, l'aéroport Ben Gourion…), les objets, la lumière. Jamais de texte, de chiffres, de logo, de marque, de drapeau, ni de personne réelle identifiable ou nommée ; des silhouettes anonymes sont possibles. Exemple, ventes de logements neufs en chute à Tel-Aviv : « empty brand-new apartment with bare white walls and large windows overlooking the Tel Aviv skyline at dusk, quiet and unsold, editorial real-estate photography ».

Uniquement les faits des slides et de la légende. Chaque nombre, dit ou affiché, doit être exactement celui de la slide (si la slide affiche 670 M$, la voix dit « six cent soixante-dix millions de dollars »). Pas d'emoji ailleurs que dans `emoji`, pas de hashtag.

LÉGENDE :
"""
SCENE = {"type": "object", "properties": {k: {"type": "string"} for k in
         ("phrase", "kicker", "titre", "texte", "chiffre", "avant", "tendance", "garder", "entite_wikipedia", "emoji")},
         "required": ["phrase", "kicker", "titre", "texte", "chiffre", "avant", "tendance", "garder", "entite_wikipedia", "emoji"]}
SCHEMA = {"type": "object", "required": ["entite", "acteurs", "scenes"], "properties": {
    "entite": {"type": "object", "required": ["nom", "wikipedia", "type", "recherche_photo", "theme_photo", "vedette", "vedette_he"],
               "properties": {"nom": {"type": "string"}, "wikipedia": {"type": "string"}, "type": {"type": "string"},
                              "recherche_photo": {"type": "string"}, "theme_photo": {"type": "string"}, "illustration": {"type": "string"},
                              "site": {"type": "string"}, "vedette": {"type": "string"}, "vedette_he": {"type": "string"}}},
    "acteurs": {"type": "array", "items": {"type": "object", "required": ["nom", "wikipedia", "type", "recherche_photo"],
                "properties": {k: {"type": "string"} for k in ("nom", "wikipedia", "type", "recherche_photo", "site", "illustration")}}},
    "scenes": {"type": "array", "items": SCENE}}}
FAITS_MAX = 3  # actualité : couverture, 3 éléments de la news, fin (15 à 20 secondes)
FAITS_MIN = 3


def gemini(model, body):
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps(body).encode(), headers={"x-goog-api-key": KEY, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.load(r)


def relais_ia(body):
    """Dernier recours hors Google (texte seulement) : la requête Gemini est traduite au format OpenAI et envoyée au relais
    Cloudflare (/ia, gpt-oss-120b gratuit ; Mistral et Cerebras sont devenus payants le 11/12/2026), puis la réponse est
    remise au format Gemini."""
    textes = [p["text"] for p in body["contents"][0]["parts"] if "text" in p]
    if any("inlineData" in p for p in body["contents"][0]["parts"]):
        raise RuntimeError("relais IA : images non prises en charge")
    gc = body.get("generationConfig", {})
    msgs = [{"role": "user", "content": "\n\n".join(textes)}]
    si = body.get("systemInstruction", {}).get("parts", [])
    if si:
        msgs.insert(0, {"role": "system", "content": "\n".join(p.get("text", "") for p in si)})
    req = {"temperature": 0.3, "messages": msgs}
    if gc.get("responseJsonSchema"):
        req["response_format"] = {"type": "json_schema", "json_schema": {"name": "reponse", "schema": gc["responseJsonSchema"]}}
    hook = os.environ["MAKE_HOOK_URL"]
    r = urllib.request.Request(WORKER_IA, data=json.dumps(req).encode(),
                               headers={"Content-Type": "application/json", "User-Agent": "Bizhakesef-GitHub",
                                        "X-Relais": hashlib.sha256(hook.encode()).hexdigest()})
    with urllib.request.urlopen(r, timeout=180) as resp:
        txt = json.load(resp)["choices"][0]["message"]["content"]
    return {"candidates": [{"content": {"parts": [{"text": txt}]}}]}


WORKER_IA = "https://bizhakesef-bot.levymikael.workers.dev/ia"


MODELES = []  # modèle qui a répondu à chaque appel (étape : modèle), affiché dans le journal et le résumé du montage


def _note_modele(etape, modele, echecs):
    MODELES.append(f"{etape} : {modele}" + (f" ({echecs} essai{'s' if echecs > 1 else ''} refusé{'s' if echecs > 1 else ''} avant)" if echecs else ""))
    print("modèle —", MODELES[-1], file=sys.stderr, flush=True)


def first_ok(models, body):
    import time
    last, echecs = None, 0
    etape = sys._getframe(1).f_code.co_name  # fonction appelante : analyse, verifier, choix de photo, voix…
    for attempt in range(3):
        for m in models:
            try:
                d = gemini(m, body)
                _note_modele(etape, m, echecs)
                return d
            except Exception as e:  # 503 / 429 fréquents sur l'offre gratuite : on alterne et on patiente
                last, echecs = e, echecs + 1
        # Texte (pas la voix) : le relais Cloudflare prend la suite si Gemini est saturé
        is_text = "AUDIO" not in body.get("generationConfig", {}).get("responseModalities", [])
        if is_text and os.environ.get("MAKE_HOOK_URL"):
            try:
                d = relais_ia(body)
                _note_modele(etape, "relais Cloudflare (Gemini saturé)", echecs)
                return d
            except Exception as e:
                last, echecs = e, echecs + 1
        time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"Gemini indisponible : {last}")


def analyse(caption, slides, maj="", actu=False):
    prompt = PROMPT.replace("{N}", str(len(slides)))
    if maj:  # actualisation de dernière minute (cours en direct) : seule exception à la règle des chiffres des slides
        prompt = prompt.replace("LÉGENDE :", "MISE À JOUR PRIORITAIRE, qui l'emporte sur les slides : " + maj + "\n\nLÉGENDE :")
    parts = [{"text": prompt + caption}]
    for p in slides:
        data = Path(p).read_bytes()
        parts.append({"inlineData": {"mimeType": "image/png" if data[:4] == b"\x89PNG" else "image/jpeg",
                                     "data": base64.b64encode(data).decode()}})
    d = first_ok(TEXT_MODELS, {"contents": [{"parts": parts}],
                               "generationConfig": {"responseMimeType": "application/json",
                                                    "responseJsonSchema": SCHEMA}})
    txt = "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"] if not p.get("thought"))
    out = json.loads(txt)
    sc, n = [x for x in out["scenes"] if x.get("phrase", "").strip()], len(slides)
    if len(sc) > n:  # excédent regroupé sur l'avant-dernière scène
        sc[n - 2]["phrase"] = " ".join(x["phrase"] for x in sc[n - 2:-1])
        sc = sc[:n - 1] + [sc[-1]]
    while len(sc) < n:
        sc.insert(-1, dict(sc[-2]))
    out["scenes"] = sc
    unite = _unite
    _chiffres_couverture(sc, actu)
    norm = lambda c: re.sub(r"\s+", "", (c or "")).lower()
    RUBRIQUES = {"BOURSE", "MARCHÉS", "MARCHES", "MACRO", "TECH", "ENTREPRISES", "ÉCONOMIE", "ECONOMIE", "FINANCE", "FINANCES",
                 "ACTUALITÉ", "INDUSTRIE", "BANQUES", "SOCIÉTÉ", "ACTION", "VALORISATION"}
    if actu:
        # Une fourchette de la source (« 76-92 ₪ », « entre 76 et 92 ₪ ») n'est jamais un avant → après (reel Dan, 22/12/2026)
        if sc[0].get("avant") and _fourchette(caption, sc[0]["avant"], sc[0].get("chiffre")):
            print(f"avant/après retiré : {sc[0]['avant']} et {sc[0]['chiffre']} forment une fourchette dans la source", file=sys.stderr)
            sc[0]["avant"] = ""
        # Le nom de la société ou de la personne est visible sur la couverture
        ent = out.get("entite") or {}
        nom = (ent.get("nom") or "").strip()
        if nom and ent.get("type") in ("entreprise", "personne", "institution"):
            if sc[0].get("kicker", "").strip().upper() in RUBRIQUES or nom.split()[0].lower() not in sc[0].get("titre", "").lower():
                sc[0]["kicker"] = nom.upper()
    if actu:  # actualité : on retire les scènes sans fait concret et les doublons de l'accroche, 3 faits au plus
        accroche = {norm(sc[0].get("chiffre")), norm(sc[0].get("avant"))} - {""}
        doublon = lambda k: bool(sc[k].get("chiffre")) and norm(sc[k].get("chiffre")) in accroche
        garde = lambda k: (sc[k].get("garder") or "oui").strip().lower() != "non"
        ks = [k for k in range(1, len(sc) - 1) if not doublon(k)]
        # Priorité : faits chiffrés, puis faits concrets sans chiffre, puis le reste ; au moins FAITS_MIN éléments
        # de la news quand les slides en ont (un reel de 10 s avec 2 faits était trop maigre), au plus FAITS_MAX
        rang = lambda k: (not garde(k), not sc[k].get("chiffre"))
        faits = sorted(ks, key=rang)
        n_ok = sum(1 for k in faits if garde(k))
        faits = sorted(faits[:max(min(n_ok, FAITS_MAX), min(FAITS_MIN, len(faits)))])  # ordre des slides conservé
        out["retire"] = [k for k in range(1, len(sc) - 1) if k not in faits]
        sc = out["scenes"] = [s for k, s in enumerate(sc) if k not in out["retire"]]
    elif len(sc) > 4 and sc[0].get("chiffre"):  # une scène qui répète le chiffre de l'accroche est retirée (reel plus court)
        out["retire"] = [k for k in range(1, len(sc) - 1) if norm(sc[k].get("chiffre")) == norm(sc[0]["chiffre"])][:1]
        sc = out["scenes"] = [s for k, s in enumerate(sc) if k not in out["retire"]]
    if actu and len(sc) > 2:  # la couverture affiche le chiffre de l'accroche validée (1re ligne de la légende)
        chif = lambda c: re.sub(r"\D", "", c or "")
        tete = re.sub(r"[\s  .]", "", caption.strip().split("\n")[0])
        if sc[0].get("chiffre") and not sc[0].get("avant") and chif(sc[0]["chiffre"]) not in re.sub(r"\D", "", tete):
            nums = re.findall(r"\d+(?:,\d+)?", tete)  # nombres de l'accroche, espaces retirés (« 50000 », « 2,5 »)
            k = next((k for k in range(1, len(sc) - 1) if len(chif(sc[k].get("chiffre"))) >= 2  # jamais un « 5 » isolé
                      and chif(sc[k]["chiffre"]) in {chif(x) for x in nums}), None)
            if k is not None:  # échange des deux scènes (chiffre, titre, texte, voix : jamais un chiffre sans son sens)
                for f in ("chiffre", "tendance", "titre", "texte", "phrase"):
                    sc[0][f], sc[k][f] = sc[k].get(f, ""), sc[0].get(f, "")
                if sc[0].get("avant") and unite(sc[0]["avant"]) != unite(sc[0]["chiffre"]):
                    sc[0]["avant"] = ""
    if not sc[0].get("chiffre"):
        sc[0]["avant"] = ""
    ent = out.get("entite") or {}
    nom = (ent.get("nom") or "").strip() if actu and ent.get("type") in ("entreprise", "personne", "institution") else ""
    shorten(sc, relire=actu, nom=nom)
    if NOMMER_COUVERTURE and nom and sc[0].get("titre") and not _cite(nom, sc[0]["titre"]):  # secours : le nom en tête du titre
        t = sc[0]["titre"]
        sc[0]["titre"] = f"{nom} : {t[0].lower()}{t[1:]}"
    # Relecture par le modèle le plus fiable pour toutes les séries : les portraits n'en avaient pas, et le reel
    # Waldman (23/12/2026) affichait « Eyal Waldman perçoit 6,9 Md$ », le prix payé par Nvidia pour Mellanox
    verifier(sc, caption, nom)
    out["alertes"] = controler(sc, caption, nom)
    if actu and sc and sc[0].get("avant") and sc[0].get("chiffre") and _duel_actif():
        duel_couverture(sc[0], caption)
    return out


# Obligation de nommer la société ou la personne dans le titre et la voix de la couverture (réécriture par l'IA, puis
# « Nom : … » en secours). Inactive de fait depuis des semaines (_cite répondait toujours oui, voir _mots) : les
# couvertures récentes décrivent souvent un acteur peu connu sans le nommer (Esh, Histadrut), comme demandé pour Esh
# le 21/12, et le sur-titre affiche déjà le nom. La réactiver serait un changement éditorial : à décider avec l'utilisateur.
NOMMER_COUVERTURE = False


def _nom_perdu(nom, avant, apres):
    """Une réécriture de la couverture retire-t-elle un nom qui y était ? (seul cas refusé quand NOMMER_COUVERTURE est faux)"""
    if not nom:
        return False
    if NOMMER_COUVERTURE:
        return not (_cite(nom, apres.get("titre")) and _cite(nom, apres.get("phrase")))
    return any(_cite(nom, avant.get(k)) and not _cite(nom, apres.get(k)) for k in ("titre", "phrase"))


def _cite(nom, texte):
    """Le texte nomme-t-il la société ou la personne (au moins le premier mot significatif de son nom) ?"""
    mots = [m for m in _mots(nom) if len(m) > 1] or _mots(nom)
    return bool(mots) and mots[0] in _mots(texte)


LIMITS = {"titre": 50, "texte": 85, "kicker": 22}


def shorten(scenes, relire=False, nom=""):
    """À l'écran, il faut des textes courts : tout champ trop long est réécrit plus court par Gemini.
    relire=True (actualité) : chaque titre est aussi relu, et réécrit en phrase complète s'il n'en est pas une.
    nom : la société ou la personne du sujet, que le titre et la phrase de la couverture doivent nommer."""
    todo = [{"i": i, "champ": k, "max": m, "texte": s[k]} for i, s in enumerate(scenes)
            for k, m in LIMITS.items()
            if len(s.get(k, "")) > m or (relire and k == "titre" and s.get(k) and i < len(scenes) - 1)]
    if NOMMER_COUVERTURE and nom and scenes:  # la couverture nomme le sujet : sans le nom, le spectateur ne sait pas de qui on parle
        for k, m in (("titre", LIMITS["titre"]), ("phrase", 70)):
            if scenes[0].get(k) and not _cite(nom, scenes[0][k]):
                todo = [t for t in todo if not (t["i"] == 0 and t["champ"] == k)]
                todo.append({"i": 0, "champ": k, "max": m, "texte": scenes[0][k], "doit_nommer": nom})
    gros = [c for c in (scenes[0].get("avant"), scenes[0].get("chiffre")) if c] if scenes else []
    for t in todo:  # le titre de couverture ne répète pas les nombres affichés en grand au-dessus
        if t["i"] == 0 and t["champ"] == "titre" and gros:
            t["sans_nombres"] = gros
    if not todo:
        return _clean(scenes)
    body ={"contents": [{"parts": [{"text": (
        "Tu relis les textes à l'écran d'un reel d'information économique. Pour chaque élément, `texte` doit tenir "
        "sous sa longueur maximale en caractères (champ `max`). Un `titre` doit être une PHRASE COMPLÈTE, avec un sujet "
        "et un verbe conjugué (« El Al relève le prix de ses billets », « L'action tombe à 41 ₪ ») : un groupe "
        "nominal ou une étiquette (« Hausse des tarifs aériens », « Résultats en baisse ») est "
        "réécrit en phrase. Un texte déjà correct est renvoyé tel quel. En français, sans changer ni inventer aucun fait "
        "ni aucun chiffre, sans changer qui fait quoi (qui gagne, qui perd, qui paie). Nombres en chiffres, sauf dans "
        "une `phrase` (voix off), où ils restent en toutes lettres ; une `phrase` garde TOUS ses nombres et reste "
        "courte (9 mots si possible, 12 au plus). Quand un élément a un champ `doit_nommer`, le texte "
        "réécrit contient ce nom tel quel, comme sujet ou complément naturel de la phrase (pour « Teva » : « Les ventes "
        "reculent de 4 % » devient « Les ventes de Teva reculent de 4 % »), toujours sans changer qui fait quoi. Quand un élément a un champ `sans_nombres`, ces nombres s'affichent "
        "déjà en grand : le texte réécrit ne les contient pas, il dit ce qu'ils signifient (« L'abonnement "
        "augmente de moitié » plutôt que « L'abonnement passe à 45 ₪ »). "
        "Réponds avec la même liste, où `texte` est corrigé.\n" + json.dumps(todo, ensure_ascii=False))}]}],
        "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": {
            "type": "array", "items": {"type": "object", "required": ["i", "champ", "texte"], "properties": {
                "i": {"type": "integer"}, "champ": {"type": "string"}, "texte": {"type": "string"}}}}}}
    try:
        d = first_ok(TEXT_MODELS, body)
        txt = "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"] if not p.get("thought"))
        for r in json.loads(txt):
            if 0 <= r["i"] < len(scenes) and (r["champ"] in LIMITS or (r["champ"] == "phrase" and nom and r["i"] == 0)):
                _remplace(scenes[r["i"]], r["champ"], r["texte"])
    except Exception as e:
        print("raccourci", e, file=sys.stderr)
    _clean(scenes)


NOMBRES_DITS = r"\d+|zéro|un|une|deux|trois|quatre|cinq|six|sept|huit|neuf|dix|onze|douze|treize|quatorze|quinze|seize|vingt|trente|quarante|cinquante|soixante|cent|cents|mille|million|millions|milliard|milliards|virgule|moitié|tiers|quart"


def _nombres(t):
    return set(re.findall(rf"\b(?:{NOMBRES_DITS})\b", (t or "").lower()))


def _remplace(s, champ, neuf, garde_nombres=True):
    """Une réécriture n'est retenue que si elle ne perd aucun nombre de la voix off et n'est pas vide."""
    neuf = (neuf or "").strip()
    if not neuf:
        return
    if garde_nombres and champ == "phrase" and not _nombres(s.get("phrase")) <= _nombres(neuf):
        print("relecture écartée (nombre perdu) :", neuf, file=sys.stderr)
        return
    s[champ] = neuf


# ---------- Lecture des nombres (contrôle du 23/12/2026) ----------
# Un nombre écrit en chiffres : groupes de milliers séparés par une espace ou un point, décimale après une virgule
# collée (« 84 580 », « 6,7 ») ; « 2027, 84 580 » donne bien deux nombres.
_CHIF = r"\d+(?:[ \u00a0\u202f.]\d{3})*(?:,\d+)?"


def _chif_set(t):
    """Nombres écrits en chiffres d'un texte, séparateurs de milliers retirés (« 84 580 » → « 84580 »)."""
    return {re.sub(r"[ \u00a0\u202f.]", "", x) for x in re.findall(_CHIF, t or "")} - {""}


_UNITES = {"zéro": 0, "zero": 0, "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6, "sept": 7,
           "huit": 8, "neuf": 9, "dix": 10, "onze": 11, "douze": 12, "treize": 13, "quatorze": 14, "quinze": 15,
           "seize": 16, "vingt": 20, "vingts": 20, "trente": 30, "quarante": 40, "cinquante": 50, "soixante": 60}
_ORDINAUX = {"deuxième": 2, "troisième": 3, "quatrième": 4, "cinquième": 5, "sixième": 6, "septième": 7, "huitième": 8,
             "neuvième": 9, "dixième": 10, "onzième": 11, "douzième": 12, "treizième": 13, "quatorzième": 14,
             "quinzième": 15, "seizième": 16, "vingtième": 20, "trentième": 30, "quarantième": 40, "cinquantième": 50,
             "soixantième": 60, "centième": 100}
_ECHELLES = {"mille": 1e3, "million": 1e6, "millions": 1e6, "milliard": 1e9, "milliards": 1e9}
# Après un petit nombre (moins de 10), ces mots en font une mesure (« six mois ») ; sinon c'est un simple
# déterminant (« les deux banques »), qui ne se compare pas au chiffre affiché
_MESURES = {"mois", "an", "ans", "année", "années", "jour", "jours", "semaine", "semaines", "heure", "heures", "point",
            "points", "fois", "shekel", "shekels", "dollar", "dollars", "euro", "euros", "mètres", "kilomètres",
            "tonnes", "litres", "trimestre", "trimestres", "place", "rang", "étoiles"}
_MONNAIES = {"shekel": "₪", "shekels": "₪", "dollar": "$", "dollars": "$", "euro": "€", "euros": "€"}
_MOT = re.compile(r"[a-zà-öø-ÿœ]+|" + _CHIF + r"|%", re.I)


def _mot(w):
    return w.lower().replace("ieme", "ième")  # « sixieme » (texte sans accents d'un modèle faible)


def _est_nombre(w):
    w = _mot(w)
    return w in _UNITES or w in ("cent", "cents") or w in _ECHELLES or w in _ORDINAUX


def _valeur(mots):
    """Valeur d'une suite de mots-nombres et sa mantisse avant l'échelle : « quatre vingt seize » → (96, 96),
    « six virgule neuf milliards » → (6,9e9, 6,9), « mille neuf cent quatre vingt neuf » → (1989, 1989)."""
    grand, total, cur, ech, k = 0.0, 0.0, 0.0, None, 0
    while k < len(mots):
        w = _mot(mots[k])
        if w == "virgule":
            dec, k = [], k + 1
            while k < len(mots) and _mot(mots[k]) not in _ECHELLES and mots[k] not in ("et", "virgule"):
                dec.append(_mot(mots[k]))
                k += 1
            if dec and all(_UNITES.get(x, 99) < 10 for x in dec):  # « zéro cinq » → ,05
                chiffres = "".join(str(_UNITES[x]) for x in dec)
            else:
                chiffres = str(int(_valeur(dec)[0])) if dec else ""
            if chiffres:
                cur += float("0." + chiffres)
            continue
        if w in ("million", "millions", "milliard", "milliards"):
            grand += ((total + cur) or 1) * _ECHELLES[w]
            ech = ech or _ECHELLES[w]
            total = cur = 0.0
        elif w == "mille":
            total += (cur or 1) * 1000
            cur = 0.0
        elif w in ("cent", "cents", "centième"):
            cur = (cur or 1) * 100
        elif w in ("vingt", "vingts", "vingtième") and int(cur) % 100 == 4:  # quatre-vingt(s)
            cur += 76
        elif w in _UNITES:
            cur += _UNITES[w]
        elif w in _ORDINAUX:
            cur += _ORDINAUX[w]
        elif w in ("demi", "demie"):
            cur += 0.5 if not grand else 0
            grand += 0.5 * (ech or 0)
        k += 1
    val = grand + total + cur
    return val, (val / ech if ech else val)


def _nombres_parles(t):
    """Nombres d'un texte, dits en toutes lettres ou écrits en chiffres. Chacun : v (valeur), m (mantisse avant
    l'échelle : 6,9 pour « six virgule neuf milliards »), txt (extrait) et compte. compte est faux pour une année,
    pour « un », « une » ou « neuf » isolés (article, adjectif) et pour un petit nombre sans unité de mesure
    (« les deux banques ») : ceux-là ne se comparent pas au chiffre affiché."""
    t = t or ""
    j = [(m.group(0), m.start(), m.end()) for m in _MOT.finditer(t)]
    out, i = [], 0
    while i < len(j):
        w = _mot(j[i][0])
        if w[0].isdigit():
            v = float(re.sub(r"[ \u00a0\u202f.]", "", w).replace(",", "."))
            k, m_ = i + 1, v
            if k < len(j) and _mot(j[k][0]) in _ECHELLES:
                v, k = v * _ECHELLES[_mot(j[k][0])], k + 1
            mots, debut = [w], i
        elif _est_nombre(w):
            k, mots, debut = i, [], i
            while k < len(j):
                x = _mot(j[k][0])
                if _est_nombre(x):
                    mots.append(x)
                elif x in ("et", "virgule") and mots and k + 1 < len(j) and (
                        _est_nombre(j[k + 1][0]) or _mot(j[k + 1][0]) in ("demi", "demie")):
                    mots.append(x)
                elif x in ("demi", "demie") and mots and mots[-1] == "et":
                    mots.append(x)
                else:
                    break
                k += 1
            v, m_ = _valeur(mots)
        else:
            i += 1
            continue
        suite = _mot(j[k][0]) if k < len(j) else ""
        suite2 = _mot(j[k + 1][0]) if k + 1 < len(j) else ""
        fin = j[k - 1][2]
        pourcent = suite == "%" or (suite == "pour" and suite2 == "cent")
        if pourcent:
            fin, k = j[k + (0 if suite == "%" else 1)][2], k + (1 if suite == "%" else 2)
        elif suite in _MONNAIES and k + 1 < len(j) and _est_nombre(j[k + 1][0]) and not any(x in _ECHELLES for x in mots):
            # « trois shekels quarante » : 3,40 ₪
            k2, cts = k + 1, []
            while k2 < len(j) and _est_nombre(j[k2][0]) and _mot(j[k2][0]) not in _ECHELLES:
                cts.append(_mot(j[k2][0]))
                k2 += 1
            c_ = _valeur(cts)[0]
            if 0 < c_ < 100:
                v = m_ = v + c_ / 100
                fin, k = j[k2 - 1][2], k2
        noyau = [x for x in mots if x not in ("et", "virgule", "demi", "demie")]
        mesure = pourcent or suite in _MESURES or (suite in ("de", "d") and suite2 in _MONNAIES) or "virgule" in mots \
            or any(_mot(x) in ("million", "millions", "milliard", "milliards") for x in mots) or (w[0].isdigit() and "," in w)
        ordinal = any(_mot(x) in _ORDINAUX for x in mots)
        annee = v == int(v) and 1900 <= v <= 2100 and not mesure
        compte = not (annee or (len(noyau) == 1 and noyau[0] in ("un", "une", "neuf") and not pourcent)
                      or (v < 10 and not mesure and not ordinal))
        out.append({"v": v, "m": m_, "txt": t[j[debut][1]:fin], "compte": compte})
        i = max(k, i + 1)
    return out


def _affiches(*textes):
    """Valeurs des nombres affichés (« 6,9 Md$ » → 6,9 et 6,9e9 ; « 3e → 6e » → 3 et 6 ; « 1er juillet 2027 » → 1 et 2027)."""
    vals = set()
    for c in textes:
        for m in re.finditer("(" + _CHIF + r")\s*(Mds?|M|k|milliards?|millions?|mille)?", c or ""):
            v = float(re.sub(r"[ \u00a0\u202f.]", "", m.group(1)).replace(",", "."))
            vals.add(v)
            e = m.group(2) or ""
            if e:
                vals.add(v * (1e9 if e.startswith(("Md", "milliard")) else 1e6 if e.startswith(("M", "million")) else 1e3))
    return vals


def _dans(n, vals):
    return any(abs(x - y) <= 1e-6 * max(1.0, abs(y)) for x in (n["v"], n["m"]) for y in vals)


def _fmt_nombre(x):
    if abs(x - round(x)) < 1e-9:
        return f"{int(round(x)):,}".replace(",", " ")
    return f"{x:.6f}".rstrip("0").rstrip(".").replace(".", ",")


def _en_chiffres(t):
    """Nombres écrits en lettres à l'écran remis en chiffres, comme le veut la charte (« soixante-dix pour cent » →
    « 70 % », « dix milliards de shekels » → « 10 Md₪ », « deux cents ingénieurs » → « 200 ingénieurs »). Seules les
    formes sans ambiguïté changent : plusieurs mots-nombres, ou un mot suivi d'une échelle ou de « pour cent » ;
    jamais « un », « neuf » ni un ordinal (« sixième » reste en lettres)."""
    if not t:
        return t
    j = [(m.group(0), m.start(), m.end()) for m in _MOT.finditer(t)]
    morceaux, pos, i = [], 0, 0
    while i < len(j):
        if not _est_nombre(j[i][0]) or _mot(j[i][0]) in _ORDINAUX:
            i += 1
            continue
        k, mots = i, []
        while k < len(j):
            x = _mot(j[k][0])
            if _est_nombre(x) and x not in _ORDINAUX:
                mots.append(x)
            elif x in ("et", "virgule") and mots and k + 1 < len(j) and _est_nombre(j[k + 1][0]):
                mots.append(x)
            else:
                break
            k += 1
        debut, fin = j[i][1], j[k - 1][2]
        suite = _mot(j[k][0]) if k < len(j) else ""
        suite2 = _mot(j[k + 1][0]) if k + 1 < len(j) else ""
        noyau = [x for x in mots if x not in ("et", "virgule")]
        ech = [x for x in mots if x in ("million", "millions", "milliard", "milliards")]
        pourcent = suite == "pour" and suite2 == "cent"
        if (re.search(r"[^\s\-a-zà-öø-ÿœ]", t[debut:fin], re.I) or (len(noyau) < 2 and not pourcent)
                or (len(noyau) == 1 and noyau[0] in ("un", "une", "neuf"))):
            i = k
            continue
        v, m_ = _valeur(mots)
        if pourcent:
            neuf, fin = _fmt_nombre(v) + " %", j[k + 1][2]
        elif ech and suite in ("de", "d") and suite2 in _MONNAIES:
            neuf, fin = _fmt_nombre(m_) + (" Md" if ech[0].startswith("milliard") else " M") + _MONNAIES[suite2], j[k + 1][2]
        elif ech:  # « 10 milliards d'actifs » : l'échelle reste en toutes lettres
            neuf = _fmt_nombre(m_) + " " + t[j[k - 1][1]:fin] if mots[-1] in ech else _fmt_nombre(v)
        elif suite in _MONNAIES:
            neuf, fin = _fmt_nombre(v) + " " + _MONNAIES[suite], j[k][2]
        else:
            neuf = _fmt_nombre(v)
        morceaux += [t[pos:debut], neuf]
        pos = fin
        i = max(k, i + 1)
        while i < len(j) and j[i][1] < pos:
            i += 1
    return "".join(morceaux) + t[pos:]


# Mots que l'on trouve sans leurs accents dans les textes d'un modèle faible (reel The Economist, 22/12/2026 :
# « Israel glisse a la sixieme place »). Corrigés seulement dans un texte qui n'a AUCUNE lettre accentuée, et
# seulement quand la forme sans accent n'existe pas en français (« marche », « a », « ou » ne sont pas touchés).
def _sans_accents(t):
    return unicodedata.normalize("NFD", t or "").encode("ascii", "ignore").decode()


_ACCENTS = {_sans_accents(w).lower(): w for w in """
    économie économies économique économiques actualité actualités Israël intérieur extérieur deuxième troisième
    quatrième cinquième sixième septième huitième neuvième dixième première dernière premières dernières année années
    société sociétés électricité sécurité santé activité activités rentabilité liquidité productivité majorité
    déficit déficits bénéfice bénéfices résultat résultats crédit crédits dépense dépenses réforme réformes prévision
    prévisions prévu prévue prévus prévues déjà après très région régions réseau réseaux récession intérêt intérêts
    opérateur opérateurs opération opérations négociation négociations développement ministère créanciers employés
    salariés début décision décisions départ téléphonie télévision énergie stratégie système problème modèle
    numéro catégorie épargne Jérusalem Haïfa Néguev chômage contrôle février décembre août été étude études étranger
    étrangers étrangère étrangères également général générale généraux immédiatement numérique spécialistes
    spécial spéciale près désormais être même mêmes règle règles""".split()}


def _accents(t):
    if not t or re.search(r"[À-ÿ]", t) or len(t.split()) < 3:
        return t
    def rep(m):
        w = m.group(0)
        if w.lower() == "israel" and (re.match(r"\s+[A-Z]", t[m.end():]) or re.search(r"\bof\s+$", t[:m.start()])):
            return w  # « Bank of Israel », « Israel Discount Bank »
        a = _ACCENTS.get(w.lower())
        if not a:
            return w
        return a if a[0].isupper() else (a[0].upper() + a[1:] if w[0].isupper() else a)
    t = re.sub(r"[A-Za-z]+", rep, t)
    return re.sub(r"\bEtats-Unis\b", "États-Unis", re.sub(r"\betats-unis\b", "États-Unis", t, flags=re.I))


VERIF_TEXTES = {"type": "object", "required": ["scenes"], "properties": {"scenes": {"type": "array", "items": {
    "type": "object", "required": ["i", "titre", "texte", "phrase"], "properties": {
        "i": {"type": "integer"}, "titre": {"type": "string"}, "texte": {"type": "string"}, "phrase": {"type": "string"}}}}}}


def verifier(scenes, caption, nom=""):
    """Dernière relecture, par le modèle le plus fiable : chaque scène est réécrite d'un bloc (titre, texte, voix)
    autour de son chiffre affiché, qui ne bouge pas, puis contrôlée contre la légende. Une scène dont la réécriture
    contient un nombre absent de la source, ou une couverture qui ne nomme plus le sujet, garde sa version d'origine."""
    sc = [{"i": i, "kicker": s.get("kicker", ""), "chiffre_affiche": s.get("chiffre", ""), "titre": s.get("titre", ""),
           "texte": s.get("texte", ""), "phrase": s.get("phrase", "")} for i, s in enumerate(scenes[:-1])]
    if not sc:
        return
    prompt = (
        "Tu es secrétaire de rédaction d'un média d'information économique en français. Voici la légende source d'un "
        "article, puis les scènes d'un reel tiré de cet article. Chaque scène affiche en grand son `chiffre_affiche` "
        "(qui ne change pas), avec un `titre` (phrase complète, sujet et verbe conjugué, 55 caractères au plus), un "
        "`texte` secondaire (85 caractères au plus, un fait de plus, ou \"\") et une `phrase` de voix off (6 à 12 mots, "
        "nombres en toutes lettres).\n"
        "Renvoie TOUTES les scènes, chacune réécrite si nécessaire pour être EXACTE et COHÉRENTE :\n"
        "- Le titre dit ce que représente le chiffre affiché de SA scène, selon la source (une somme réclamée n'est pas "
        "une amende, une prévision n'est pas un résultat). Si la scène n'a pas de chiffre, le titre énonce son fait.\n"
        "- La phrase dit la même information que le titre ; elle peut dire le chiffre affiché, jamais un autre nombre "
        "attribué à autre chose.\n"
        "- Aucun fait, nombre, qualificatif ou jugement absent de la source. Qui fait quoi, qui gagne, qui perd, qui "
        "paie : exactement comme dans la source.\n"
        "- Les rôles (fondateur, PDG, actionnaire, investisseur, acheteur) et l'état d'avancement (négociation, accord signé, "
        "levée en cours ou réalisée) sont exactement ceux de la source : un investisseur n'est pas un fondateur, une "
        "négociation n'est pas une vente conclue.\n"
        "- Ton neutre de journal, pas de question, pas de tutoiement. Français correct (apostrophes, accords).\n"
        "- Pas deux scènes qui disent la même chose.\n"
        + (f"- Scène 0 (couverture) : le titre ET la phrase nomment « {nom} » ; le titre ne répète pas le chiffre "
           "affiché, il en donne le sens ; la phrase commence directement par le fait.\n" if nom else
           "- Scène 0 (couverture) : le titre ne répète pas le chiffre affiché, il en donne le sens.\n")
        + "- La scène 0 dit le fait de l'ACCROCHE VALIDÉE par la rédaction (ci-dessous) : son titre en donne le sens "
        "(ce que représente le chiffre affiché), sa phrase le dit avec le chiffre en toutes lettres.\n"
        "- Scène 0 : le titre se comprend seul ; corrige tout renvoi vague au chiffre (« ce montant », « ce prix », "
        "« autant de », « des sommets », « en trombe ») en disant ce que le chiffre ou le contraste signifie, sans fait absent de la source.\n"
        "- Un `texte` ne contient QUE des faits écrits dans la source ; à défaut, \"\" (jamais de contexte ajouté, "
        "comme « contexte mitigé pour le secteur »).\n"
        "- Le dernier fait d'un article (bilan, tendance) reste une phrase factuelle tirée de la source, sans formule "
        "ajoutée (« tolérance zéro », « coup dur », « signal fort » sont interdits s'ils ne sont pas dans la source).\n"
        "Une scène déjà juste est renvoyée telle quelle.\n\nACCROCHE VALIDÉE :\n" + caption.strip().split("\n")[0][:300]
        + "\n\nSOURCE :\n" + caption[:2500]
        + "\n\nSCÈNES :\n" + json.dumps(sc, ensure_ascii=False))
    try:
        d = first_ok(RANK_MODELS, {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {
            "responseMimeType": "application/json", "responseJsonSchema": VERIF_TEXTES}})
        out = json.loads("".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"] if not p.get("thought")))
    except Exception as e:
        print("vérification des textes impossible :", e, file=sys.stderr)
        return
    chif = _chif_set
    permis = chif(caption) | {c for s in scenes for c in chif(s.get("chiffre"))}
    for r in out.get("scenes", []):
        i = r.get("i")
        if not (isinstance(i, int) and 0 <= i < len(scenes) - 1) or not (r.get("titre") or "").strip():
            continue
        neuf = {k: (r.get(k) or "").strip() for k in ("titre", "texte", "phrase")}
        if not neuf["phrase"]:
            neuf["phrase"] = scenes[i].get("phrase", "")
        intrus = (chif(neuf["titre"]) | chif(neuf["texte"])) - permis
        if intrus:
            print(f"vérification : scène {i} écartée (nombres absents de la source : {intrus})", file=sys.stderr)
            continue
        if i == 0 and _nom_perdu(nom, scenes[0], neuf):
            print("vérification : couverture écartée (le nom n'y est plus)", file=sys.stderr)
            continue
        if len(neuf["titre"]) > LIMITS["titre"] + 10:
            continue
        avant = {k: scenes[i].get(k, "") for k in neuf}
        scenes[i].update(neuf)
        if avant != neuf:
            print(f"vérification : scène {i} réécrite : {neuf['titre']} | {neuf['phrase']}", file=sys.stderr)
    _clean(scenes)


def shekel_avant(t):
    """« NIS 200 M », « NIS 600 million » → « 200 M₪ », « 600 M₪ » (sigle avant le nombre, vu dans les deals du 28/12/2026)."""
    def rep(m):
        u = (m[2] or "").lower()
        return m[1] + (" Md₪" if u.startswith(("md", "milliard", "billion")) else " M₪" if u else " ₪")
    return re.sub(r"\b(?:NIS|ILS)\s*(\d+(?:[.,\s]\d+)*)(?:\s*(milliards?|billions?|millions?|Mds?|M)\b)?", rep, t or "")


def _clean(scenes):
    for s in scenes:  # garde-fou : un texte secondaire encore trop long, ou qui répète le chiffre, est retiré
        for k in ("chiffre", "titre", "texte", "kicker"):  # le shekel s'écrit ₪ à l'écran, jamais NIS
            if s.get(k):
                s[k] = shekel_avant(s[k])
                s[k] = re.sub(r"(\d|Md|M|k)\s*(?:NIS|ILS)\b", r"\1₪", s[k]).replace(" NIS", " shekels")
                s[k] = re.sub(r"(\d)\s*Mds?\s*₪", r"\1 Md₪", s[k])
        if s.get("phrase"):  # coquilles vues dans la voix off (« sjekels »)
            s["phrase"] = re.sub(r"\b[sc]h?j?e[kq]u?el(s?)\b", r"shekel\1", s["phrase"], flags=re.I)
        t = s.get("texte", "")
        if len(t) > LIMITS["texte"] + 25 or len(_norm(t)) <= 3 or _norm(t) == _norm(s.get("chiffre", "")):
            s["texte"] = ""


# ---------- Contrôle des nombres, sans IA (ajouté le 23/12/2026) ----------
# Erreurs passées entre les mailles le 22-23/12 : « six pour cent » dit sur un 6,7 % affiché (The Economist),
# « six mois » sur « 1er juillet 2027 » (stationnement), un titre sur 84 580 logements sous un −0,7 % et une voix
# sur les 10 Md₪ de Sigma sous « 688 ₪ » (appartements), des nombres en lettres à l'écran (HOT). Ce contrôle les
# repère, fait corriger les scènes fautives une fois par le modèle le plus fiable, et signale sur Telegram ce qui reste.
FIN_PHRASE = "Suivez Bizhakesef pour l'actualité économique d'Israël."


def _defauts(s, i, source):
    """Défauts mécaniques d'une scène (hors scène de fin), chacun (type, message pour Telegram)."""
    d, c = [], (s.get("chiffre") or "").strip()
    aff = _affiches(c, s.get("avant"))
    ecran = aff | _affiches(s.get("titre"), s.get("texte"))
    # La voix peut dire la somme ou l'écart de deux nombres affichés (« dont cent » pour 20 à Gaza et 80 à Rawabi)
    hors_annees = [x for x in ecran if not (x == int(x) and 1900 <= x <= 2100)]
    ecran = ecran | {x + y for x in hors_annees for y in hors_annees if x != y} | {abs(x - y) for x in hors_annees for y in hors_annees if x != y}
    dits = [n for n in _nombres_parles(s.get("phrase")) if n["compte"]]
    if aff:
        autres = [n for n in dits if not _dans(n, ecran)]
        if autres:
            d.append(("voix", f"la voix dit « {autres[0]['txt']} », l'écran affiche {c}"))
        if i > 0:  # le titre parle d'un autre nombre, et ni lui ni la voix ne disent celui qui s'affiche en grand
            au_titre = [n for n in _nombres_parles(s.get("titre")) if n["compte"]]
            if au_titre and not any(_dans(n, aff) for n in au_titre + dits):
                d.append(("titre", f"le titre parle de {au_titre[0]['txt']}, l'écran affiche {c}"))
    else:
        inventes = [n for n in dits if not _dans(n, source | ecran)]
        if inventes:
            d.append(("source", f"la voix dit « {inventes[0]['txt']} », nombre absent de la source"))
    if re.fullmatch(r"[+\-−~≈]?\s*\d+,\d+", c):
        d.append(("unite", f"le chiffre « {c} » s'affiche sans unité"))
    return d


CORR_TEXTES = {"type": "object", "required": ["scenes"], "properties": {"scenes": {"type": "array", "items": {
    "type": "object", "required": ["i", "chiffre", "titre", "texte", "phrase"], "properties": {
        "i": {"type": "integer"}, "chiffre": {"type": "string"}, "titre": {"type": "string"},
        "texte": {"type": "string"}, "phrase": {"type": "string"}}}}}}


def _corriger(scenes, caption, nom, fautes, source):
    """Une seule demande, au modèle le plus fiable, pour les scènes fautives ; une correction n'est gardée que si
    elle passe le contrôle et n'apporte aucun nombre absent de la source."""
    sc = [{"i": i, "chiffre": scenes[i].get("chiffre", ""), "titre": scenes[i].get("titre", ""),
           "texte": scenes[i].get("texte", ""), "phrase": scenes[i].get("phrase", ""),
           "probleme": " ; ".join(m for _, m in d)} for i, d in fautes.items()]
    prompt = (
        "Tu es secrétaire de rédaction d'un média d'information économique en français. Dans chaque scène d'un reel "
        "ci-dessous, le chiffre affiché en grand (`chiffre`), le `titre` et la `phrase` de voix off ne disent pas la "
        "même chose : le défaut est décrit dans `probleme`. Corrige chaque scène d'après la SOURCE, de l'une de ces deux "
        "façons : soit le titre et la phrase disent ce que représente le chiffre affiché, selon la source ; soit, si la "
        "scène parle d'un autre fait de la source, le `chiffre` devient le nombre de ce fait, écrit comme à l'écran "
        "(« 84 580 », « 6,7 % », « 10 Md₪ »). La `phrase` dit les nombres en toutes lettres, exactement ceux de "
        "l'écran (6,7 % se dit « six virgule sept pour cent », jamais « six pour cent ») et aucun autre nombre. Aucun "
        "fait, nombre ni qualificatif absent de la source ; qui fait quoi, qui gagne, qui paie : comme dans la source. "
        "Le `titre` est une phrase complète (sujet et verbe conjugué) de 50 caractères au plus, nombres en chiffres, "
        "sans point final ; le `texte` (85 caractères au plus) apporte un fait de plus de la source sans répéter le titre "
        "ni le chiffre, ou vaut \"\" ; la `phrase` est une phrase française complète et naturelle de 6 à 12 mots, avec "
        "son complément (« Le ministère reporte la réforme au premier juillet deux mille vingt-sept »). Ton neutre de "
        "journal, français correct. "
        + (f"La scène 0 garde son chiffre, son titre et sa phrase nomment « {nom} » et son titre ne répète pas le chiffre. "
           if nom else "La scène 0 garde son chiffre et son titre ne le répète pas. ")
        + "Renvoie chaque scène, corrigée.\n\nSOURCE :\n" + caption[:2500]
        + "\n\nSCÈNES :\n" + json.dumps(sc, ensure_ascii=False))
    try:
        d = first_ok(RANK_MODELS, {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {
            "responseMimeType": "application/json", "responseJsonSchema": CORR_TEXTES}})
        out = json.loads("".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"] if not p.get("thought")))
    except Exception as e:
        print("contrôle : correction impossible :", e, file=sys.stderr)
        return
    src_chif = _chif_set(caption)
    permis = src_chif | {c for s in scenes for c in _chif_set(s.get("chiffre"))}
    for r in out.get("scenes", []):
        i = r.get("i")
        if i not in fautes:
            continue
        neuf = {k: (r.get(k) or "").strip() for k in ("chiffre", "titre", "texte", "phrase")}
        if not (neuf["titre"] and neuf["phrase"]):
            continue
        if i == 0 or not neuf["chiffre"]:  # la couverture garde le chiffre de l'accroche validée
            neuf["chiffre"] = scenes[i].get("chiffre", "")
        neuf["titre"], neuf["texte"] = _en_chiffres(neuf["titre"]).rstrip(". "), _en_chiffres(neuf["texte"])
        if _norm(neuf["texte"]) and (_norm(neuf["texte"]) in _norm(neuf["titre"]) or _norm(neuf["titre"]) in _norm(neuf["texte"])):
            neuf["texte"] = ""  # un texte qui redit le titre ne sert à rien
        essai = {**scenes[i], **neuf}
        if neuf["chiffre"] != scenes[i].get("chiffre", ""):
            essai["avant"] = ""
        pourquoi = ("chiffre absent de la source" if neuf["chiffre"] != scenes[i].get("chiffre", "")
                    and not _chif_set(neuf["chiffre"]) <= src_chif else
                    "nombre absent de la source" if (_chif_set(neuf["titre"]) | _chif_set(neuf["texte"])) - permis
                    - _chif_set(neuf["chiffre"]) else
                    "le nom n'y est plus" if i == 0 and _nom_perdu(nom, scenes[0], neuf) else
                    "titre trop long" if len(neuf["titre"]) > LIMITS["titre"] + 10 else
                    "défaut toujours là" if any(t in ("voix", "titre", "source") for t, _ in _defauts(essai, i, source)) else "")
        if pourquoi:
            print(f"contrôle : correction de la scène {i} écartée ({pourquoi}) : {neuf}", file=sys.stderr)
            continue
        scenes[i].update(essai)
        print(f"contrôle : scène {i} corrigée : {neuf['chiffre']} | {neuf['titre']} | {neuf['phrase']}", file=sys.stderr)


def controler(scenes, caption, nom="", corriger=True):
    """Dernier garde-fou, sans IA : nombres en lettres à l'écran remis en chiffres, accents rétablis dans un texte qui
    n'en a aucun, phrase de fin exacte, puis contrôle des nombres scène par scène. corriger=False (plan repris pour une
    retouche) : rien n'est réécrit par l'IA. Renvoie les alertes restantes, une ligne par scène, pour Telegram."""
    if len(scenes) < 2:
        return []
    if _sans_accents(scenes[-1].get("phrase", "")).lower().strip(" .") == _sans_accents(FIN_PHRASE).lower().strip(" ."):
        scenes[-1]["phrase"] = FIN_PHRASE
    for s in scenes[:-1]:
        for k in ("titre", "texte"):
            if s.get(k):
                s[k] = _en_chiffres(s[k])
        for k in ("titre", "texte", "phrase"):
            if s.get(k):
                s[k] = _accents(s[k])
    source = _affiches(caption)
    fautes = {i: d for i, s in enumerate(scenes[:-1]) if (d := _defauts(s, i, source))}
    a_corriger = {i: d for i, d in fautes.items() if any(t in ("voix", "titre", "source") for t, _ in d)}
    if a_corriger and corriger:
        _corriger(scenes, caption, nom, a_corriger, source)
        fautes = {i: d for i, s in enumerate(scenes[:-1]) if (d := _defauts(s, i, source))}
    alertes = [f"scène {i + 1} : " + " ; ".join(m for _, m in d) for i, d in fautes.items()]
    for a in alertes:
        print("contrôle :", a, file=sys.stderr)
    return alertes


# ---------- Template DUEL (préparé le 22/12/2026, actif à partir du 31/12/2026) ----------
DUEL_DEBUT = "2026-12-31"  # après le bilan du test des trials (30/12) : un changement éditorial à la fois


def _duel_actif():
    from datetime import datetime, timezone, timedelta
    return os.environ.get("REEL_DUEL") == "1" or datetime.now(timezone(timedelta(hours=2))).strftime("%Y-%m-%d") >= DUEL_DEBUT


def _num_regex(c):
    """Nombre d'un chiffre affiché (« 1 221 », « 54 957 ₪ ») en expression qui tolère les espaces de la source."""
    m = re.search(r"\d(?:[\d.,]|[\s  ](?=\d))*", c or "")
    if not m:
        return None
    chiffres = re.sub(r"[\s  .]", "", m.group())
    return r"[\s  .]?".join(re.escape(x) for x in chiffres)


def _unite(c):
    return re.sub(r"[\d\s\u00a0\u202f.,+\-−]", "", c or "").lower()


def _nombres(t):
    """Nombres d'un texte, séparateurs de milliers retirés : « 1 200 embauches, +60 % » → {"1200", "60"}."""
    t = re.sub(r"(?<=\d)[\s\u00a0\u202f.](?=\d{3}\b)", "", t or "")
    return {x.replace(",", ".").rstrip("0").rstrip(".") if "," in x or "." in x else x for x in re.findall(r"\d+(?:[.,]\d+)?", t)}


def _couverture_cite(s0, chiffre):
    """La couverture (titre ou petit texte) parle-t-elle déjà de ce chiffre ? Sinon, l'afficher en grand au-dessus
    d'un titre qui n'en dit rien le rend incompréhensible (« +60 % » sur « Israël prépare la privatisation des trains »)."""
    n = _nombres(chiffre)
    return bool(n) and n <= _nombres(f"{s0.get('titre', '')} {s0.get('texte', '')}")


def _chiffres_couverture(sc, actu):
    """Complète le chiffre de la couverture depuis les autres scènes, mais seulement avec un chiffre dont la couverture
    parle déjà : un chiffre n'est jamais séparé de son sens (bug du reel des trains, 25/12/2026)."""
    if len(sc) <= 2:
        return
    if not sc[0].get("chiffre"):  # accroche : le chiffre le plus fort s'affiche dès la 1re seconde
        src = next((x for x in sc[1:-1] if x.get("chiffre") and _couverture_cite(sc[0], x["chiffre"])), None)
        if src:
            sc[0].update(chiffre=src["chiffre"], tendance=src.get("tendance", "neutre"))
    if not actu:
        return
    # Contraste avant → après mis sur une autre scène : il passe sur la couverture si elle en parle
    if not sc[0].get("avant"):
        k = next((k for k in range(1, len(sc) - 1) if sc[k].get("avant") and sc[k].get("chiffre")
                  and _couverture_cite(sc[0], sc[k]["chiffre"])), None)
        if k is not None:
            sc[0].update(chiffre=sc[k]["chiffre"], avant=sc[k]["avant"], tendance=sc[k].get("tendance", "neutre"))
    # Les deux nombres doivent avoir la même unité (« 205 ₪ → 41 ₪ », jamais « 205 ₪ → 1 pour 5 »)
    if sc[0].get("avant") and _unite(sc[0]["avant"]) != _unite(sc[0].get("chiffre")):
        k = next((k for k in range(1, len(sc) - 1) if _unite(sc[k].get("chiffre")) == _unite(sc[0]["avant"])
                  and _couverture_cite(sc[0], sc[k]["chiffre"])), None)
        if k is not None:
            sc[0].update(chiffre=sc[k]["chiffre"], tendance=sc[k].get("tendance", "neutre"))
        else:
            sc[0]["avant"] = ""


def _fourchette(caption, a, b):
    """Les deux nombres forment-ils une fourchette dans la source (« 76-92 ₪ », « 76 ‑ 92 », « entre 76 et 92 ») ?"""
    ra, rb = _num_regex(a), _num_regex(b)
    if not ra or not rb:
        return False
    t = caption or ""
    unite = r"(?:\s*(?:₪|%|\$|€|M₪|Md₪|M\$|Md\$|shekels?))?"
    for x, y in ((ra, rb), (rb, ra)):
        if re.search(rf"(?<![\d,]){x}{unite}\s*[-‑–—]\s*{y}(?![\d,])", t) or \
           re.search(rf"\bentre\s+{x}{unite}\s+et\s+{y}(?![\d,])", t, re.I):
            return True
    return False


DUEL_SCHEMA = {"type": "object", "required": ["compare", "label_a", "label_b", "ecart", "raison"], "properties": {
    "compare": {"type": "boolean"}, "label_a": {"type": "string"}, "label_b": {"type": "string"},
    "ecart": {"type": "string"}, "raison": {"type": "string"}}}
FOIS = {"deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6, "sept": 7, "huit": 8, "neuf": 9, "dix": 10}


def duel_couverture(s0, caption):
    """Couverture en face-à-face (reel.html, champ `duel`) quand la source oppose vraiment `avant` et `chiffre` :
    étiquettes et écart tirés de la source par le modèle le plus fiable, puis contrôlés ici (aucun nombre absent de la
    source, écart jamais calculé). Au moindre doute, pas de duel : la couverture habituelle « avant → chiffre » reste."""
    a, b = s0["avant"], s0["chiffre"]
    prompt = (
        "Tu es secrétaire de rédaction d'un média d'information économique en français. La couverture d'un reel va "
        f"afficher deux nombres face à face : A = « {a} » et B = « {b} », sous le titre « {s0.get('titre', '')} ».\n"
        "Réponds en JSON, d'après la SOURCE uniquement :\n"
        "- `compare` : true seulement si la source oppose ces deux nombres comme la MÊME grandeur à deux moments (avant et "
        "après) ou pour deux sujets qu'elle compare (le salaire moyen et celui d'un ministre). false pour une fourchette "
        "(« entre 76 et 92 ₪ », « 76-92 ₪ »), pour deux grandeurs différentes, ou si A ou B n'est pas dans la source.\n"
        "- `label_a`, `label_b` : ce que représente chaque nombre, 2 à 4 mots, 18 caractères au plus, tirés de la source : "
        "la période (« Trimestre précédent », « Août à octobre », « En 2025 ») ou le sujet (« Salaire moyen », « Un ministre, "
        "brut »). Les deux étiquettes se lisent ensemble et distinguent clairement A de B : jamais une étiquette vague qui "
        "pourrait s'appliquer aux deux (« Au trimestre », « Ventes »). Jamais un nombre absent de la source.\n"
        "- `ecart` : l'écart entre A et B tel qu'il est ÉCRIT dans la source (« −55,4 % », « ×4 » pour « quatre fois », "
        "« +20 % »), sinon \"\". Ne le calcule jamais toi-même.\n"
        "- `raison` : une phrase.\n\nSOURCE :\n" + caption[:2500])
    try:
        d = first_ok(RANK_MODELS, {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {
            "responseMimeType": "application/json", "responseJsonSchema": DUEL_SCHEMA}})
        r = json.loads("".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"] if not p.get("thought")))
    except Exception as e:
        print("duel : vérification impossible, couverture habituelle :", e, file=sys.stderr)
        return
    chif = lambda t: {re.sub(r"[\s  .]", "", x) for x in re.findall(r"\d[\d\s  .,]*", t or "")} - {""}
    source = chif(caption)
    la, lb, ec = ((r.get(k) or "").strip() for k in ("label_a", "label_b", "ecart"))
    ec = re.sub(r"^-", "−", ec)  # vrai signe moins à l'écran
    refus = ("la source ne les oppose pas" if not r.get("compare") else
             "étiquette manquante ou trop longue" if not la or not lb or max(len(la), len(lb)) > 20 else
             "nombre absent de la source dans une étiquette" if (chif(la) | chif(lb)) - source else
             "A ou B absent de la source" if (chif(a) | chif(b)) - source else "")
    if refus:
        print(f"duel écarté ({refus}) : {r.get('raison', '')}", file=sys.stderr)
        return
    if ec:  # l'écart doit être écrit dans la source : en chiffres, ou « quatre fois » pour « ×4 »
        m = re.fullmatch(r"[×x]\s*(\d+)", ec)
        mot = next((w for w, v in FOIS.items() if m and v == int(m.group(1))), None)
        ok = len(ec) <= 8 and ((chif(ec) and not chif(ec) - source and not m) or
                               bool(mot and re.search(rf"\b{mot}\s+fois\b", caption, re.I)) or
                               bool(m and re.search(rf"\b{m.group(1)}\s+fois\b", caption)))
        if not ok:
            print(f"duel : écart « {ec} » retiré (absent de la source)", file=sys.stderr)
            ec = ""
    s0["duel"] = {"gauche": {"label": la, "chiffre": a}, "droite": {"label": lb, "chiffre": b}, "ecart": ec}
    print(f"duel : {la} {a} | {lb} {b} | écart « {ec} »", file=sys.stderr)


def _mots(s):
    """Mots d'un texte, sans accents ni majuscules. S'appelait aussi _norm, mais le _norm de la banque d'images (plus bas,
    une chaîne) l'écrasait : _cite répondait toujours oui et la règle « la couverture nomme le sujet » ne jouait plus
    (corrigé le 23/12/2026). _norm reste la version chaîne, dont dépendent les autres appels."""
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.findall(r"[a-z0-9]+", s)


VERIF_SCHEMA = {"type": "object", "required": ["correspond", "raison"],
                "properties": {"correspond": {"type": "boolean"}, "raison": {"type": "string"}}}
PHOTO_LOG = []  # décisions de vérification, enregistrées dans plan.json


def verify_photo(nom, contexte, page, desc, data, mime):
    """Contre-vérification par Gemini : la page Wikipédia et son image représentent-elles bien l'entité de l'article ?"""
    prompt = (f"Un reel d'actualité économique israélienne doit montrer en couverture une photo de « {nom} ».\n"
              f"Extrait de l'article : {contexte[:900]}\n\n"
              f"Page Wikipédia trouvée : « {page} » — description : « {desc or 'aucune'} ». L'image jointe est l'image de cette page.\n"
              "La page ET l'image représentent-elles exactement la même entité que celle dont parle l'article "
              "(même société, même personne, même institution), et pas un homonyme, un produit, un lieu ou un autre sujet ? "
              "Exemple : pour la start-up Sentra, une page sur la voiture Nissan Sentra ne correspond PAS. "
              "Au moindre doute, réponds correspond = false.")
    body = {"contents": [{"parts": [{"text": prompt},
                                    {"inlineData": {"mimeType": mime, "data": base64.b64encode(data).decode()}}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": VERIF_SCHEMA}}
    try:
        d = first_ok(TEXT_MODELS, body)
        out = json.loads("".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"] if not p.get("thought")))
    except Exception as e:  # sans vérification possible, pas de photo
        out = {"correspond": False, "raison": f"vérification impossible : {e}"}
    PHOTO_LOG.append({"nom": nom, "page": page, "description": desc, **out})
    return bool(out.get("correspond"))


def wiki_photo(title, nom="", contexte=""):
    """Image principale de la page Wikipédia (photo d'une personne, logo ou siège d'une société),
    retenue seulement si Gemini confirme qu'elle correspond bien à l'entité de l'article."""
    if not title and not nom:
        return None
    nom = nom or title
    checked = set()
    for lang in ("en", "fr", "he"):
        try:
            def q(**params):
                u = f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
                    {**params, "format": "json", "formatversion": 2})
                with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=30) as r:
                    return json.load(r)
            img = dict(action="query", prop="pageimages|description", piprop="thumbnail", pithumbsize=1200, redirects=1)
            # Candidats : le titre exact proposé, puis les premiers résultats de recherche
            cands = []
            pg = q(titles=title or nom, **img)["query"]["pages"][0]
            if not pg.get("missing"):
                cands.append(pg)
            for h in q(action="query", list="search", srsearch=nom, srlimit=3)["query"]["search"]:
                if h["title"] not in [c.get("title") for c in cands]:
                    cands.append(q(titles=h["title"], **img)["query"]["pages"][0])
            for found in cands:
                key = (lang, found.get("title"))
                if not found.get("thumbnail") or key in checked or len(checked) >= 4:
                    continue
                checked.add(key)
                url = found["thumbnail"]["source"]
                with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                    data = r.read()
                fname = urllib.parse.unquote(url.split("/")[-1]).lower()
                mime = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
                if not verify_photo(nom, contexte, found.get("title"), found.get("description", ""), data, mime):
                    continue
                return {"src": f"data:{mime};base64," + base64.b64encode(data).decode(),
                        "logo": ".svg" in fname or "logo" in fname or mime == "image/png",
                        "page": found.get("title")}
        except Exception as e:
            print("photo", lang, title, e, file=sys.stderr)
    return None


# --- Photo de couverture : plusieurs sources libres, puis Gemini choisit la meilleure en une fois ---
PICK_SCHEMA = {"type": "object", "required": ["choix", "raison"],
               "properties": {"choix": {"type": "integer"}, "raison": {"type": "string"}}}


SOURCES_MAX_S = 25  # temps maximal accordé à l'ensemble des banques d'images, puis aux téléchargements


def _get_json(url, headers=None):
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers or UA), timeout=15) as r:
        return json.load(r)


def _wiki_cands(title, nom):
    out = []
    for lang in ("en", "fr"):
        base = f"https://{lang}.wikipedia.org/w/api.php?"
        img = dict(action="query", prop="pageimages|description", piprop="thumbnail", pithumbsize=1000, redirects=1,
                   format="json", formatversion=2)
        titles = [title or nom] if lang == "en" else []
        titles += [h["title"] for h in _get_json(base + urllib.parse.urlencode(
            {"action": "query", "list": "search", "srsearch": nom or title, "srlimit": 2, "format": "json",
             "formatversion": 2}))["query"]["search"]]
        for t in dict.fromkeys(x for x in titles if x):
            pg = _get_json(base + urllib.parse.urlencode({**img, "titles": t}))["query"]["pages"][0]
            if pg.get("thumbnail"):
                out.append({"url": pg["thumbnail"]["source"], "credit": "Photo : Wikimedia Commons",
                            "label": f"image de la page Wikipédia « {pg.get('title')} » ({pg.get('description', '')})"})
    return out


def _commons_cands(q, n=6):
    d = _get_json("https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode({
        "action": "query", "generator": "search", "gsrnamespace": 6, "gsrsearch": f"{q} filetype:bitmap", "gsrlimit": n,
        "prop": "imageinfo", "iiprop": "url|size|mime", "iiurlwidth": 1000, "format": "json", "formatversion": 2}))
    out = []
    for pg in d.get("query", {}).get("pages", []):
        i = (pg.get("imageinfo") or [{}])[0]
        if i.get("mime") == "image/jpeg" and i.get("width", 0) >= 700 and i.get("thumburl"):
            out.append({"url": i["thumburl"], "credit": "Photo : Wikimedia Commons", "label": pg["title"][5:-4]})
    return out


def _openverse_cands(q, n=6, page=1):
    d = _get_json("https://api.openverse.org/v1/images/?" + urllib.parse.urlencode(
        {"q": q, "page_size": 12, "page": page, "license_type": "commercial", "mature": "false"}))
    out, seen = [], set()
    for r in d.get("results", []):
        key = (r.get("creator"), (r.get("title") or "")[:25])
        if (r.get("width") or 0) < 700 or key in seen:
            continue
        seen.add(key)
        src = {"flickr": "Flickr", "wikimedia": "Wikimedia Commons"}.get(r.get("source") or "", r.get("source") or "")
        out.append({"url": r["url"], "label": r.get("title") or "",
                    "credit": f"Photo : {r.get('creator') or src} / {src}, CC {r.get('license', '').upper()}"})
        if len(out) >= n:
            break
    return out


def _pexels_cands(q, n=5):
    k = os.environ.get("PEXELS_API_KEY")
    if not k:
        return []
    d = _get_json("https://api.pexels.com/v1/search?" + urllib.parse.urlencode({"query": q, "per_page": n}),
                  {**UA, "Authorization": k})
    return [{"url": p["src"]["large"], "label": p.get("alt") or "", "credit": f"Photo : {p.get('photographer')} / Pexels"}
            for p in d.get("photos", [])]


def _pixabay_cands(q, n=4):
    k = os.environ.get("PIXABAY_API_KEY")
    if not k:
        return []
    d = _get_json("https://pixabay.com/api/?" + urllib.parse.urlencode(
        {"key": k, "q": q[:100], "image_type": "photo", "per_page": max(n, 3), "safesearch": "true", "min_width": 900}))
    return [{"url": h["largeImageURL"], "label": h.get("tags") or "", "credit": f"Photo : {h.get('user')} / Pixabay"}
            for h in d.get("hits", [])[:n]]


def _unsplash_cands(q, n=4):
    k = os.environ.get("UNSPLASH_ACCESS_KEY")
    if not k:
        return []
    d = _get_json("https://api.unsplash.com/search/photos?" + urllib.parse.urlencode(
        {"query": q, "per_page": n, "content_filter": "high"}), {**UA, "Authorization": f"Client-ID {k}", "Accept-Version": "v1"})
    return [{"url": r["urls"]["regular"], "label": r.get("alt_description") or r.get("description") or "",
             "credit": f"Photo : {r['user']['name']} / Unsplash"} for r in d.get("results", [])[:n]]


IA_STYLE = ("Editorial news photograph, photorealistic, natural light, shallow depth of field, strong single subject, "
            "high detail. No text, no letters, no numbers, no logos, no brand names, no flags, no watermark, "
            "no recognizable real person. ")


def ia_candidat(desc, job_id):
    """Illustration générée par l'IA (Cloudflare Workers AI, FLUX.1 schnell), signalée comme telle dans le crédit.
    Renvoie None sans clé Cloudflare ou en cas d'échec."""
    acc, tok = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip(), os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    if not (acc and tok and desc):
        return None
    try:
        req = urllib.request.Request(
            f"https://api.cloudflare.com/client/v4/accounts/{acc}/ai/run/@cf/black-forest-labs/flux-1-schnell",
            data=json.dumps({"prompt": IA_STYLE + desc, "steps": 8}).encode(),
            headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=90) as r:
            data = base64.b64decode(json.load(r)["result"]["image"])
        tmp = Path(tempfile.mkdtemp()) / "ia.jpg"; tmp.write_bytes(data)
        import render_slides
        url = render_slides.upload_image(tmp, f"ia-{job_id}-{hashlib.md5(data).hexdigest()[:8]}")
        PHOTO_LOG.append({"illustration_ia": desc})
        return {"url": url, "credit": "Illustration générée par IA", "label": "Illustration IA : " + desc[:90],
                "logo": False, "ia": True, "data": data, "mime": "image/png" if data[1:4] == b"PNG" else "image/jpeg"}
    except Exception as e:
        print("illustration IA impossible :", e, file=sys.stderr)
        return None


RANK_SCHEMA = {"type": "object", "required": ["classement", "raison"], "properties": {
    "classement": {"type": "array", "items": {"type": "object", "required": ["image", "logo"],
                                              "properties": {"image": {"type": "integer"}, "logo": {"type": "boolean"}}}},
    "raison": {"type": "string"}}}


def _logo_cands(nom, n=5):
    """Logos sur Wikimedia Commons (les SVG sont rendus en PNG par Wikimedia)."""
    d = _get_json("https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode({
        "action": "query", "generator": "search", "gsrnamespace": 6, "gsrsearch": f"{nom} logo", "gsrlimit": n,
        "prop": "imageinfo", "iiprop": "url|size|mime", "iiurlwidth": 800, "format": "json", "formatversion": 2}))
    out = []
    for pg in d.get("query", {}).get("pages", []):
        i = (pg.get("imageinfo") or [{}])[0]
        if i.get("mime") in ("image/svg+xml", "image/png", "image/jpeg") and i.get("thumburl"):
            out.append({"url": i["thumburl"], "credit": "Logo : Wikimedia Commons", "label": pg["title"][5:]})
    return out


def _site_cands(site):
    """Le site officiel d'une société : son image de partage (og:image) et son icône, quand rien n'existe sur Wikimédia."""
    dom = re.sub(r"^https?://|/.*$", "", (site or "").strip().lower())
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", dom):
        return []
    req = urllib.request.Request("https://" + dom, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130 Safari/537.36"})
    with urllib.request.urlopen(req, timeout=20) as r:
        base, page = r.geturl(), r.read(600000).decode("utf-8", "replace")
    out = []
    for tag in re.findall(r"<(?:meta|link)[^>]*>", page, re.I):
        attr = dict((k.lower(), v) for k, v in re.findall(r"""([\w:-]+)\s*=\s*["']([^"']*)["']""", tag))
        kind = (attr.get("property") or attr.get("name") or attr.get("rel") or "").lower()
        url = attr.get("content") if tag[1:5].lower() == "meta" else attr.get("href")
        if not url:
            continue
        if kind in ("og:image", "twitter:image"):
            out.append({"url": urllib.parse.urljoin(base, url), "credit": f"Image : {dom}", "label": f"Site officiel {dom} (image de partage)"})
        elif "apple-touch-icon" in kind or ("icon" in kind and re.search(r"\.png", url, re.I)):
            out.append({"url": urllib.parse.urljoin(base, url), "credit": f"Logo : {dom}", "label": f"Site officiel {dom} (icône)", "logo": True})
    return list({c["url"]: c for c in out}.values())[:4]


ARTICLE_URL = ""  # lien de l'article source (colonne C), fourni par le relais : sa photo montre souvent le produit exact


def _article_cands(url):
    """Images de l'article source : l'image de partage et les photos du corps de l'article (souvent la photo
    officielle du produit ou de la société, fournie à la presse)."""
    if not re.match(r"https?://", url or ""):
        return []
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130 Safari/537.36"})
    with urllib.request.urlopen(req, timeout=20) as r:
        base, page = r.geturl(), r.read(1500000).decode("utf-8", "replace")
    dom = re.sub(r"^https?://(www\.)?|/.*$", "", base)
    out = []
    for tag in re.findall(r"<meta[^>]*>", page, re.I):
        attr = dict((k.lower(), v) for k, v in re.findall(r"""([\w:-]+)\s*=\s*["']([^"']*)["']""", tag))
        if (attr.get("property") or attr.get("name") or "").lower() in ("og:image", "twitter:image") and attr.get("content"):
            out.append(urllib.parse.urljoin(base, attr["content"]))
    for src in re.findall(r"""<img[^>]+src=["'](https?://[^"']+\.(?:jpe?g|png|webp)[^"']*)["']""", page, re.I):
        if not re.search(r"logo|icon|avatar|sprite|banner|pixel|share|symbol|ads?[/_.]", src, re.I):
            out.append(src)
    out = list(dict.fromkeys(out))[:5]
    return [{"url": u, "credit": f"Photo : {dom}", "label": f"Photo de l'article source ({dom}) : à vérifier, souvent la photo officielle"}
            for u in out]


def _presse_cands(requete):
    """Photos des autres articles de la presse israélienne sur le même sujet (Bing Actualités en hébreu) : une
    nouvelle marque ou enseigne n'a ni page Wikipédia ni banque d'images, mais la presse reprend ses visuels officiels."""
    from concurrent.futures import ThreadPoolExecutor
    nav = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130 Safari/537.36"}
    flux = "https://www.bing.com/news/search?" + urllib.parse.urlencode({"format": "rss", "setlang": "he", "cc": "IL", "q": requete})
    with urllib.request.urlopen(urllib.request.Request(flux, headers=nav), timeout=8) as r:
        xml = r.read().decode("utf-8", "replace")
    liens = [urllib.parse.unquote(u) for u in re.findall(r"[;?]url=(http[^&<]+)", xml)]
    liens = [u for u in dict.fromkeys(liens) if "msn.com" not in u and u != ARTICLE_URL][:4]  # MSN : page sans images

    def lire(lien):
        try:
            with urllib.request.urlopen(urllib.request.Request(lien, headers=nav), timeout=8) as r:
                base, page = r.geturl(), r.read(900000).decode("utf-8", "replace")
        except Exception as e:
            print("photo : presse indisponible :", lien[:80], e, file=sys.stderr)
            return []
        dom = re.sub(r"^https?://(www\.)?|/.*$", "", base)
        for tag in re.findall(r"<meta[^>]*>", page, re.I):
            attr = dict((k.lower(), v) for k, v in re.findall(r"""([\w:-]+)\s*=\s*["']([^"']*)["']""", tag))
            if (attr.get("property") or attr.get("name") or "").lower() == "og:image" and attr.get("content"):
                return [{"url": urllib.parse.urljoin(base, attr["content"]), "credit": f"Photo : {dom}",
                         "label": f"Photo de presse ({dom}) sur le même sujet : à vérifier"}]
        return []
    with ThreadPoolExecutor(max_workers=4) as ex:
        return [c for l in ex.map(lire, liens) for c in l]


THEMES_EN = {  # mots anglais des requêtes photo (recherche_photo, theme_photo) qui désignent un thème de la banque
    "theme-shekel": ["shekel", "banknote", "currency", "exchange rate"],
    "theme-immobilier": ["construction", "crane", "apartment", "housing", "real estate"],
    "theme-supermarche": ["supermarket", "grocery", "shopping cart", "cashier"],
    "theme-carburant": ["gas station", "fuel", "petrol", "gasoline"],
    "theme-aerien": ["airliner", "airport", "ben gurion", "boeing", "airline"],
    "theme-port": ["port", "container", "ashdod", "haifa"],
    "theme-electricite": ["power plant", "power station", "electricity", "power line"],
    "theme-hightech": ["startup", "high-tech", "tech office", "programmer"],
    "theme-salaires": ["salary", "payslip", "paycheck", "tax"],
    "knesset": ["knesset"],
}


def _norm(s):
    s = unicodedata.normalize("NFKD", (s or "").lower().replace("’", "'"))
    return " " + re.sub(r"[^a-z0-9']+", " ", "".join(ch for ch in s if not unicodedata.combining(ch))).strip() + " "


def _banque():
    try:
        return json.loads(Path(__file__).with_name("banque.json").read_text(encoding="utf-8")).get("entites", {})
    except Exception:
        return {}


def _banque_cands(ent, contexte):
    """Photos choisies à l'avance (reel/banque.json) : (celles de l'entité, à placer en tête ; celles des thèmes,
    soumises au classement). Elles sont mélangées pour ne pas toujours ouvrir sur la même image."""
    import random
    b = _banque()
    if not b:
        return [], []
    cible = _norm(" | ".join(ent.get(c) or "" for c in ("nom", "vedette", "wikipedia")))
    requetes = _norm(" | ".join(ent.get(c) or "" for c in ("recherche_photo", "theme_photo")))
    texte = _norm(contexte[:1500])
    vedette = _norm(ent.get("vedette"))

    def cands(slug, e):
        ims = [{"url": i["url"], "credit": i.get("credit", ""), "label": f"Photo de la banque bizhakesef ({slug}) : {i.get('label', '')}",
                "banque": slug} for i in e.get("images", [])]
        random.shuffle(ims)
        return ims
    tete, pool = [], []
    for slug, e in b.items():
        noms = [_norm(n) for n in e.get("noms", []) if len(n) > 2]
        if e.get("type") != "theme" and any(n in cible for n in noms):
            # la marque à montrer est une autre (ColamaX chez Rami Levy) : la banque passe au classement, pas en tête
            if vedette.strip() and not any(n in vedette for n in noms):
                pool += cands(slug, e)
            else:
                tete += cands(slug, e)
        elif any(_norm(m) in texte for m in e.get("mots", [])) or any(_norm(m) in requetes for m in THEMES_EN.get(slug, [])):
            pool += cands(slug, e)[:2]
    return tete, pool


def cover_candidates(ent, contexte, k=4, exclure=(), autres=False, force=False):
    """Photos candidates pour la couverture, classées par Gemini : le logo pour une société ou une institution,
    le portrait pour une personne, une image concrète pour un sujet général ; jamais un bâtiment.
    Renvoie au plus k candidats [{url, credit, label, logo, data, mime}], du meilleur au moins bon."""
    from concurrent.futures import ThreadPoolExecutor
    nom, q, typ = ent.get("nom", ""), ent.get("recherche_photo") or ent.get("nom", ""), ent.get("type", "aucune")
    if not (nom or q):
        return []
    qs = [x.strip() for x in q.split("|") if x.strip()][:3]
    theme = [x.strip() for x in (ent.get("theme_photo") or "").split("|") if x.strip()][:3]
    qs += [x for x in theme if x not in qs]  # toujours une image du secteur touché, en plus du logo ou du portrait
    if autres:  # nouvelle recherche : d'autres angles du même sujet
        qs += {"entreprise": [f"{nom} CEO", f"{nom} founder", f"{nom} product"],
               "institution": [f"{nom} governor", f"{nom} emblem"],
               "personne": [f"{nom} speech", f"{nom} conference"]}.get(typ, [f"{t} photo" for t in theme] or [nom])
    jobs = [lambda: _wiki_cands(ent.get("wikipedia"), nom) if typ != "aucune" else []]  # sujet général : pas de page Wikipédia hasardeuse
    if typ in ("entreprise", "institution") and nom:
        jobs.append(lambda: _logo_cands(ent.get("wikipedia") or nom))
    if typ in ("entreprise", "institution") and ent.get("site"):
        jobs.append(lambda: _site_cands(ent["site"]))
    if ARTICLE_URL:  # la photo de l'article : souvent le produit ou la marque exacte (ColamaX)
        jobs.append(lambda: _article_cands(ARTICLE_URL))
    vedette = (ent.get("vedette") or "").strip()
    if vedette:  # la marque ou le produit à montrer (Hyper Neto, pas Shufersal) : la presse a ses visuels
        jobs.append(lambda: _presse_cands(ent.get("vedette_he") or vedette))
    for x in qs:
        jobs += [lambda x=x: _commons_cands(x, 8 if autres else 5), lambda x=x: _openverse_cands(x, 4, 2 if autres else 1),
                 lambda x=x: _pexels_cands(x, 4 if autres else 3), lambda x=x: _pixabay_cands(x, 4 if autres else 3),
                 lambda x=x: _unsplash_cands(x, 4 if autres else 3)]
    tete, banque_pool = _banque_cands(ent, contexte)
    cands = list(banque_pool)
    from concurrent.futures import wait
    ex = ThreadPoolExecutor(max_workers=16)
    futs = [ex.submit(j) for j in jobs]
    finis, lents = wait(futs, timeout=SOURCES_MAX_S)  # une source trop lente est abandonnée (elles bloquaient jusqu'à 5 min)
    if futs[0] in lents:  # Wikipédia (photo vérifiée par Gemini, souvent la meilleure) : 40 s de plus
        wait([futs[0]], timeout=40)
        finis, lents = {f for f in futs if f.done()}, {f for f in futs if not f.done()}
    for fut in futs:
        if fut not in finis:
            continue
        try:
            cands += fut.result()
        except Exception as e:
            print("photo : source indisponible :", e, file=sys.stderr)
    if lents:
        print(f"photo : {len(lents)} recherche(s) abandonnée(s) après {SOURCES_MAX_S} s", file=sys.stderr)
    ex.shutdown(wait=False, cancel_futures=True)
    def fkey(u):  # même fichier Wikimedia en plusieurs tailles = un seul candidat
        m = re.search(r"upload\.wikimedia\.org/wikipedia/[^/]+/(?:thumb/)?[0-9a-f]/[0-9a-f]{2}/([^/]+)", u)
        if m:
            return urllib.parse.unquote(m.group(1)).lower()
        m = re.search(r"/([^/]+?)_(?:x-)?large\.(?:jpe?g|png|webp)", u)  # ynet : la même photo en deux tailles
        return m.group(1) if m else u
    vus ={fkey(u) for u in exclure}
    cands = [c for c in list({fkey(c["url"]): c for c in reversed(cands)}.values())[::-1] if fkey(c["url"]) not in vus][:18]

    def dl(c):
        # Les sites de presse refusent souvent les serveurs GitHub (18 refus 403 en 7 jours) : 2e essai en navigateur.
        # Pas pour Wikimedia, dont la règle impose un User-Agent identifiable (ses 429 viennent du débit, pas du nom).
        u = _url_sure(c["url"])
        for h in (UA, NAV):
            try:
                with urllib.request.urlopen(urllib.request.Request(u, headers=h), timeout=15) as r:
                    data = r.read()
                if len(data) > 3000 and (data[:3] == b"\xff\xd8\xff" or data[:4] == b"\x89PNG"):
                    return {**c, "data": data, "mime": "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"}
                return None
            except Exception as e:
                if h is UA and getattr(e, "code", None) in (401, 403) and "wikimedia.org" not in u:
                    continue
                print("photo : téléchargement impossible :", c["url"][:80], e, file=sys.stderr)
                return None
    tete = [c for c in tete if fkey(c["url"]) not in vus][:2]  # banque : 2 photos de l'entité en tête, d'autres au clic suivant
    cands = [c for c in cands if c["url"] not in {t["url"] for t in tete}]
    ex = ThreadPoolExecutor(max_workers=8)
    futs = [ex.submit(dl, c) for c in tete + cands]
    finis, _ = wait(futs, timeout=SOURCES_MAX_S)
    tous = [f.result() if f in finis else None for f in futs]
    ex.shutdown(wait=False, cancel_futures=True)
    n_tete = len(tete)
    tete = [{**c, "logo": False} for c in tous[:n_tete] if c]
    cands = [c for c in tous[n_tete:] if c]
    deja = {hashlib.md5(c["data"]).hexdigest() for c in tete}
    cands = [c for c in {hashlib.md5(c["data"]).hexdigest(): c for c in reversed(cands)}.values() if
             hashlib.md5(c["data"]).hexdigest() not in deja][::-1]
    if tete and len(tete) >= k:
        return tete[:k]
    if not cands and tete:
        return tete
    if not cands:
        PHOTO_LOG.append({"nom": nom, "recherche": q, "candidats": [], "raison": "aucune image trouvée"})
        return []

    voulu = {"entreprise": "une VRAIE PHOTO exacte de cette société, qui s'affichera en plein écran : son dirigeant nommé, son produit "
                           "phare, un de ses magasins, avions, navires ou usines en activité ; à défaut son LOGO OFFICIEL ACTUEL (net, lisible)",
             "institution": "une VRAIE PHOTO exacte : le portrait de son dirigeant ou une scène qui montre le fait ; à défaut le LOGO "
                            "ou l'EMBLÈME officiel de cette institution",
             "personne": "un PORTRAIT de cette personne, visage net et bien visible"}.get(
        typ, "une image concrète et parlante du sujet (billets pour une monnaie, grues pour l'immobilier, avion pour l'aérien)")
    parts = [{"text": (
        "Classe les meilleures images pour la couverture d'un reel d'actualité économique israélienne, affichée EN PLEIN ÉCRAN "
        "(un logo, lui, reste dans un petit cercle). "
        "Elle doit attirer l'œil dans le fil Instagram.\n"
        + (f"PRIORITÉ ABSOLUE : la marque, l'enseigne ou le produit « {vedette} ». Une image où on le VOIT (son enseigne, son "
           "magasin, son emballage, son logo, y compris le visuel officiel d'un magasin à venir) passe avant tout le reste ; "
           "le logo ou les magasins de la société mère ne viennent qu'après. Écarte les images barrées d'un titre ou du logo "
           "d'un média.\n" if vedette else "") +
        f"Sujet :« {nom} » (type : {typ}). Extrait de l'article : {contexte[:900]}\n"
        f"Ce qu'on veut : {voulu}.\n\n"
        "Règles :\n"
        "- Exactitude absolue : la bonne entité, jamais un homonyme, une autre entreprise, un autre pays ou un ancien logo "
        "quand le logo actuel est disponible. Jamais le logo ou l'emblème d'une organisation que l'article ne cite pas "
        "(par exemple « French Tech » pour la tech israélienne), ni celui d'une organisation que l'article cite seulement "
        "comme source d'une prévision, d'une étude ou d'un commentaire (une banque dont les économistes prévoient un taux de "
        "change, par exemple) : l'image montre alors le sujet lui-même (les billets pour la monnaie, etc.).\n"
        "- EXCLUS les immeubles de bureaux, façades, sièges sociaux et vues de rue : ils n'attirent pas l'œil. "
        "Un aéroport, un port, une usine, une plateforme ou un chantier EN ACTIVITÉ sont en revanche bienvenus.\n"
        "- Quand l'information porte sur une mesure (taxe, loi, réforme, taux, régulation) qui touche un secteur, "
        "l'image du SECTEUR touché (avion pour l'aérien, billets pour la monnaie, grues pour l'immobilier…) passe "
        "AVANT le logo de l'institution qui décide. Elle doit correspondre exactement : un avion de ligne civil (jamais "
        "militaire) pour des billets d'avion, de préférence israélien (El Al, Israir, Arkia, Ben Gourion), à défaut un bel "
        "avion de ligne quelconque ; de même, une image prise en Israël plutôt qu'ailleurs, à défaut une image générique "
        "réussie du secteur.\n"
        "- L'image doit montrer LE FAIT annoncé, pas seulement le secteur : pour des licenciements, un salarié qui part "
        "avec un carton ou des bureaux vides ; pour des salaires, une fiche de paie ou de l'argent. Une photo d'événement, "
        "de conférence, de festival, de concours ou de foule sans rapport direct avec le fait est EXCLUE. Pour un sujet "
        "abstrait ou social, une belle photo d'agence (Unsplash, Pixabay, Pexels) n'est retenue que si elle montre clairement le fait.\n"
        "- EXCLUS les images de banque d'images passe-partout qui ne montrent ni Israël ni le fait précis : engins de chantier "
        "quelconques, graphiques boursiers flous, écrans de trading, poignées de main, pièces de monnaie étrangères, "
        "personnes en costume anonymes. Elles font amateur. Sois très exigeant : mieux vaut proposer une ou deux images "
        "fortes, voire aucune (une couverture graphique sera utilisée), qu'une image médiocre.\n"
        "- Exclus les jouets, figurines, Lego, dessins et mises en scène humoristiques : le ton du média est sérieux.\n"
        "- Exclus aussi les captures d'écran, schémas, cartes, filigranes, images floues ou mal cadrées, et les logos "
        "accompagnés de longs textes.\n"
        "- Une VRAIE PHOTO exacte et forte (le dirigeant nommé, le produit, un magasin, un avion ou un navire de la société, une scène qui montre le fait) passe AVANT le logo : les spectateurs restent bien plus longtemps sur une photo plein écran que sur un logo. Le logo reste une bonne proposition de secours, en dernière position.\n"
        "- Une « photo de l'article source » qui montre le produit, la marque ou la personne EXACTE du sujet (la canette "
        "de la marque, le dirigeant nommé) est souvent la photo officielle : classe-la en tête. Écarte-la si elle "
        "montre autre chose (bandeau publicitaire, autre sujet, photo d'illustration générique).\n"
        "- Une « Photo de la banque bizhakesef » a été choisie à la main pour ce thème, libre de droits et de bonne qualité : "
        "retiens-la dès qu'elle correspond au fait annoncé, écarte-la sinon.\n"
        "- Varie les propositions : des images franchement DIFFÉRENTES entre elles (par exemple un logo, un produit, un "
        "dirigeant, une scène), jamais deux logos ni deux photos presque identiques. Inclus au moins une image concrète "
        "du secteur ou de l'activité quand il y en a une bonne.\n"
        f"Les {len(cands)} images suivent, numérotées de 0 à {len(cands) - 1}. Donne au plus {k} images, de la meilleure à la "
        "moins bonne, en indiquant pour chacune si c'est un logo (logo = true). Liste vide si aucune ne convient.")}]
    for i, c in enumerate(cands):
        parts.append({"text": f"Image {i} — {c['label'][:120]}"})
        parts.append({"inlineData": {"mimeType": c["mime"], "data": base64.b64encode(c["data"]).decode()}})
    try:
        d = first_ok(RANK_MODELS, {"contents": [{"parts": parts}],
                                   "generationConfig": {"responseMimeType": "application/json",
                                                        "responseJsonSchema": RANK_SCHEMA}})
        out = json.loads("".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"] if not p.get("thought")))
    except Exception as e:
        out = {"classement": [], "raison": f"classement impossible : {e}"}
    PHOTO_LOG.append({"nom": nom, "recherche": q, "candidats": [c["label"][:80] for c in cands], **out})
    res, seen = [], set()
    for r in out.get("classement", []):
        i = r.get("image")
        if isinstance(i, int) and 0 <= i < len(cands) and i not in seen:
            seen.add(i)
            res.append({**cands[i], "logo": bool(r.get("logo")) or cands[i]["mime"] == "image/png"})
    if not res and force:  # photo obligatoire : à défaut de mieux, les premières images trouvées, sans classement
        res = [{**c, "logo": c["mime"] == "image/png"} for c in cands]
    return (tete + res)[:k]


def photo_dict(c):
    return {"src": f"data:{c['mime']};base64," + base64.b64encode(c["data"]).decode(), "logo": c.get("logo", False),
            "page": c.get("label", "")[:80], "credit": c.get("credit", "")[:70]}


def _panneau(c, w, h, nom=""):
    """Une case du montage : photo recadrée plein cadre, logo entier sur fond blanc."""
    from PIL import Image, ImageOps
    import io
    im = Image.open(io.BytesIO(c["data"]))
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA"); fond = Image.new("RGBA", im.size, "white"); fond.alpha_composite(im); im = fond
    im = im.convert("RGB")
    if c.get("logo") or c["mime"] == "image/png" and min(im.size) < 700:
        case = Image.new("RGB", (w, h), "white")
        im.thumbnail((int(w * .72), int(h * .4)))
        nom = "" if im.width > 2.2 * im.height else nom  # logo en toutes lettres : le nom y est déjà
        y = (h - im.height) // 2 - (40 if nom else 0)
        case.paste(im, ((w - im.width) // 2, y))
        if nom:  # le nom sous le logo : un symbole seul ne se reconnaît pas toujours
            from PIL import ImageDraw, ImageFont
            d = ImageDraw.Draw(case)
            taille = 56
            while taille > 26:
                f = ImageFont.load_default(size=taille)
                if d.textlength(nom, font=f) <= w * .8:
                    break
                taille -= 4
            d.text((w // 2, y + im.height + 40), nom, font=f, fill="#0B1B3F", anchor="mt")
        return case
    return ImageOps.fit(im, (w, h), centering=(.5, .3))


def _logo_capture(site):
    """Dernier recours pour le montage : l'icône officielle du site en 256 px (service d'icônes de Google)."""
    dom = re.sub(r"^https?://|/.*$", "", (site or "").strip().lower())
    if not dom:
        return None
    u = ("https://t1.gstatic.com/faviconV2?client=SOCIAL&type=FAVICON&fallback_opts=TYPE,SIZE,URL&size=256&url="
         + urllib.parse.quote("https://" + dom, safe=""))
    with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=20) as r:
        data = r.read()
    if data[1:4] != b"PNG" or int.from_bytes(data[16:20], "big") < 128:  # icône absente ou trop petite
        return None
    return {"url": u, "credit": f"Logo : {dom}", "label": f"Logo du site {dom}", "logo": True, "data": data, "mime": "image/png"}


def montage_acteurs(plan):
    """Les acteurs d'un article à plusieurs sociétés ou personnes (rachat, accord, duel), ou [] s'il n'y en a qu'un."""
    acteurs = [plan.get("entite") or {}] + (plan.get("acteurs") or [])[:2]
    acteurs = [a for a in acteurs if a.get("nom") and a.get("type") in ("entreprise", "personne", "institution", "theme")]
    # une marque ou un produit à montrer qui n'est aucun des acteurs (ColamaX, Hyper Neto) : sa photo seule, pas de montage
    v = ((plan.get("entite") or {}).get("vedette") or "").strip().lower()
    if v and not any(v in a["nom"].lower() or a["nom"].lower() in v for a in acteurs):
        return []
    return acteurs if len(acteurs) >= 2 else []


def candidats_acteur(a, contexte, exclure=()):
    """3 visuels au plus pour une case du montage ; pour une société, toujours au moins un logo ;
    pour un thème (baisse du dollar…), 2 photos et une illustration IA."""
    if a.get("type") == "theme":
        cands = cover_candidates({**a, "type": "aucune", "theme_photo": a.get("recherche_photo", "")}, contexte, 2, exclure, bool(exclure))
        ia = ia_candidat(a.get("illustration") or a.get("recherche_photo", ""), "theme")
        return (cands[:2] + [ia]) if ia else cands[:3]
    cands = cover_candidates(a, contexte, 3, exclure, bool(exclure))
    if a.get("type") != "personne" and not any(c.get("logo") for c in cands) and a.get("site"):
        try:
            logo = _logo_capture(a["site"])
            if logo and logo["url"] not in exclure:
                cands = [logo] + cands[:2]
        except Exception as e:
            print("logo du site impossible :", a["site"], e, file=sys.stderr)
    return cands[:3]


def compose_montage(paires, job_id):
    """Assemble côte à côte les visuels choisis [(acteur, candidat avec data)] ; renvoie le candidat du montage."""
    from PIL import Image, ImageDraw
    import io
    W = H = 1080; n = len(paires); larg = W // n
    img = Image.new("RGB", (W, H), "white")
    for i, (a, c) in enumerate(paires):
        img.paste(_panneau(c, larg, H, a["nom"]), (i * larg, 0))
    d = ImageDraw.Draw(img)
    for i in range(1, n):  # séparation blanche en biais, filet bleu
        x = i * larg
        d.polygon([(x - 40, H), (x + 10, H), (x + 40, 0), (x - 10, 0)], fill="white")
        d.line([(x - 15, H), (x + 15, 0)], fill="#0038B8", width=8)
    buf = io.BytesIO(); img.save(buf, "JPEG", quality=90); data = buf.getvalue()
    tmp = Path(tempfile.mkdtemp()) / "montage.jpg"; tmp.write_bytes(data)
    import render_slides
    url = render_slides.upload_image(tmp, f"montage-{job_id}-{hashlib.md5(data).hexdigest()[:8]}")
    noms = [a["nom"] for a, _ in paires]
    credits = " · ".join(dict.fromkeys(c.get("credit", "") for _, c in paires if c.get("credit")))
    PHOTO_LOG.append({"montage": noms, "sources": [c["url"] for _, c in paires]})
    return {"url": url, "credit": credits[:120], "label": "Montage : " + " + ".join(noms), "logo": False,
            "data": data, "mime": "image/jpeg", "nom": " et ".join(noms)}


def _telecharger(c):
    import photo_choice as PC
    return PC.telecharger(c)


CLES = ("url", "credit", "label", "logo", "nom", "ia")


def _question(acteurs, e):
    return f"🧩 Montage {e + 1}/{len(acteurs)} : quelle image pour {acteurs[e]['nom']} ?" + (
        f"\n« ⏭ Sans {acteurs[e]['nom']} » garde les images déjà choisies." if e else "")


def _passer(acteurs, e):
    """Libellé du bouton PH4 : « Pas de montage » à la 1re case, « Sans <acteur> » ensuite."""
    return acteurs[e]["nom"] if e else ""


def etape_montage(job, saved, PC):
    """Choix du montage sur Telegram, une case après l'autre, avec les boutons habituels (PH1 à PH3 ; PH4 = pas de montage).
    Renvoie un résultat à retourner (on attend le choix suivant), ou None quand le montage est prêt ou abandonné."""
    m = saved["montage"]; e = m["etape"]; acteurs = m["acteurs"]
    ctx = job.get("caption", "")
    if job.get("autres"):  # d'autres visuels pour la case en cours
        vus = [c["url"] for c in m["cands"][e]] + m.get("vus", [])
        cands = candidats_acteur(acteurs[e], ctx, vus)
        if not cands:
            PC.send_text(f"🤷 Pas d'autre image pour {acteurs[e]['nom']} (reel « {job.get('titre', '')} »). Choisis parmi les précédentes.")
            return {"choix": 0}
        m["vus"] = vus; m["cands"][e] = [{k: c.get(k) for k in CLES} for c in cands]
        PC.save_plan(job["id"], saved)
        PC.send_choice(job["id"], job.get("titre", ""), cands, question=_question(acteurs, e), sans_montage=True,
                       passer=_passer(acteurs, e))
        return {"choix": len(cands)}
    n = int(job["photo"])
    if n == 4 and m["choix"]:  # « Sans <acteur> » : cet acteur sort du montage, les images déjà choisies restent
        del acteurs[e], m["cands"][e]
        if e < len(acteurs):  # case suivante
            PC.save_plan(job["id"], saved)
            cands = [_telecharger(c) for c in m["cands"][e]]
            PC.send_choice(job["id"], job.get("titre", ""), cands, question=_question(acteurs, e), sans_montage=True,
                           passer=_passer(acteurs, e))
            return {"choix": len(cands)}
        if len(m["choix"]) == 1:  # une seule image retenue : elle devient la photo de couverture, sans montage
            saved["montage"] = None
            saved["photo_candidats"] = [m["choix"][0]] + [c for c in saved.get("photo_candidats", [])
                                                          if c.get("url") != m["choix"][0].get("url")]
            PC.save_plan(job["id"], saved)
            job["photo"] = 1
            return None
    elif n == 4:  # pas de montage (1re case) : retour aux photos classiques
        saved["montage"] = None; PC.save_plan(job["id"], saved)
        lst = saved.get("photo_candidats", [])
        if not lst:
            return None
        PC.send_choice(job["id"], job.get("titre", ""), [_telecharger(c) for c in lst])
        return {"choix": len(lst)}
    elif n == 0 or n > len(m["cands"][e]):  # sans photo
        saved["montage"] = None; PC.save_plan(job["id"], saved)
        return None
    else:
        m["choix"].append(m["cands"][e][n - 1]); m["etape"] = e = e + 1
        if e < len(acteurs):  # case suivante
            PC.save_plan(job["id"], saved)
            cands = [_telecharger(c) for c in m["cands"][e]]
            PC.send_choice(job["id"], job.get("titre", ""), cands, question=_question(acteurs, e), sans_montage=True,
                           passer=_passer(acteurs, e))
            return {"choix": len(cands)}
    PC.send_text(f"🧩 Images retenues pour « {job.get('titre', '')} » : je monte la couverture puis le reel (1 à 2 minutes).")
    mont = compose_montage([(a, _telecharger(c)) for a, c in zip(acteurs, m["choix"])], job["id"])
    saved["montage"] = None
    saved["photo_candidats"] = [{k: mont.get(k) for k in CLES}]
    PC.save_plan(job["id"], saved)
    job["photo"] = 1  # le montage devient la photo choisie
    return None


def cover_photo(ent, contexte):
    """Choix automatique (sans validation) : le premier du classement."""
    # Jamais d'image non classée (« KSP » a ramené la mitrailleuse suédoise Ksp 58) : sinon, couverture graphique
    c = cover_candidates(ent, contexte, 1) or cover_candidates(ent, contexte, 1, autres=True)
    return photo_dict(c[0]) if c else None


def tts(text, out_wav):
    # Pas de consigne dans le texte : le modèle TTS la lirait à voix haute.
    spoken = text.replace("@bizhakesef", "Biz Ha Késef").replace("Bizhakesef", "Biz Ha Késef")
    body = {"contents": [{"parts": [{"text": spoken}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": VOICE}}}}}
    d = first_ok(TTS_MODELS, body)
    part = d["candidates"][0]["content"]["parts"][0]["inlineData"]
    raw = base64.b64decode(part["data"])
    if raw[:4] == b"RIFF":
        Path(out_wav).write_bytes(raw)
    else:  # PCM brut 16 bits mono 24 kHz
        with wave.open(str(out_wav), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(raw)


def run(args):
    return subprocess.run([FFMPEG, "-hide_banner", *args], check=True, capture_output=True,
                          text=True, encoding="utf-8", errors="replace")


def wav_duration(path):
    with wave.open(str(path)) as w:
        return w.getnframes() / w.getframerate()


def silences(wav):
    """Pauses de la voix (début, fin) détectées par FFmpeg."""
    err = run(["-i", str(wav), "-af", "silencedetect=noise=-38dB:d=0.12", "-f", "null", "-"]).stderr
    out, start = [], None
    for line in err.splitlines():
        if "silence_start:" in line:
            start = float(line.split("silence_start:")[1].split()[0])
        elif "silence_end:" in line and start is not None:
            out.append((max(0.0, start), float(line.split("silence_end:")[1].split()[0].strip("|"))))
            start = None
    return out


def reperes_phrases(phrases, wav, dur):
    """Instant où commence chaque phrase (à partir de la 2e), entendu par Gemini dans la voix.
    La voix de synthèse enchaîne parfois deux phrases sans pause, ou ralentit sur l'une d'elles : le prorata des
    caractères envoie alors les coupes une phrase trop tôt ou trop tard. None si la réponse est inutilisable."""
    try:
        petit = Path(wav).with_name("voice_16k.wav")
        run(["-y", "-i", str(wav), "-ac", "1", "-ar", "16000", str(petit)])
        liste = "\n".join(f"{i + 1}. {p}" for i, p in enumerate(phrases))
        body = {"contents": [{"parts": [
            {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(petit.read_bytes()).decode()}},
            {"text": "Cet enregistrement lit ces phrases dans l'ordre :\n" + liste + "\nPour chaque phrase à partir de la 2e, "
                     "donne l'instant (en secondes, au centième) où l'on commence à l'entendre. "
                     "Réponds uniquement en JSON : une liste de nombres."}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0}}
        d = first_ok(TEXT_MODELS, body)
        t = [float(x) for x in json.loads(d["candidates"][0]["content"]["parts"][-1]["text"])]
        if len(t) == len(phrases) - 1 and all(0.3 < x < dur for x in t) and all(b - a >= 0.4 for a, b in zip(t, t[1:])):
            return t
        print("repères de phrases ignorés :", t, file=sys.stderr)
    except Exception as e:
        print("repères de phrases indisponibles :", e, file=sys.stderr)
    return None


def boundaries(phrases, wav, dur, reperes=None):
    """Début de chaque phrase : la pause la plus proche de la position attendue. Position attendue : le repère entendu
    par Gemini s'il y en a (et, s'il ne tombe sur aucune pause, le repère lui-même), sinon le prorata des caractères."""
    sil = [(b - 0.08, b - a) for a, b in silences(wav) if a > 0.3 and b < dur - 0.2]
    if reperes:
        expected, poids = list(reperes), 1.0
        sil = sorted(sil + [(r, 0.0) for r in reperes])
    else:
        total = sum(len(p) for p in phrases)
        expected, acc, poids = [], 0, 3.0
        for p in phrases[:-1]:
            acc += len(p)
            expected.append(dur * acc / total)
    m = len(expected)
    if len(sil) < m:
        return expected
    # Programmation dynamique : m pauses dans l'ordre, proches des positions attendues, les plus longues possible
    # (une fin de phrase marque une pause bien plus longue qu'une virgule).
    INF = float("inf")
    cost = lambda k, j: abs(sil[j][0] - expected[k]) - poids * min(sil[j][1], 0.8)
    best = [[INF] * len(sil) for _ in range(m)]
    prev = [[-1] * len(sil) for _ in range(m)]
    for j in range(len(sil)):
        best[0][j] = cost(0, j)
    for k in range(1, m):
        for j in range(len(sil)):
            for i in range(j):
                if sil[j][0] - sil[i][0] >= 0.6 and best[k - 1][i] + cost(k, j) < best[k][j]:
                    best[k][j] = best[k - 1][i] + cost(k, j)
                    prev[k][j] = i
    j = min(range(len(sil)), key=lambda x: best[m - 1][x])
    if best[m - 1][j] == INF:
        return expected
    cuts = []
    for k in range(m - 1, -1, -1):
        cuts.append(sil[j][0])
        j = prev[k][j]
    return cuts[::-1]


def make_beat(path, dur):
    """Fond rythmé synthétisé, donc libre de droits : kick à 120 BPM, charleston, basse, nappe."""
    k, h = "mod(t,0.5)", "mod(t+0.25,0.5)"
    expr = (f"0.55*sin(2*PI*(50*{k}+3.33*(1-exp(-30*{k}))))*exp(-9*{k})"
            f"+0.10*(random(0)-0.5)*exp(-90*{h})"
            f"+0.12*sin(2*PI*55*t)*exp(-6*{h})"
            f"+0.035*(sin(2*PI*220*t)+sin(2*PI*261.63*t)+sin(2*PI*329.63*t))*(0.6+0.4*sin(2*PI*t/4))")
    run(["-y", "-f", "lavfi", "-i", f"aevalsrc='{expr}':s=48000:d={dur + 1:.2f}",
         "-af", "lowpass=f=9000,afade=t=in:d=0.3", "-ac", "1", str(path)])


def fetch(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 BizhakesefReel/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        Path(dest).write_bytes(r.read())


def _film_chunk(args):
    """Filme les images [debut, fin) de la page dans un morceau de vidéo (exécuté en parallèle)."""
    page_file, debut, fin, out_part = args
    from playwright.sync_api import sync_playwright
    enc = subprocess.Popen([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "image2pipe", "-framerate", str(FPS),
                            "-c:v", "mjpeg", "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
                            "-pix_fmt", "yuv420p", "-profile:v", "high", "-r", str(FPS), str(out_part)],
                           stdin=subprocess.PIPE)
    with sync_playwright() as pw:
        kw = {"channel": os.environ["PW_CHANNEL"]} if os.environ.get("PW_CHANNEL") else {}
        br = pw.chromium.launch(**kw)
        page = br.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
        page.goto(Path(page_file).resolve().as_uri())
        page.evaluate("window.READY")
        page.wait_for_timeout(300)
        for f in range(debut, fin):
            page.evaluate(f"render({f / FPS:.4f})")
            enc.stdin.write(page.screenshot(type="jpeg", quality=90))
        br.close()
    enc.stdin.close()
    if enc.wait() != 0:
        raise RuntimeError("encodage vidéo en échec")
    return out_part


AB_DEBUT = "9999-12-31"  # test A/B de la couverture ANNULÉ le 14/12/2026 : la version B (photo plein écran, voile sombre, texte blanc) est refusée, ne jamais la publier


def _ab_actif():
    from datetime import datetime, timezone, timedelta
    return datetime.now(timezone(timedelta(hours=2))).strftime("%Y-%m-%d") >= AB_DEBUT


def layout_ab(rid):
    """Version de couverture tirée au sort une fois pour toutes d'après l'identifiant du post (moitié A, moitié B)."""
    from datetime import datetime, timezone, timedelta
    if os.environ.get("REEL_LAYOUT") in ("A", "B"):  # maquettes
        return os.environ["REEL_LAYOUT"]
    if not rid or datetime.now(timezone(timedelta(hours=2))).strftime("%Y-%m-%d") < AB_DEBUT:
        return "A"
    return "B" if int(hashlib.md5(str(rid).encode()).hexdigest(), 16) % 2 else "A"


DEALS_DEBUT = "2027-01-01"  # habillage orange des « Deals de la semaine » : à partir de l'édition du mardi 05/01/2027


def _deals_habillage(scenes):
    """Habillage du rendez-vous du mardi, reconnu au sur-titre de la couverture (KICKER de deals.py)."""
    from datetime import datetime, timezone, timedelta
    if not scenes or scenes[0].get("kicker", "").strip().upper() != "DEALS DE LA SEMAINE":
        return False
    return (os.environ.get("REEL_DEALS") == "1"  # maquettes
            or datetime.now(timezone(timedelta(hours=2))).strftime("%Y-%m-%d") >= DEALS_DEBUT)


def frames_to_video(scenes, photo, cuts, total, out_video, serie="actu", layout="A", carte=None):
    """Filme reel.html image par image (rendu déterministe : render(t) fixe l'état exact de chaque image).
    Les images sont réparties entre plusieurs navigateurs en parallèle, puis les morceaux sont recollés."""
    from concurrent.futures import ProcessPoolExecutor
    html = Path(__file__).with_name("reel.html").read_text(encoding="utf-8")
    data = {"scenes": scenes, "photo": photo, "cuts": cuts, "total": total, "serie": serie, "layout": layout,
            "deals": _deals_habillage(scenes)}
    if carte:  # mode CARTE : silhouette d'Israël (carte_israel.json) + repères ; les localités sont dans scenes[k]["lieu"]
        geo = json.loads(Path(__file__).with_name("carte_israel.json").read_text(encoding="utf-8"))
        data["carte"] = {**geo, "reperes": carte.get("reperes", [])}
    page_file = Path(out_video).with_suffix(".html")
    page_file.write_text(html.replace("/*DATA*/null/*END*/", json.dumps(data, ensure_ascii=False)), encoding="utf-8")
    nframes = int(total * FPS)
    k = max(1, min(int(os.environ.get("REEL_WORKERS", os.cpu_count() or 2)), 4))
    bounds = [round(i * nframes / k) for i in range(k + 1)]
    parts = [(str(page_file), bounds[i], bounds[i + 1], str(Path(out_video).with_name(f"part{i}.mp4"))) for i in range(k)]
    with ProcessPoolExecutor(max_workers=k) as ex:
        done = list(ex.map(_film_chunk, parts))
    lst = Path(out_video).with_name("parts.txt")
    lst.write_text("".join(f"file '{Path(p).resolve().as_posix()}'\n" for p in done), encoding="utf-8")
    run(["-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out_video)])


PORTRAITS = "portraits-reel"  # {titre de couverture : {"photo": url, "garder": [slides retenues]}}, écrit par portrait.py


def portrait_info(titre):
    """Pour un portrait : la photo déjà trouvée pour la couverture et les slides à garder dans le reel."""
    try:
        import photo_choice as PC
        return (PC.load_plan(PORTRAITS) or {}).get(titre or "")
    except Exception as e:
        print("portrait : informations indisponibles :", e, file=sys.stderr)
        return None


def render(job, out):
    global ARTICLE_URL
    ARTICLE_URL = (job.get("url") or "").strip()
    tmp = Path(tempfile.mkdtemp())
    info = portrait_info(job.get("titre"))
    garder = (info or {}).get("garder") or []
    if garder and len(job["slides"]) > len(garder):  # reel court : couverture, 4 faits les plus forts, fin
        job["slides"] = [job["slides"][i] for i in garder if i < len(job["slides"])]
    slides = []
    for i, src in enumerate(job["slides"]):
        p = tmp / f"s{i}.jpg"
        if src.startswith("http"):
            fetch(src, p)
        else:
            p.write_bytes(Path(src).read_bytes())
        slides.append(p)
    n = len(slides)

    import time
    from concurrent.futures import ThreadPoolExecutor
    t0 = time.time()
    step = lambda name: print(f"[{time.time() - t0:5.1f} s] {name}", file=sys.stderr, flush=True)
    step("slides téléchargées")
    import photo_choice as PC
    saved = PC.load_plan(job["id"]) if job.get("id") and not job.get("plan") else None
    retouche = bool(job.get("titre_couv") or job.get("photo_perso") or job.get("accroche"))  # retouche demandée sur Telegram
    # Variante à suspense (trial reel) : même plan et même photo que le reel validé, scènes réécrites ; rien n'est
    # enregistré dans le plan, la vidéo part à part (reel-<id>-trial) et ne touche ni au Sheet ni à la file
    variante = job.get("variante") if saved else None
    if (job.get("photo") is not None or job.get("autres") or retouche or variante) and saved:  # le plan déjà établi est repris tel quel
        plan = {k: v for k, v in saved.items() if k in ("entite", "scenes", "retire", "modeles_plan", "carte", "rythme")}
    else:
        actu = not info and not job.get("caption", "").lstrip().lower().startswith("le saviez-vous")
        plan = job.get("plan") or analyse(job["caption"], slides, job.get("maj", ""), actu)
        if not job.get("plan"):  # qui a écrit et relu ce plan : gardé avec lui, jusqu'au montage après le choix de la photo
            plan["modeles_plan"] = list(MODELES)
    if plan.get("retire"):  # slide dont le chiffre doublonnait l'accroche
        slides = [p for k, p in enumerate(slides) if k not in plan["retire"]]
        n = len(slides)
    step("analyse Gemini terminée")
    if retouche:  # titre et/ou photo de couverture imposés depuis Telegram ; le reste du plan ne change pas
        base = dict(saved or plan)
        if job.get("accroche"):  # version 1, 2 ou 3 proposée sous l'aperçu (accroches.py)
            lst, k = base.get("accroches") or [], int(job["accroche"])
            if 1 <= k <= len(lst):
                plan["scenes"][0].update({c: lst[k - 1].get(c, "") for c in ("kicker", "avant", "chiffre", "titre", "phrase")})
                base["scenes"], base["accroche_choisie"] = plan["scenes"], k
        if job.get("titre_couv"):
            plan["scenes"][0]["titre"] = job["titre_couv"].strip()
            base["scenes"] = plan["scenes"]
        if job.get("photo_perso"):
            from render_slides import photo_telegram
            pp = job["photo_perso"]
            c = {"url": photo_telegram(pp["file_id"], f"photo-{job['id']}-{int(time.time())}"), "credit": pp.get("credit", ""),
                 "label": "Photo envoyée sur Telegram", "logo": False}
            base["photo_candidats"] = [c] + [x for x in base.get("photo_candidats", []) if x.get("url") != c["url"]]
            job["photo"] = 1
        base["montage"] = None
        PC.save_plan(job["id"], base)
        saved = base
        job.pop("mode", None)
    if variante:
        import copy
        plan = copy.deepcopy(plan)
        for s_, o in zip(plan["scenes"], variante.get("scenes") or []):
            if o:
                s_.update(o)
        job.pop("mode", None)
        saved = {k: v for k, v in saved.items() if k != "montage"}
    en_cours = bool((saved or {}).get("montage"))
    if en_cours and (job.get("photo") is not None or job.get("autres")):  # montage : choix image par image
        r = etape_montage(job, saved, PC)
        if r is not None:
            return {**r, "verification_photos": PHOTO_LOG}
        saved = PC.load_plan(job["id"])
    if job.get("mode") == "choix" and not (en_cours and job.get("autres")):  # 1er passage : l'administrateur choisit la photo sur Telegram
        vus = (saved or {}).get("photo_vus", []) if job.get("autres") else []
        cands = cover_candidates(plan.get("entite") or {}, job.get("caption", ""), 4, vus, bool(job.get("autres")))
        if not cands and not job.get("autres"):  # recherche élargie, avec le même classement exigeant
            cands = cover_candidates(plan.get("entite") or {}, job.get("caption", ""), 4, vus, True)
        ent0 = plan.get("entite") or {}
        if not info and ent0.get("type") != "personne":  # illustration IA en dernier choix (sujet, pas une personne)
            ia = ia_candidat(ent0.get("illustration", ""), job["id"])
            if ia:
                cands = cands[:3] + [ia]
        if not cands and not job.get("autres") and not info:  # rien à la hauteur : couverture graphique, sans photo
            PC.send_text(f"🎨 Aucune photo à la hauteur pour « {job.get('titre', '')} » : "
                         "je monte le reel avec la couverture graphique (1 à 2 minutes).")
            job["photo"] = 0
        if info and info.get("photo") and not job.get("autres"):  # portrait : la photo de la couverture en 1er choix
            try:
                rest, cands = cands, [PC.telecharger({"url": info["photo"], "credit": "Photo : Wikimedia Commons",
                                                      "label": "Portrait (Wikipédia)", "logo": False})]
                nomf = lambda u: urllib.parse.unquote(u.split("?")[0].rsplit("/", 1)[-1]).split("px-")[-1]
                cands += [c for c in rest if nomf(c["url"]) != nomf(info["photo"])][:3]  # pas deux fois la même photo
            except Exception as e:
                print("portrait : photo indisponible :", e, file=sys.stderr)
        acteurs = [] if info or job.get("autres") else montage_acteurs(plan)
        if acteurs:  # plusieurs acteurs : on choisit d'abord l'image de chacun, puis on monte
            try:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=3) as ex:
                    par = list(ex.map(lambda a: candidats_acteur(a, job.get("caption", "")), acteurs))
                garde = [(a, c) for a, c in zip(acteurs, par) if c]
                if len(garde) >= 2:
                    acteurs, par = [a for a, _ in garde], [c for _, c in garde]
                    PC.save_plan(job["id"], {**plan, "photo_vus": [c["url"] for c in cands],
                                             "photo_candidats": [{k: c.get(k) for k in CLES} for c in cands],
                                             "montage": {"acteurs": acteurs, "etape": 0, "choix": [],
                                                         "cands": [[{k: c.get(k) for k in CLES} for c in l] for l in par]}})
                    PC.send_choice(job["id"], job.get("titre", ""), par[0], question=_question(acteurs, 0), sans_montage=True)
                    step("montage : choix de la 1re image envoyé")
                    return {"choix": len(par[0]), "montage": [a["nom"] for a in acteurs], "verification_photos": PHOTO_LOG}
            except Exception as e:
                print("montage impossible :", e, file=sys.stderr)
        step(f"{len(cands)} photos candidates")
        if cands:
            # « Autres photos » : elles s'ajoutent aux précédentes (numéros à la suite), dont les boutons restent valables
            avant = (saved or {}).get("photo_candidats", []) if job.get("autres") else []
            cands = cands[:PC.MAX_PHOTOS - len(avant)]
            if not cands:
                PC.send_text(f"🤷 Déjà {len(avant)} photos proposées pour « {job.get('titre', '')} ». Choisis parmi elles (« 📸 Revoir les photos ») ou envoie la tienne.")
                return {"choix": 0}
            PC.save_plan(job["id"], {**plan, "photo_vus": vus + [c["url"] for c in cands], "photo_candidats": avant + [
                {k: c.get(k) for k in CLES} for c in cands]})
            PC.send_choice(job["id"], job.get("titre", ""), cands, debut=len(avant))
            return {"choix": len(cands), "verification_photos": PHOTO_LOG}
        if job.get("autres"):  # rien de nouveau : on le dit, les boutons précédents restent valables
            PC.send_text(f"🤷 Pas d'autres photos convenables pour « {job.get('titre', '')} ». Choisis parmi les précédentes.")
            return {"choix": 0}
    fs = job.get("scene_maj")  # actualisation : la scène 2 affiche et dit le cours en direct, quoi que l'IA ait proposé
    if fs and len(plan["scenes"]) > 2:
        s1 = plan["scenes"][1]
        s1.update({"chiffre": fs["chiffre"], "kicker": fs["kicker"], "entite_wikipedia": ""})
        if fs["mots"] not in s1.get("phrase", "").lower():
            s1.update({"phrase": fs["phrase"], "titre": fs["titre"]})
    for s_ in plan["scenes"]:  # vocabulaire du compte : jamais « Cisjordanie », toujours « Judée-Samarie »
        for k_ in ("kicker", "titre", "texte", "phrase", "avant"):
            if isinstance(s_.get(k_), str):
                s_[k_] = re.sub(r"(?i)\bcisjordanie\b", "Judée-Samarie", re.sub(r"\bCISJORDANIE\b", "JUDÉE-SAMARIE", s_[k_]))
    # Contrôle des nombres sur le plan tel qu'il sera monté (retouches comprises), sans réécriture : ce qui reste
    # part sur Telegram sous l'aperçu (notify.py lit alertes.txt). Pas pour la version à suspense, qui cache exprès.
    alertes = [] if variante else controler(plan["scenes"], job.get("caption", ""), corriger=False)
    try:
        Path(out).with_name("alertes.txt").write_text("\n".join(alertes), encoding="utf-8")
    except Exception as e:
        print("alertes non écrites :", e, file=sys.stderr)
    scenes, ent = plan["scenes"], plan.get("entite") or {}
    phrases = [s["phrase"] for s in scenes]

    def photos():  # recherche et contre-vérification des photos
        photo, choisie = None, (saved or {}).get("photo_choisie", "")
        if job.get("photo") is not None:  # numéro choisi sur Telegram (0 = sans photo)
            n, lst = int(job["photo"]), (saved or {}).get("photo_candidats", [])
            choisie = lst[n - 1] if 1 <= n <= len(lst) else None
            PC.save_plan(job["id"], {**(saved or plan), "photo_choisie": choisie})
        if choisie:  # photo validée (y compris lors d'une actualisation de dernière minute)
            # Navigateur puis proxy d'images en secours : la photo Kan choisie le 23/12 était refusée (403) aux serveurs GitHub
            photo = photo_dict(PC.telecharger({**choisie, "url": _url_sure(choisie["url"])}))
        elif choisie == "":  # aucune validation enregistrée : choix automatique
            photo = cover_photo(ent, job.get("caption", ""))
        if photo:
            photo["nom"] = (choisie or {}).get("nom") or (ent.get("nom", "") if ent.get("type", "aucune") != "aucune" else "")
        for s in scenes[1:-1]:
            w = s.get("entite_wikipedia", "")
            if w and w != ent.get("wikipedia"):
                s["photo"] = wiki_photo(w, w, s.get("titre", "") + " — " + job.get("caption", ""))
        step("photos vérifiées")
        return photo

    def voix():  # synthèse vocale, accélération, silences retirés
        raw = tmp / "voice_raw.wav"
        tts("\n\n".join(phrases), raw)
        v = tmp / "voice.wav"
        # Rythme rapide (plan["rythme"] = "rapide", ex. compte à rebours de 10 scènes) : la voix de synthèse laisse 1 à 2 s
        # de silence entre les phrases ; on les ramène à 0,3 s (assez pour repérer le début de chaque phrase)
        rapide = (plan.get("rythme") or (saved or {}).get("rythme")) == "rapide"
        court = ",silenceremove=stop_periods=-1:stop_duration=0.3:stop_silence=0.3:stop_threshold=-45dB" if rapide else ""
        run(["-y", "-i", str(raw), "-af", f"atempo={SPEED},silenceremove=start_periods=1:start_threshold=-45dB{court},"
             "areverse,silenceremove=start_periods=1:start_threshold=-45dB,areverse", "-ar", "48000", str(v)])
        step("voix prête" + (" (rythme rapide)" if rapide else ""))
        return v

    def autres_accroches():  # versions 2 et 3 (Mistral, Opus), proposées sous l'aperçu ; une seule fois par reel
        if (variante or info or not job.get("id") or (saved or {}).get("accroches") or not os.environ.get("CLOUDINARY_API_KEY")
                or job.get("caption", "").lstrip().lower().startswith("le saviez-vous")
                or scenes[0].get("kicker", "").strip().upper() == "DEALS DE LA SEMAINE"):
            return []
        try:
            import accroches
            alts = accroches.proposer(job.get("titre", ""), job.get("caption", ""))
            step(f"{len(alts)} accroches de plus")
            return alts
        except Exception as e:
            print("accroches non proposées :", e, file=sys.stderr)
            return []

    # Les photos, la voix et les autres accroches ne dépendent pas les unes des autres : on les prépare en même temps
    with ThreadPoolExecutor(max_workers=3) as ex:
        f_photo, f_voice, f_acc = ex.submit(photos), ex.submit(voix), ex.submit(autres_accroches)
        photo, voice, alts = f_photo.result(), f_voice.result(), f_acc.result()
    if alts:
        s0 = scenes[0]
        versions = [{**{c: s0.get(c, "") for c in ("kicker", "avant", "chiffre", "titre", "phrase")}, "modele": "plan"}] + alts
        try:
            PC.save_plan(job["id"], {**(PC.load_plan(job["id"]) or {}), "accroches": versions})
            Path(out).with_name("accroches.json").write_text(json.dumps({"titre": job.get("titre", ""), "versions": versions},
                                                                         ensure_ascii=False), encoding="utf-8")
        except Exception as e:
            print("accroches non enregistrées :", e, file=sys.stderr)
    if variante and variante.get("sans_nom") and photo:  # parcours : le nom n'apparaît qu'à la révélation
        photo["nom"] = ""
    (tmp / "plan.json").write_text(json.dumps({**plan, "verification_photos": PHOTO_LOG}, ensure_ascii=False, indent=1,
                                              default=lambda o: None), encoding="utf-8")
    dur_voice = wav_duration(voice)
    reperes = reperes_phrases(phrases, voice, dur_voice) if len(phrases) > 2 else None
    cuts = [LEAD + c for c in boundaries(phrases, voice, dur_voice, reperes)]
    step("coupes calées sur les repères de Gemini" if reperes else "coupes au prorata des phrases")
    total = LEAD + dur_voice + TAIL
    # Scène trop brève pour être lue (top 10 du 30/12/2026 : le n° 8 restait 1 s à l'écran) : alerte sous l'aperçu
    bornes = [0.0] + cuts + [total]
    breves = [i + 1 for i in range(len(bornes) - 2) if bornes[i + 1] - bornes[i] < 1.5]
    if breves and not variante:
        try:
            f = Path(out).with_name("alertes.txt")
            prec = f.read_text(encoding="utf-8").strip() if f.exists() else ""
            f.write_text((prec + "\n" if prec else "") + "montage : scène " + ", ".join(map(str, breves))
                         + " affichée moins d'1,5 s (voix décalée ?), à revoir avant de programmer", encoding="utf-8")
        except Exception as e:
            print("alerte de durée non écrite :", e, file=sys.stderr)

    video = tmp / "video.mp4"
    serie = "portrait" if info else "savoir" if job.get("caption", "").lstrip().lower().startswith("le saviez-vous") else "actu"
    if serie != "actu":  # habillage et sur-titre de la série, reconnaissables dès la première image
        scenes[0]["kicker"] = "PORTRAIT" if serie == "portrait" else "LE SAVIEZ-VOUS ?"
    layout = layout_ab(job.get("id")) if serie == "actu" and photo and not photo.get("logo") else "A"
    plan["layout"] = layout
    if job.get("id") and (layout == "B" or layout_ab(job.get("id")) != "A" or _ab_actif()) and os.environ.get("CLOUDINARY_API_KEY"):
        try:  # noté dans le plan sauvegardé : le rapport des accroches compare A et B
            PC.save_plan(job["id"], {**(PC.load_plan(job["id"]) or {}), "layout": layout})
        except Exception as e:
            print("layout non enregistré :", e, file=sys.stderr)
    frames_to_video(scenes, photo, cuts, total, video, serie, layout, plan.get("carte") or (saved or {}).get("carte"))
    step("animation filmée")

    # Son : voix + fond musical qui s'efface sous la voix + whoosh à chaque transition
    music = Path(__file__).with_name("music.mp3")
    if not music.exists():
        music = tmp / "beat.wav"
        make_beat(music, total)
    lead_ms = int(LEAD * 1000)
    filters = [f"[1:a]adelay={lead_ms}|{lead_ms},apad,atrim=0:{total:.3f},asplit=2[voice][key]",
               f"[2:a]aloop=loop=-1:size=2000000000,atrim=0:{total:.3f},volume={MUSIC_VOL},"
               f"afade=t=out:st={total - 1.0:.3f}:d=1.0[bed]",
               "[bed][key]sidechaincompress=threshold=0.02:ratio=6:attack=15:release=350[duck]"]
    mix = ["[voice]", "[duck]"]
    for j, c in enumerate(cuts):
        ms = int(max(0, c - 0.25) * 1000)
        filters.append(f"anoisesrc=d=0.5:c=pink:r=48000:a=0.6,highpass=f=400,lowpass=f=7000,"
                       f"afade=t=in:d=0.25:curve=exp,afade=t=out:st=0.25:d=0.25,volume=0.3,adelay={ms}[w{j}]")
        mix.append(f"[w{j}]")
    filters.append("".join(mix) + f"amix=inputs={len(mix)}:normalize=0:duration=first,"
                   f"atrim=0:{total:.3f},loudnorm=I=-14:TP=-1.5,aformat=channel_layouts=stereo[a]")
    run(["-y", "-i", str(video), "-i", str(voice), "-i", str(music), "-filter_complex", ";".join(filters),
         "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
         "-movflags", "+faststart", "-t", f"{total:.3f}", str(out)])
    step("son mixé, reel terminé")
    return {"duree": round(total, 1), "scenes": n, "coupes": [round(c, 2) for c in cuts],
            "entite": ent, "photo": photo and photo.get("page"), "phrases": phrases, "plan": str(tmp / "plan.json"),
            "modeles_plan": plan.get("modeles_plan"), "modeles": MODELES, "alertes": alertes}


if __name__ == "__main__":
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    print(json.dumps(render(job, sys.argv[2]), ensure_ascii=False))

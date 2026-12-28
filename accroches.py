"""Accroches de couverture supplémentaires, écrites par d'autres modèles que Gemini (via Mammouth AI).

Test à l'aveugle du 28/12/2026 sur 10 posts : aucun modèle ne gagne nettement (Opus 2, Mistral 2, Gemini Flash Lite 2,
Sonnet 1, GPT 1, Haiku 1) ; chacun trouve parfois la meilleure. D'où 3 versions par reel, que l'administrateur choisit
sur Telegram : 1 = celle du plan (Gemini), 2 = Mistral Large, 3 = Claude Opus. Coût ≈ 2,5 centimes par reel.
Variable : MAMMOUTH_API_KEY (sans elle, ou si les modèles échouent, rien n'est proposé et le reel part tel quel).
"""
import json, os, re, sys, urllib.request
from concurrent.futures import ThreadPoolExecutor

URL = "https://api.mammouth.ai/v1/chat/completions"
# Chaque version a son modèle, puis un relais si le premier échoue
MODELES = [["mistral-large-4", "claude-sonnet-5-6"], ["claude-opus-5-6", "gpt-6.2-sol"]]
CLES = ("kicker", "avant", "chiffre", "titre", "phrase")
TITRE_MAX = 50

CONSIGNE = """Tu écris l'accroche de couverture d'un reel Instagram de @bizhakesef, média d'information en français sur l'économie israélienne (ton journalistique neutre, factuel). Public : des francophones en France, Belgique, Suisse, Canada et Israël, qui ne connaissent pas forcément les sociétés israéliennes. Le spectateur décide en moins de 3 secondes de rester ou de passer.

Tu rends UNIQUEMENT un objet JSON : {"kicker": "...", "avant": "...", "chiffre": "...", "titre": "...", "phrase": "..."}
- kicker : le sujet précis en 1 à 3 mots en capitales (« TVA », « ISRAEL RAILWAYS »), jamais une rubrique (« ENTREPRISES », « MACRO »).
- chiffre : le nombre le plus frappant, court, avec unité (« 300 M$ », « +60 % », « 19 % »), affiché en très grand ; "" s'il n'y en a pas.
- avant : un nombre de comparaison seulement si la source oppose vraiment deux valeurs de la même grandeur (« 18 % » → « 19 % ») ; sinon "".
- titre : 50 caractères maximum, une phrase complète avec un verbe, qui se comprend seule en une seconde et dit ce que signifie le chiffre ; elle ne répète pas le chiffre. Jamais de renvoi vague au chiffre affiché (« ce montant », « ce prix », « ce niveau », « autant de… ») : le titre nomme l'objet (le salaire, la TVA, le litre d'essence).
- phrase : la voix off des 3 premières secondes, 5 à 9 mots, qui commence directement par le fait, nombres écrits en toutes lettres comme ils se prononcent.

Ce qui retient le mieux sur ce compte, dans l'ordre : l'effet concret pour les gens (prix, salaire, impôt, emploi) ; un contraste ; une personne singulière ; une marque connue en France ; un montant en millions ou milliards rattaché à ce que le public connaît. Une société inconnue du public se présente par ce qu'elle fait (« un équipementier du char Merkava »), jamais par son seul nom.
Quand le sujet a un nom que le public connaît (une marque, une société, une personne, une ville, la Bourse de Tel-Aviv, la TVA), ce nom ouvre le titre et la phrase : le spectateur sait de quoi il s'agit dès le premier mot.
Quand l'information est un CLASSEMENT (top, palmarès, « les 5 villes où… »), l'accroche l'annonce comme tel (« Le top 5 des villes où l'on gagne le plus »), sans donner d'avance le n°1 : le spectateur reste pour le découvrir.
Interdits : une question ; « Voici », « Selon » ; tutoyer ou vouvoyer le spectateur (« vos achats ») ; une institution comme sujet grammatical quand on peut mettre en sujet ce qui change pour les gens ; le jargon ; tout qualificatif absent de la source (« historique », « choc », « massif ») ; tout fait, chiffre ou sens (qui gagne, qui paie) qui n'est pas dans la source. Le chiffre affiché doit être celui dont parle le titre. Écris « Judée-Samarie », jamais « Cisjordanie »."""


def _nombres(t):
    t = re.sub(r"(?<=\d)[\s\u00a0\u202f.](?=\d{3}\b)", "", t or "")
    return {x.replace(",", ".").rstrip("0").rstrip(".") if "," in x or "." in x else x for x in re.findall(r"\d+(?:[.,]\d+)?", t)}


def _appel(modele, texte):
    body = {"model": modele, "max_tokens": 16000,
            "messages": [{"role": "system", "content": CONSIGNE}, {"role": "user", "content": texte}]}
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), headers={
        "Authorization": "Bearer " + os.environ["MAMMOUTH_API_KEY"], "Content-Type": "application/json",
        "User-Agent": "bizhakesef-reels/1.0"})  # Cloudflare refuse l'agent Python par défaut (erreur 1010)
    with urllib.request.urlopen(req, timeout=240) as r:
        d = json.load(r)
    m = re.search(r"\{.*\}", d["choices"][0]["message"].get("content") or "", re.S)
    if not m:
        raise ValueError("pas de JSON")
    return json.loads(m.group(0))


def valide(a, source):
    """Accroche utilisable : champs présents, titre court, et chaque nombre affiché présent dans la source."""
    if not isinstance(a, dict) or not all(isinstance(a.get(k, ""), str) for k in CLES):
        return None
    a = {k: re.sub(r"(?i)\bcisjordanie\b", "Judée-Samarie", a.get(k, "").strip()) for k in CLES}
    a["titre"] = a["titre"].rstrip(".")
    if not a["titre"] or not a["phrase"] or len(a["titre"]) > TITRE_MAX or "?" in a["titre"] + a["phrase"]:
        return None
    if not (_nombres(a["chiffre"] + " " + a["avant"]) <= _nombres(source)):
        return None
    return a


def _version(modeles, texte, source):
    for m in modeles:
        try:
            a = valide(_appel(m, texte), source)
            if a:
                return {**a, "modele": m}
            print(f"accroche {m} : refusée (titre trop long, question ou nombre absent de la source)", file=sys.stderr)
        except Exception as e:
            print(f"accroche {m} : {e}", file=sys.stderr)
    return None


def proposer(titre, caption):
    """Deux accroches de plus (versions 2 et 3), ou [] si la clé manque. Une version qui échoue est simplement omise."""
    if not os.environ.get("MAMMOUTH_API_KEY"):
        return []
    texte = f"Titre de travail : {titre}\n\nARTICLE (légende rédigée à partir de la source) :\n{caption}"
    source = f"{titre} {caption}"
    with ThreadPoolExecutor(max_workers=len(MODELES)) as ex:
        res = list(ex.map(lambda ms: _version(ms, texte, source), MODELES))
    vus, out = set(), []
    for a in res:
        if a and a["titre"].lower() not in vus:
            vus.add(a["titre"].lower())
            out.append(a)
    return out


def message(titre, versions):
    """Texte du message Telegram : les versions numérotées, la 1 étant celle du reel envoyé."""
    lignes = [f"🎯 Accroches pour le reel « {titre} »", ""]
    for i, a in enumerate(versions, 1):
        ch = (a["avant"] + " → " if a.get("avant") else "") + a.get("chiffre", "")
        lignes += [f"{i}.{' (dans la vidéo)' if i == 1 else ''} [{a.get('kicker', '')}] {ch}".rstrip(),
                   f"   {a['titre']}", f"   🎙️ « {a['phrase']} »", ""]
    lignes.append("Choisis une version : je refais le montage avec elle (2 à 3 minutes). Ce message reste valable : tu peux revenir à la 1.")
    return "\n".join(lignes)

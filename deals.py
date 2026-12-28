"""« Les deals de la semaine » : reel du mardi 9 h, en compte à rebours, qui regroupe les rachats, levées de fonds et
valorisations de la semaine (sociétés israéliennes), au lieu de les publier un par un.

Pourquoi (décision du 15/12/2026) : un rachat entre sociétés inconnues du public, publié seul, fait 67 à 79 % de skip ;
regroupés en compte à rebours (« 5 deals cette semaine, le plus gros pèse… »), ils promettent quelque chose dès la
première seconde, et le plus gros deal, gardé pour la fin, retient jusqu'au bout.

Lancé le lundi matin par le relais Cloudflare (repository_dispatch « deals »), qui lui passe les posts mis de côté avec
le bouton « 🤝 Deals de la semaine » (variable JOB : {"posts": [{"id", "titre", "caption", "source", "verif"}]}) :
  1. Gemini rédige le plan du reel uniquement à partir de ces posts (rien de mémoire) ;
  2. s'il y a moins de 3 deals, rien n'est publié cette semaine (message sur Telegram) ;
  3. sinon le plan est enregistré (Cloudinary) et le relais reçoit « DEALS|id|données » : il crée la ligne du Sheet et
     lance le montage ; l'aperçu arrive sur Telegram comme pour tout reel (programmer, retoucher, rejeter).
     Programmé, le reel part mardi à 9 h (rendez-vous réservé à la série).

Usage :
  python deals.py              -> production
  JOB='{"apercu": true, ...}'  -> maquette : le reel est monté ici et envoyé sur Telegram, sans ligne ni publication
"""
import base64, datetime as dt, json, os, tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

IL = ZoneInfo("Asia/Jerusalem")
KICKER = "DEALS DE LA SEMAINE"  # reconnu par la file de publication (colonne F) : rendez-vous du mardi 9 h
FIN = "Suivez Bizhakesef : les deals de la semaine, chaque mardi."
MAX_DEALS = 5

SCHEMA = {
    "type": "object",
    "properties": {
        "deals": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "nature": {"type": "string", "enum": ["RACHAT", "LEVÉE"]},
            "montant": {"type": "string"}, "jusqua": {"type": "boolean"}, "montant_oral": {"type": "string"}, "montant_m_usd": {"type": "number"}, "titre": {"type": "string"},
            "texte": {"type": "string"}, "phrase": {"type": "string"}, "wikipedia": {"type": "string"},
            "legende": {"type": "string"}, "verification": {"type": "string"}},
            "required": ["id", "nature", "montant", "jusqua", "montant_oral", "montant_m_usd", "titre", "texte", "phrase", "wikipedia", "legende", "verification"]}},
    },
    "required": ["deals"],
}

PROMPT = """Tu es le rédacteur en chef de @bizhakesef, un média Instagram d'information en français sur l'économie israélienne. Ton : factuel, précis, neutre, sans sensationnalisme, sans tutoiement, sans question, sans conseil financier ni prévision.

Tu prépares le reel « Les deals de la semaine » : un compte à rebours des rachats et levées de fonds de la semaine, à partir UNIQUEMENT des posts ci-dessous. Le public est francophone et ne connaît pas la plupart de ces sociétés.

Règles :
- Un deal par post, au plus """ + str(MAX_DEALS) + """ (les plus gros montants). `id` = l'identifiant du post.
- Uniquement les faits des posts : aucun chiffre, nom ou date ajouté de mémoire. Un rachat seulement envisagé ou en négociation se dit comme tel (« visée par », « en négociation », « jusqu'à »), jamais comme conclu. Un montant « jusqu'à » ou estimé garde cette nuance.
- `montant` : l'argent réellement en jeu, recopié tel quel du post, à la française (400 M$, 1,2 Md$, 34 M$ ; les shekels toujours en ₪ après le nombre, « 200 M₪ », jamais « NIS ») : le prix du rachat, ou le montant levé. JAMAIS une valorisation (une société « valorisée 1 Md$ » qui lève 100 M$ : le montant est 100 M$, la valorisation va dans `texte`). Le chiffre seul, sans mot : pour une fourchette ou un montant « jusqu'à », le haut de la fourchette (« 400 M$ ») et `jusqua` à true ; sinon `jusqua` à false. `montant_oral` : ce montant tel qu'il se prononce, nuance comprise (« jusqu'à cent trente millions de dollars »). `montant_m_usd` : le même montant en millions de dollars, pour le classement (convertis approximativement les shekels et euros si besoin).
- `nature` : RACHAT ou LEVÉE (levée de fonds).
- `titre` (45 caractères maximum, avec un verbe, montants en chiffres comme dans `montant`, jamais en lettres) : l'acheteur ou l'investisseur d'abord s'il est connu en France (« CrowdStrike s'offre Novee »), sinon ce que fait la société avant son nom (« Une pépite du quantique lève 34 M$ »).
- `texte` (70 caractères maximum) : ce que fait la société, concrètement (« cybersécurité des identités pour les entreprises »).
- `phrase` (voix off, 8 à 14 mots) : le deal, avec `montant_oral` repris mot pour mot (nuance « jusqu'à » ou « en négociation » comprise), nombres en toutes lettres comme ils se prononcent.
- `wikipedia` : titre exact de la page Wikipédia anglaise de l'acheteur s'il est connu (pour son logo), sinon "".
- `legende` : une phrase de 200 caractères maximum pour la légende Instagram, montants en chiffres comme dans `montant` (« 550 M$ »), jamais en lettres. `verification` : « <montant> ← <extrait exact du post> ».
Pas d'emoji.

POSTS MIS DE CÔTÉ CETTE SEMAINE :
"""


def rediger(posts):
    import render_reel as R
    txt = "\n\n".join(f"[id {p['id']}] {p['titre']}\nSource : {p.get('source', '')}\n{p['caption']}\nVérification : {p.get('verif', '')}"
                      for p in posts)
    d = R.first_ok(R.TEXT_MODELS, {"contents": [{"parts": [{"text": PROMPT + txt}]}],
                                   "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": SCHEMA}})
    out = json.loads("".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"] if not p.get("thought")))
    ids = {p["id"] for p in posts}
    vus, deals = set(), []
    for x in out["deals"]:  # un deal par post, et seulement des posts fournis
        if x["id"] in ids and x["id"] not in vus:
            vus.add(x["id"])
            for k in ("montant", "titre", "texte", "legende"):  # jamais « NIS » à l'écran ni en légende
                x[k] = R.shekel_avant(x[k])
            deals.append(x)
    out["deals"] = sorted(sorted(deals, key=lambda x: -x["montant_m_usd"])[:MAX_DEALS], key=lambda x: x["montant_m_usd"])
    # Couverture calculée, pas rédigée : elle annonce exactement le deal qui clôt le compte à rebours
    if out["deals"]:
        n, top = len(out["deals"]), out["deals"][-1]
        nb = {3: "Trois", 4: "Quatre", 5: "Cinq"}.get(n, str(n))
        m = ("jusqu'à " if top.get("jusqua") else "") + top["montant"]
        out["titre_couverture"] = f"{n} deals israéliens, le plus gros pèse {m}"
        if len(out["titre_couverture"]) > 50:
            out["titre_couverture"] = f"{n} deals, le plus gros pèse {m}"
        out["phrase_couverture"] = f"{nb} deals israéliens cette semaine : le plus gros pèse {top['montant_oral']}."
        out["chiffre_couverture"] = top["montant"]
    return out


def insec(t):  # espace insécable avant l'unité : « 400 M$ » ne se coupe jamais en fin de ligne
    import re
    return re.sub(r"(\d) (M\$|Md\$|M₪|Md₪|M€|Md€|%)", "\\1\u00a0\\2", t)


def plan_reel(out):
    n = len(out["deals"])
    vide = {"nom": "", "wikipedia": "", "type": "aucune", "recherche_photo": "", "theme_photo": "", "illustration": "",
            "site": "", "vedette": "", "vedette_he": ""}
    scene = lambda **k: {"phrase": "", "kicker": "", "titre": "", "texte": "", "chiffre": "", "avant": "", "tendance": "neutre",
                         "garder": "", "entite_wikipedia": "", "emoji": "", **k}
    scenes = [scene(kicker=KICKER, titre=insec(out["titre_couverture"][:50]), chiffre=out["chiffre_couverture"][:12],
                    phrase=out["phrase_couverture"])]
    for k, x in enumerate(out["deals"]):  # du plus petit au plus gros : le plus gros deal clôt le compte à rebours
        scenes.append(scene(kicker=f"{n - k}/{n} · {x['nature']}", chiffre=x["montant"][:12], titre=insec(x["titre"][:50]),
                            texte=x["texte"][:80], phrase=x["phrase"], entite_wikipedia=x.get("wikipedia", "")))
    scenes.append(scene(phrase=FIN, titre="Les deals de la semaine, chaque mardi"))
    return {"entite": {**vide, "nom": "Les deals de la semaine"}, "acteurs": [], "scenes": scenes}


def contenu(out, posts):
    par_id = {p["id"]: p for p in posts}
    sources = sorted({par_id[x["id"]].get("source") for x in out["deals"] if par_id[x["id"]].get("source")})
    caption = (f"{out['titre_couverture']} 🤝\n\n"
               + "\n".join(f"▪️ {x['legende']}" for x in reversed(out["deals"]))
               + "\n\n📌 Enregistrez ce reel pour retrouver les deals de la semaine.\n"
               "Suivez @bizhakesef : « Les deals de la semaine » revient chaque mardi.\n"
               + (f"📰 Sources : {', '.join(sources)}" if sources else ""))
    verif = "\n".join(f"• {par_id[x['id']]['titre']} : {x['verification']}" for x in out["deals"])
    tags = "#EconomieIsraelienne #StartupNation #TechIsrael #Israel #Rachats"
    return {"titre": out["titre_couverture"][:120], "caption": caption.strip(), "tags": tags, "verif": verif,
            "source": ", ".join(sources) or "bizhakesef", "ids": [x["id"] for x in out["deals"]]}


def main():
    import photo_choice as PC
    job = json.loads(os.environ.get("JOB") or "{}")
    posts, apercu = job.get("posts") or [], bool(job.get("apercu"))
    if len(posts) < 3:
        PC.send_text(f"🤝 « Les deals de la semaine » : seulement {len(posts)} deal(s) mis de côté cette semaine, pas de reel ce mardi. "
                     "Les deals mis de côté restent pour la semaine prochaine.")
        return
    out = rediger(posts)
    if len(out["deals"]) < 3:
        PC.send_text(f"🤝 « Les deals de la semaine » : seulement {len(out['deals'])} deal(s) exploitable(s), pas de reel ce mardi.")
        return
    plan, c = plan_reel(out), contenu(out, posts)
    print(json.dumps(plan, ensure_ascii=False, indent=1), "\n\n", c["caption"], "\n\n", c["verif"])
    now = dt.datetime.now(IL)
    jid = now.strftime("%Y%m%d%H%M%S")
    if apercu:  # maquette : montée ici, envoyée sur Telegram, sans ligne dans le Sheet
        import render_reel as R
        video = Path(tempfile.mkdtemp()) / "deals.mp4"
        R.render({"id": "", "titre": c["titre"], "caption": c["caption"], "slides": [], "plan": plan}, video)
        import notify
        print("maquette :", notify.upload_video(str(video), "deals-maquette"))
        PC._tg("sendVideo", {"chat_id": os.environ["ADMIN_CHAT_ID"].strip(),
                             "caption": f"🧪 MAQUETTE, ne sera pas publiée : « Les deals de la semaine »\n\n{c['caption']}"[:1024]},
               {"video": ("deals.mp4", video.read_bytes(), "video/mp4")})
        PC.send_text(f"🧪 Vérification des montants :\n{c['verif']}"[:4096])
        return
    PC.save_plan(jid, plan)  # le montage reprend ce plan tel quel (et les retouches de couverture aussi)
    import notify
    donnees = {k: c[k] for k in ("titre", "caption", "tags", "verif", "source", "ids")}
    notify.tell_make(f"DEALS|{jid}|" + base64.b64encode(json.dumps(donnees, ensure_ascii=False).encode()).decode())


if __name__ == "__main__":
    main()

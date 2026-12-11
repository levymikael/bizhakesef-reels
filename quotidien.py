"""« Ce qui change pour vous » : carrousel du jeudi soir (21 h 15), qui reprend les changements concrets de la semaine
pour la vie des gens en Israël (prix, impôts, salaires, congés, logement, shekel…), à partir des posts déjà publiés.

Lancé le jeudi matin par le relais Cloudflare (repository_dispatch « quotidien »), qui lui passe les posts d'actualité
publiés depuis 7 jours (variable JOB : {"posts": [{"id", "titre", "caption", "source"}]}) :
  1. Gemini choisit 3 à 5 changements concrets, uniquement à partir de ces posts (rien de mémoire) ;
  2. s'il y en a moins de 3, rien n'est publié cette semaine (message sur Telegram) ;
  3. sinon les slides sont rendues, hébergées chez Cloudinary, et envoyées au relais (« SEMAINE|id|données », avec ce
     sur-titre) : le relais crée la ligne du Sheet et demande l'approbation sur Telegram. Approuvé, le post part jeudi à
     21 h 15 (priorité sur l'actualité de ce créneau).

Usage :
  python quotidien.py            -> production
  python quotidien.py --apercu   -> aperçu « MAQUETTE » sur Telegram, sans ligne dans le Sheet ni publication
"""
import base64, datetime as dt, json, os, sys, tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

IL = ZoneInfo("Asia/Jerusalem")
KICKER = "CE QUI CHANGE POUR VOUS"  # reconnu par la file de publication (colonne F) : priorité au créneau du jeudi 21 h 15
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]

SCHEMA = {
    "type": "object",
    "properties": {
        "pertinent": {"type": "boolean"},
        "raison_si_non_pertinent": {"type": "string"},
        "titre_couverture": {"type": "string"},
        "points": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "chiffre": {"type": "string"}, "titre": {"type": "string"}, "texte": {"type": "string"}, "legende": {"type": "string"},
            "verification": {"type": "string"}},
            "required": ["id", "chiffre", "titre", "texte", "legende", "verification"]}},
    },
    "required": ["pertinent", "raison_si_non_pertinent", "titre_couverture", "points"],
}

PROMPT = """Tu es le rédacteur en chef de @bizhakesef, un média Instagram d'information en français sur l'économie israélienne. Ton : factuel, précis, neutre, sans sensationnalisme, sans tutoiement, sans question au lecteur, sans conseil financier ni prévision.

Tu prépares le carrousel hebdomadaire « Ce qui change pour vous » (publié le jeudi soir) : les changements concrets de la semaine pour la vie quotidienne des gens qui vivent en Israël, à partir UNIQUEMENT des posts déjà publiés ci-dessous.

Ce qui compte comme « changement concret » : ce qui modifie ce que les gens paient, gagnent, reçoivent ou peuvent faire — prix et tarifs, impôts et taxes, salaires et congés, aides, logement et loyers, crédit, énergie, transports, consommation (une enseigne qui ouvre, ferme ou change ses conditions), le shekel quand le post dit ce que ça change pour les gens.
N'en fait PAS partie : résultats d'entreprise, rachats et levées de fonds, contrats de défense, bourse, indicateurs macroéconomiques sans effet direct décrit dans le post, portraits, histoire.

Règles :
- Uniquement les faits des posts ci-dessous. Aucun chiffre, aucune date, aucun nom ajouté de mémoire. Si un post annonce une mesure seulement envisagée, dis-le (« projet », « prévu », « à partir du… ») ; ne la présente jamais comme acquise.
- Pour chaque point, dis à qui il s'applique et à partir de quand, si le post le précise.
- Une mesure qui n'est qu'un projet, une proposition ou une étude se dit comme telle dès le `titre` (« Projet : … », « … pourrait … »), pas seulement dans le `texte`.
- Le `chiffre` est recopié tel quel du post (même nombre) ; s'il n'y figure pas, laisse `chiffre` vide.
- Choisis de 3 à 5 points, du plus large (qui concerne le plus de monde) au plus étroit. Un point par post au maximum. `id` = l'identifiant du post utilisé.
- S'il y a moins de 3 changements concrets, mets `pertinent` à false et explique pourquoi dans `raison_si_non_pertinent` : il vaut mieux ne rien publier qu'un carrousel rempli de macroéconomie.
- Montants à la française (45 ₪, 1,5 Md₪, 4 %).

Champs :
- `titre_couverture` : 55 caractères maximum, affirmation qui annonce le contenu sans le promettre plus fort qu'il n'est, et vraie pour TOUS les points (pas « en janvier » si un point n'est pas daté de janvier) ; ex. « Congés, impôts, loyers : ce qui change pour vous ». Pas de question.
- Pour chaque point : `chiffre` (10 caractères maximum, le chiffre qui résume le changement, ou vide), `titre` (40 caractères maximum, le changement lui-même, avec un verbe), `texte` (130 caractères maximum : qui est concerné, à partir de quand, le détail utile), `legende` (une phrase de 200 caractères maximum pour la légende Instagram, qui reprend le point), `verification` (« <chiffre ou fait> ← <extrait exact du post> »).
Pas d'emoji dans les champs.

POSTS PUBLIÉS CETTE SEMAINE :
"""


def periode(fin):
    debut = fin - dt.timedelta(days=6)
    return (f"Semaine du {debut.day} {MOIS[debut.month - 1]} au {fin.day} {MOIS[fin.month - 1]}" if debut.month != fin.month
            else f"Semaine du {debut.day} au {fin.day} {MOIS[fin.month - 1]}")


def rediger(posts):
    import render_reel as R
    texte = "\n\n".join(f"[id {p['id']}] {p['titre']}\n{(p.get('caption') or '')[:1500]}" for p in posts)
    body = {"contents": [{"parts": [{"text": PROMPT + texte}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": SCHEMA}}
    # Modèle le plus solide d'abord (rendez-vous hebdomadaire : la qualité compte plus que la vitesse)
    modeles = ["gemini-flash-latest", "gemini-3.6-flash"] + [m for m in R.TEXT_MODELS if "lite" in m]
    d = R.first_ok(modeles, body)
    out = json.loads("".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"] if not p.get("thought")))
    ids = {p["id"] for p in posts}
    vus, points = set(), []
    for x in out.get("points", []):  # garde-fous : un post réel, une fois, 5 points au plus
        if x.get("id") in ids and x["id"] not in vus:
            vus.add(x["id"])
            points.append(x)
    import re
    norm = lambda t: re.sub(r"[\s\u00a0\u202f]", "", t or "")
    for x in points:  # un chiffre absent du post d'origine n'est pas affiché
        nombres = re.findall(r"\d+(?:[.,]\d+)?", x.get("chiffre") or "")
        src = norm(next(p for p in posts if p["id"] == x["id"]).get("caption")) + norm(
            next(p for p in posts if p["id"] == x["id"])["titre"])
        if not nombres or any(n not in src and n.replace(",", ".") not in src for n in nombres):
            x["chiffre"] = ""
    for x in points:
        x["legende"] = re.sub(r"\s*@bizhakesef\.?", "", x.get("legende") or "").strip()
        # L'extrait cité doit se retrouver dans le post : sinon c'est signalé à l'approbation
        p = next(q for q in posts if q["id"] == x["id"])
        extrait = (x.get("verification") or "").split("←")[-1].strip(" «»\"'.")
        if len(extrait) < 25 or norm(extrait)[:60] not in norm(p.get("caption")) + norm(p["titre"]):
            x["verification"] = f"⚠️ extrait à vérifier dans le post : {x.get('verification')}"
    # Le titre de couverture ne doit pas annoncer un mois que tous les points ne partagent pas
    for m in MOIS:
        if m in out.get("titre_couverture", "").lower() and not all(m in (x["texte"] + x["legende"]).lower() for x in points[:5]):
            out["titre_couverture"] = re.sub(rf"\s*(en|de|dès|à partir de)?\s*{m}", "", out["titre_couverture"], flags=re.I).strip(" :,")
            if not out["titre_couverture"].lower().endswith("pour vous"):
                out["titre_couverture"] += " : ce qui change pour vous" if ":" not in out["titre_couverture"] else ""
    out["points"] = points[:5]
    if len(out["points"]) < 3:
        out["pertinent"] = False
        out["raison_si_non_pertinent"] = out.get("raison_si_non_pertinent") or "moins de 3 changements concrets"
    return out


def contenu(out, posts, fin):
    par_id = {p["id"]: p for p in posts}
    slides = [{"type": "cover", "kicker": KICKER, "titre": out["titre_couverture"][:60], "texte": periode(fin),
               "chiffre": "", "tendance": "neutre"}]
    for x in out["points"]:
        # Couleur neutre : en vert, une hausse de prix aurait l'air d'une bonne nouvelle (vert/rouge = codes de la Bourse)
        slides.append({"type": "point", "kicker": "", "chiffre": x["chiffre"][:12], "tendance": "neutre",
                       "titre": x["titre"], "texte": x["texte"]})
    slides.append({"type": "cta", "kicker": "", "chiffre": "", "tendance": "neutre",
                   "titre": "Ce qui change pour vous, chaque jeudi soir",
                   "texte": "Enregistrez ce post et suivez @bizhakesef pour l'actualité économique d'Israël."})
    sources = sorted({par_id[x["id"]].get("source") for x in out["points"] if par_id[x["id"]].get("source")})
    caption = (f"{out['titre_couverture']} 🗓️\n\n"
               + "\n".join(f"▪️ {x['legende']}" for x in out["points"])
               + "\n\n📌 Enregistrez ce post pour retrouver ces changements.\n"
               "Suivez @bizhakesef : « Ce qui change pour vous » revient chaque jeudi soir.\n"
               + (f"📰 Sources : {', '.join(sources)}" if sources else ""))
    verif = "\n".join(f"• {par_id[x['id']]['titre']} : {x['verification']}" for x in out["points"])
    tags = "#EconomieIsraelienne #VivreEnIsrael #Israel #CeQuiChange"
    return {"titre": out["titre_couverture"][:120], "slides": slides, "caption": caption.strip(), "tags": tags,
            "verif": verif, "source": ", ".join(sources) or "bizhakesef"}


def main():
    apercu = "--apercu" in sys.argv
    import render_slides as RS, photo_choice as PC
    posts = json.loads(os.environ.get("JOB") or "{}").get("posts") or []
    now = dt.datetime.now(IL)
    if len(posts) < 3:
        PC.send_text(f"🗓️ « Ce qui change pour vous » : seulement {len(posts)} post(s) d'actualité publié(s) cette semaine, "
                     "pas de carrousel ce jeudi. L'actualité garde le créneau de 21 h 15.")
        return
    out = rediger(posts)
    if not out["pertinent"]:
        PC.send_text("🗓️ « Ce qui change pour vous » : pas de carrousel ce jeudi "
                     f"({out['raison_si_non_pertinent']}). L'actualité garde le créneau de 21 h 15.")
        return
    c = contenu(out, posts, now.date())
    jid = now.strftime("%Y%m%d%H%M%S")
    job = {"id": jid, "date": now.strftime("%d/%m/%Y"), "source": c["source"], "slides": c["slides"]}
    files = RS.render_all(job, tempfile.mkdtemp())
    print(c["caption"], "\n\n", c["verif"])
    if apercu:
        cap = f"🧪 MAQUETTE, ne sera pas publiée : « {KICKER.capitalize()} »"
        PC._tg("sendMediaGroup", {"chat_id": os.environ["ADMIN_CHAT_ID"].strip(), "media": json.dumps(
            [{"type": "photo", "media": f"attach://p{i}", **({"caption": cap} if i == 0 else {})} for i in range(len(files))])},
            {f"p{i}": (f"p{i}.jpg", Path(f).read_bytes(), "image/jpeg") for i, f in enumerate(files)})
        PC.send_text(f"🧪 Légende de la maquette :\n\n{c['caption']}\n\n{c['tags']}\n\n🔎 {c['verif']}"[:4096])
        return
    import notify
    urls = [RS.upload_image(p, f"quotidien-{jid}-{i + 1}") for i, p in enumerate(files)]
    donnees = {"titre": c["titre"], "caption": c["caption"], "tags": c["tags"], "verif": c["verif"], "urls": urls,
               "kicker": KICKER, "source": c["source"]}
    notify.tell_make(f"SEMAINE|{jid}|" + base64.b64encode(json.dumps(donnees, ensure_ascii=False).encode()).decode())


if __name__ == "__main__":
    main()

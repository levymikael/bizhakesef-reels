"""« La semaine en chiffres » : carrousel du bilan hebdomadaire de la Bourse de Tel-Aviv et du shekel.

Lancé le vendredi après la clôture (déclencheur du relais Cloudflare, repository_dispatch « semaine ») :
  1. relève les chiffres de la semaine : TA-35 et TA-125, plus fortes hausses et baisses parmi les grandes valeurs
     (Yahoo Finance), dollar et euro (taux de référence de la Banque d'Israël), taux directeur (Banque d'Israël) ;
  2. rend les 8 slides, les héberge chez Cloudinary ;
  3. envoie le tout au relais (« SEMAINE|id|données ») : le relais crée la ligne du Sheet et demande l'approbation
     sur Telegram. Approuvé, le post part samedi soir au créneau de sortie de Shabbat (priorité sur l'actualité).
     À partir du 08/01/2027, il entre seul dans la file si anomalies() ne trouve rien (bouton « Bloquer » sur Telegram).

Usage :
  python semaine.py            -> production (ne fait rien si Shabbat commence dans moins de 30 minutes)
  python semaine.py --apercu   -> aperçu « MAQUETTE » sur Telegram, sans ligne dans le Sheet ni publication
"""
import base64, datetime as dt, json, os, re, sys, tempfile, time, urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

IL = ZoneInfo("Asia/Jerusalem")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130 Safari/537.36"}
KICKER = "LA SEMAINE EN CHIFFRES"  # reconnu par la file de publication (colonne F) : priorité au créneau de sortie de Shabbat
INDICES = {"TA-35": "TA35.TA", "TA-125": "^TA125.TA"}
# Grandes valeurs de la Bourse de Tel-Aviv suivies pour les plus fortes hausses et baisses (nom affiché, symbole Yahoo).
# Ce n'est pas la composition officielle du TA-35 : les slides disent « parmi N grandes valeurs suivies ».
VALEURS = {
    "Teva": "TEVA", "Nice": "NICE", "Elbit Systems": "ESLT", "Banque Leumi": "LUMI", "Banque Hapoalim": "POLI",
    "Banque Discount": "DSCT", "Mizrahi Tefahot": "MZTF", "First International": "FIBI", "ICL": "ICL", "Bezeq": "BEZQ",
    "Azrieli": "AZRG", "Delek Group": "DLEKG", "Nova": "NVMI", "Tower Semiconductor": "TSEM", "Ormat": "ORA",
    "Enlight": "ENLT", "Phoenix": "PHOE", "Harel Assurances": "HARL", "Clal Assurances": "CLIS",
    "Migdal Assurances": "MGDL", "BIG": "BIG", "Amot": "AMOT", "Alony-Hetz": "ALHE", "Melisron": "MLSR",
    "Shapir": "SPEN", "NewMed Energy": "NWMD", "OPC Energy": "OPCE", "Strauss": "STRS", "Shufersal": "SAE",
    "Camtek": "CAMT", "El Al": "ELAL",
}
JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
NB = " "


def get_json(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return json.load(r)


def yahoo(sym):
    """Clôtures quotidiennes sur 3 mois : {date: clôture}."""
    d = get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym + ('' if '.' in sym else '.TA'))}"
                 "?range=3mo&interval=1d")["chart"]["result"][0]
    tz = ZoneInfo(d["meta"].get("exchangeTimezoneName") or "Asia/Jerusalem")
    return {dt.datetime.fromtimestamp(t, tz).date(): c
            for t, c in zip(d["timestamp"], d["indicators"]["quote"][0]["close"]) if c}


def boi_taux(code, debut):
    """Taux de référence de la Banque d'Israël (série RER_USD_ILS, RER_EUR_ILS) : {date: taux}."""
    u = (f"https://edge.boi.org.il/FusionEdgeServer/sdmx/v2/data/dataflow/BOI.STATISTICS/EXR/1.0/{code}"
         f"?startperiod={debut.isoformat()}&format=csv")
    with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=30) as r:
        lignes = r.read().decode("utf-8").splitlines()
    tete = lignes[0].split(",")
    i, j = tete.index("TIME_PERIOD"), tete.index("OBS_VALUE")
    return {dt.date.fromisoformat(x.split(",")[i]): float(x.split(",")[j]) for x in lignes[1:] if x.split(",")[j]}


def avant(serie, jour):
    """Dernière valeur connue au plus tard ce jour-là : (date, valeur)."""
    k = max((d for d in serie if d <= jour), default=None)
    return (k, serie[k]) if k else (None, None)


def record(serie, jour):
    """Plus bas ou plus haut depuis au moins 6 mois au jour donné : (sens, mois, tout_l_historique) ou None.
    Même règle que l'alerte shekel du bot (worker/src/shekel.js)."""
    pts = sorted((d, v) for d, v in serie.items() if d <= jour)
    d, v = pts[-1]
    for sens in ("bas", "haut"):
        k = len(pts) - 2
        while k >= 0 and (pts[k][1] > v if sens == "bas" else pts[k][1] < v):
            k -= 1
        mois = int((d - (pts[k][0] if k >= 0 else pts[0][0])).days / 30.44)
        if mois >= 6:
            return sens, mois, k < 0
    return None


def duree(r):
    _, mois, tout = r
    return (f"depuis plus de {mois // 12} ans" if tout else f"depuis {mois // 12} ans" if mois >= 24 else f"depuis {mois} mois")


def pct(a, b):
    return (b / a - 1) * 100


def f_pct(x, signe=True):
    s = f"{x:+.1f}" if signe else f"{abs(x):.1f}"
    return s.replace(".", ",").replace("-", "-") + NB + "%"


def f_num(x, dec=0):
    s = f"{x:,.{dec}f}".replace(",", " ").replace(".", ",")
    return s.replace(" ", NB)


def date_fr(d, annee=False):
    return f"{d.day if d.day > 1 else '1er'} {MOIS[d.month - 1]}" + (f" {d.year}" if annee else "")


def releve():
    idx = {k: yahoo(s) for k, s in INDICES.items()}
    fin = max(idx["TA-35"])  # dernière séance connue
    ref = max(d for d in idx["TA-35"] if d <= fin - dt.timedelta(days=7))  # clôture de la semaine précédente
    ref2 = max(d for d in idx["TA-35"] if d <= ref - dt.timedelta(days=7))
    seances = sorted(d for d in idx["TA-35"] if ref < d <= fin)
    out = {"fin": fin, "ref": ref, "debut": seances[0], "indices": {}}
    for k, s in idx.items():
        jours = sorted(d for d in s if ref <= d <= fin)
        var_j = [(d, pct(s[p], s[d])) for p, d in zip(jours, jours[1:])]
        out["indices"][k] = {"cloture": s[fin], "var": pct(s[ref], s[fin]), "var_prec": pct(avant(s, ref2)[1], s[ref]),
                             "meilleure": max(var_j, key=lambda x: abs(x[1])) if var_j else None}
    valeurs = []
    for nom, sym in VALEURS.items():
        try:
            s = yahoo(sym)
            a, b = avant(s, ref)[1], avant(s, fin)[1]
            if a and b and avant(s, fin)[0] == fin:
                valeurs.append((nom, pct(a, b)))
        except Exception as e:
            print("valeur indisponible :", nom, e, file=sys.stderr)
    valeurs.sort(key=lambda x: x[1])
    out["hausses"], out["baisses"], out["n_valeurs"] = valeurs[::-1][:3], valeurs[:3], len(valeurs)
    out["devises"] = {}
    for nom, code in (("Dollar", "RER_USD_ILS"), ("Euro", "RER_EUR_ILS")):
        s = boi_taux(code, ref - dt.timedelta(days=1170))  # 3 ans : pour situer le taux (« plus bas depuis… »)
        (d1, v1), (d0, v0) = avant(s, fin), avant(s, ref)
        semaine = {d: v for d, v in s.items() if ref < d <= fin}
        out["devises"][nom] = {"taux": v1, "date": d1, "avant": v0, "var": pct(v0, v1),
                               "max": max(semaine.items(), key=lambda x: x[1]) if semaine else None,
                               "min": min(semaine.items(), key=lambda x: x[1]) if semaine else None,
                               "record": record(s, d1)}
    t = get_json("https://boi.org.il/PublicApi/GetInterest")
    out["taux_directeur"] = {"taux": t["currentInterest"], "decision": dt.date.fromisoformat(t["lastPublishedDate"][:10]),
                             "prochaine": dt.date.fromisoformat(t["nextInterestDate"][:10])}
    return out


def tendance(x):
    return "hausse" if x > 0.05 else "baisse" if x < -0.05 else "neutre"


def contenu(r):
    """Slides, légende, hashtags et contrôle des chiffres à partir du relevé."""
    t35, t125 = r["indices"]["TA-35"], r["indices"]["TA-125"]
    usd, eur = r["devises"]["Dollar"], r["devises"]["Euro"]
    periode = (f"Du {date_fr(r['debut'])} au {date_fr(r['fin'], True)}" if r["debut"].month != r["fin"].month
               else f"Du {r['debut'].day} au {date_fr(r['fin'], True)}")

    def phrase_indice(nom, x):
        sens = "en hausse" if x["var"] > 0 else "en baisse" if x["var"] < 0 else "stable"
        base = ("L'indice des 35 premières capitalisations" if nom == "TA-35" else "L'indice élargi") + f" termine la semaine {sens}"
        m = x["meilleure"]
        if m and abs(m[1]) >= 1.5:
            base += (f", porté par une séance de {f_pct(m[1])} {JOURS[m[0].weekday()]}" if m[1] > 0
                     else f", pénalisé par une séance de {f_pct(m[1])} {JOURS[m[0].weekday()]}")
        if nom == "TA-125" and abs(x["var_prec"]) >= 1:
            base += (f", après un recul de {f_pct(x['var_prec'], False)} la semaine précédente" if x["var_prec"] < 0
                     else f", après une hausse de {f_pct(x['var_prec'], False)} la semaine précédente")
        return base + "."

    shekel = ("Le shekel se renforce sur la semaine" if usd["var"] < -0.2 and eur["var"] < -0.2 else
              "Le shekel recule sur la semaine" if usd["var"] > 0.2 and eur["var"] > 0.2 else
              "Le shekel stable sur la semaine" if abs(usd["var"]) <= 0.2 and abs(eur["var"]) <= 0.2 else
              "Le shekel face au dollar et à l'euro")
    # Le dollar ou l'euro à un plus bas / plus haut depuis au moins 6 mois : c'est l'information qui intéresse le plus
    # (post du 26/11/2026 : 5 304 personnes touchées, 189 partages) ; elle passe en titre de la slide et en légende.
    records = [(nom, x["record"]) for nom, x in (("le dollar", usd), ("l'euro", eur)) if x["record"]]
    phrases_record = [f"{d[0].upper() + d[1:]} termine à son plus {x[0]} niveau {duree(x)}." for d, x in records]
    FACE = {"le dollar": "face au dollar", "l'euro": "face à l'euro"}
    if records:
        dev, rec = max(records, key=lambda x: x[1][1])
        shekel = (f"Le shekel au plus {'fort' if rec[0] == 'bas' else 'faible'} "
                  f"{FACE[dev]} {duree(rec)}")
    texte_devises = " ".join(phrases_record + [f"Taux de référence de la Banque d'Israël {JOURS[usd['date'].weekday()]}."])
    for d, v in [usd["max"], usd["min"]]:
        if abs(pct(usd["taux"], v)) >= 0.5:  # écart notable avec la fin de semaine
            texte_devises += f" Le dollar avait atteint {f_num(v, 2 if round(v, 2) == round(v, 3) else 3)}{NB}₪ {JOURS[d.weekday()]}."
            break
    td = r["taux_directeur"]
    # Couverture (28/12/2026) : le chiffre le plus marquant de la semaine, puis le tableau. Un record du shekel passe
    # devant (post du 26/11), sinon la plus forte variation parmi les valeurs suivies.
    court = lambda d: f"{d.day} {MOIS[d.month - 1][:4 if d.month in (1, 7) else 3].upper() + '.' if len(MOIS[d.month - 1]) > 4 else MOIS[d.month - 1].upper()}"
    dates = f"{r['debut'].day}–{court(r['fin'])}" if r["debut"].month == r["fin"].month else f"{court(r['debut'])} – {court(r['fin'])}"
    if records:
        une = {"chiffre": f_num((usd if dev == "le dollar" else eur)["taux"], 3) + NB + "₪", "titre": shekel, "tendance": "neutre"}
    else:
        nom_u, v_u = max((r["hausses"][0], r["baisses"][0]), key=lambda x: abs(x[1]))
        une = {"chiffre": f_pct(v_u), "tendance": tendance(v_u),
               "titre": f"{nom_u} : la plus forte {'hausse' if v_u > 0 else 'baisse'} parmi {r['n_valeurs']} grandes valeurs"}
    tableau = ";".join([f"{k}|{f_num(x['cloture'])}|{f_pct(x['var'])}" for k, x in (("TA-35", t35), ("TA-125", t125))]
                       + [f"{r['hausses'][0][0]}||{f_pct(r['hausses'][0][1])}", f"{r['baisses'][0][0]}||{f_pct(r['baisses'][0][1])}"]
                       + [f"{n}|{f_num(x['taux'], 3)}{NB}₪|{f_pct(x['var'])}|n" for n, x in (("Dollar", usd), ("Euro", eur))])
    suite = lambda l: ";".join(f"{n}||{f_pct(v)}" for n, v in l[1:])
    slides = [
        {"type": "cover", "kicker": KICKER + " · " + dates, "titre": une["titre"], "texte": "", "chiffre": une["chiffre"],
         "tendance": une["tendance"], "lignes": tableau},
        {"type": "point", "kicker": "", "chiffre": f_pct(t35["var"]), "tendance": tendance(t35["var"]),
         "titre": f"TA-35 : {f_num(t35['cloture'])} points", "texte": phrase_indice("TA-35", t35)},
        {"type": "point", "kicker": "", "chiffre": f_pct(t125["var"]), "tendance": tendance(t125["var"]),
         "titre": f"TA-125 : {f_num(t125['cloture'])} points", "texte": phrase_indice("TA-125", t125)},
        {"type": "point", "kicker": "LES PLUS FORTES HAUSSES", "chiffre": f_pct(r["hausses"][0][1]), "tendance": "hausse",
         "titre": r["hausses"][0][0],
         "lignes": suite(r["hausses"]), "texte": f"Sur la semaine, parmi {r['n_valeurs']} grandes valeurs suivies."},
        {"type": "point", "kicker": "LES PLUS FORTES BAISSES", "chiffre": f_pct(r["baisses"][0][1]),
         "tendance": tendance(r["baisses"][0][1]), "titre": r["baisses"][0][0],
         "lignes": suite(r["baisses"]), "texte": f"Sur la semaine, parmi {r['n_valeurs']} grandes valeurs suivies."},
        {"type": "point", "kicker": "TAUX DE CHANGE", "chiffre": "", "tendance": "neutre",
         "lignes": ";".join(f"{n}|{f_num(x['taux'], 3)}{NB}₪|{f_pct(x['var'])}|n" for n, x in (("Dollar", usd), ("Euro", eur))),
         "titre": shekel, "texte": texte_devises},
        {"type": "point", "kicker": "À RETENIR", "chiffre": f_num(td["taux"], 2) + NB + "%", "tendance": "neutre",
         "titre": "Taux directeur de la Banque d'Israël",
         "texte": f"Dernière décision le {date_fr(td['decision'])}, prochaine le {date_fr(td['prochaine'], td['prochaine'].year != r['fin'].year)}."},
        {"type": "cta", "kicker": "", "chiffre": "", "tendance": "neutre", "titre": "Le bilan de la semaine, chaque samedi soir",
         "texte": "Enregistrez ce post et suivez @bizhakesef pour l'actualité économique d'Israël."},
    ]
    bourse = ("rebondit" if t35["var"] > 0 and r["indices"]["TA-35"]["var_prec"] < 0 else
              "progresse" if t35["var"] > 0 else "recule" if t35["var"] < 0 else "fait du surplace")
    sh = {"Le shekel se renforce sur la semaine": "le shekel se renforce", "Le shekel recule sur la semaine": "le shekel recule",
          "Le shekel stable sur la semaine": "le shekel reste stable"}.get(
        shekel, shekel[0].lower() + shekel[1:] if records else "le shekel partagé entre dollar et euro")
    m = t35["meilleure"]
    seance = (f", avec une séance de {f_pct(m[1])} {JOURS[m[0].weekday()]}" if m and abs(m[1]) >= 1.5 else "")
    que_b = "qu'" if r["baisses"][0][0][:1].upper() in "AEIOUYÉÈH" else "que "  # élision : qu'El Al
    titre = f"La semaine en chiffres : la Bourse de Tel-Aviv {bourse}, {sh}"
    caption = (
        f"{titre} 📊\n\n"
        f"{periode.replace('Du', 'Du', 1)}, le TA-35 {'gagne' if t35['var'] >= 0 else 'perd'} {f_pct(t35['var'], False)} à {f_num(t35['cloture'])} points "
        f"et le TA-125 {'gagne' if t125['var'] >= 0 else 'perd'} {f_pct(t125['var'], False)} à {f_num(t125['cloture'])} points{seance}. "
        f"Parmi les grandes valeurs, {r['hausses'][0][0]} {'progresse' if r['hausses'][0][1] >= 0 else 'recule'} de {f_pct(r['hausses'][0][1], False)}, "
        f"tandis {que_b}{r['baisses'][0][0]} {'recule' if r['baisses'][0][1] < 0 else 'progresse'} de {f_pct(r['baisses'][0][1], False)}.\n\n"
        f"Le dollar termine la semaine à {f_num(usd['taux'], 3)}{NB}₪ ({f_pct(usd['var'])}) et l'euro à {f_num(eur['taux'], 3)}{NB}₪ "
        f"({f_pct(eur['var'])}){(' : ' + ' et '.join(f"{d} à son plus {x[0]} niveau {duree(x)}" for d, x in records)) if records else ''}. Le taux directeur de la Banque d'Israël est de {f_num(td['taux'], 2)}{NB}%.\n\n"
        "📌 Enregistrez ce post pour retrouver les chiffres de la semaine.\n"
        "Suivez @bizhakesef : le bilan de la semaine revient chaque samedi soir.\n"
        "📰 Sources : Banque d'Israël, Yahoo Finance")
    tags = "#BourseDeTelAviv #Shekel #EconomieIsraelienne #LaSemaineEnChiffres"
    verif = (f"Séances du {r['debut'].isoformat()} au {r['fin'].isoformat()}, comparées à la clôture du {r['ref'].isoformat()} (Yahoo Finance).\n"
             + "\n".join(f"{k} : {x['cloture']:.2f} ({x['var']:+.2f} %)" for k, x in r["indices"].items())
             + f"\nDollar {usd['avant']} → {usd['taux']} ; euro {eur['avant']} → {eur['taux']} (Banque d'Israël, {usd['date']})"
             + f"\nTaux directeur {td['taux']} % (décision du {td['decision']})")
    return {"titre": titre[:120], "slides": slides, "caption": caption, "tags": tags, "verif": verif}


def anomalies(r, c, aujourdhui=None):
    """Raisons de ne PAS publier sans accord (publication automatique du samedi soir, dès le 09/01/2027). Liste vide = tout est bon.
    Les seuils sont larges : un mouvement réel mais exceptionnel passe simplement par l'accord manuel."""
    auj = aujourdhui or dt.datetime.now(IL).date()
    a = []
    if r["fin"] != auj:
        a.append(f"dernière séance connue : {r['fin']:%d/%m}, pas celle du jour")
    if r["n_valeurs"] < len(VALEURS) - 3:
        a.append(f"seulement {r['n_valeurs']} valeurs relevées sur {len(VALEURS)}")
    t35, t125 = r["indices"]["TA-35"], r["indices"]["TA-125"]
    for k, x in r["indices"].items():
        if not x["cloture"] or abs(x["var"]) > 8:
            a.append(f"{k} : variation inhabituelle ({f_pct(x['var'])})")
    if abs(t35["var"] - t125["var"]) > 2:
        a.append(f"TA-35 ({f_pct(t35['var'])}) et TA-125 ({f_pct(t125['var'])}) trop éloignés")
    for n, v in {**dict(r["hausses"]), **dict(r["baisses"])}.items():
        if abs(v) > 25:
            a.append(f"{n} : variation inhabituelle ({f_pct(v)})")
    for n, x in r["devises"].items():
        if (r["fin"] - x["date"]).days > 3:
            a.append(f"{n} : taux du {x['date']:%d/%m}, trop ancien")
        if abs(x["var"]) > 4:
            a.append(f"{n} : variation inhabituelle ({f_pct(x['var'])})")
    if not 0 < (r["taux_directeur"]["taux"] or 0) < 15:
        a.append("taux directeur manquant ou anormal")
    if len(c["slides"]) != 8 or re.search(r"\b(NIS|ILS|None|nan|inf)\b", json.dumps([c["slides"], c["caption"]], ensure_ascii=False)):
        a.append("texte incomplet dans les slides ou la légende")
    return a


def shabbat_proche():
    """Vrai si l'entrée de Shabbat (Jérusalem) est dans moins de 30 minutes ou déjà passée : on n'envoie rien."""
    try:
        d = get_json("https://www.hebcal.com/shabbat?cfg=json&geonameid=281184&M=on")
        bougies = [dt.datetime.fromisoformat(i["date"]) for i in d["items"] if i.get("category") == "candles"]
        now = dt.datetime.now(IL)
        return any(b.date() == now.date() and now >= b - dt.timedelta(minutes=30) for b in bougies)
    except Exception as e:
        print("horaires de Shabbat indisponibles :", e, file=sys.stderr)
        return False


def main():
    apercu = "--apercu" in sys.argv
    if not apercu and shabbat_proche():
        print("Shabbat commence bientôt : rien n'est envoyé.")
        return
    import render_slides as RS, notify
    r = releve()
    for _ in range(4):  # séance du jour pas encore publiée par Yahoo : on attend un peu (jours de Bourse : lundi à vendredi)
        if apercu or r["fin"] >= dt.datetime.now(IL).date() or dt.datetime.now(IL).weekday() > 4 or shabbat_proche():
            break
        print("séance du jour pas encore disponible, nouvel essai dans 5 minutes", file=sys.stderr)
        time.sleep(300)
        r = releve()
    c = contenu(r)
    now = dt.datetime.now(IL)
    jid = now.strftime("%Y%m%d%H%M%S")
    job = {"id": jid, "date": now.strftime("%d/%m/%Y"), "source": "Banque d'Israël, Yahoo Finance", "slides": c["slides"]}
    files = RS.render_all(job, tempfile.mkdtemp())
    print(c["verif"])
    if apercu:
        import photo_choice as PC
        cap = "🧪 MAQUETTE, ne sera pas publiée : « La semaine en chiffres »"
        PC._tg("sendMediaGroup", {"chat_id": os.environ["ADMIN_CHAT_ID"].strip(), "media": json.dumps(
            [{"type": "photo", "media": f"attach://p{i}", **({"caption": cap} if i == 0 else {})} for i in range(len(files))])},
            {f"p{i}": (f"p{i}.jpg", Path(f).read_bytes(), "image/jpeg") for i, f in enumerate(files)})
        PC.send_text(f"🧪 Légende de la maquette :\n\n{c['caption']}\n\n{c['tags']}\n\n🔎 {c['verif']}"[:4096])
        return
    urls = [RS.upload_image(p, f"semaine-{jid}-{i + 1}") for i, p in enumerate(files)]
    ano = anomalies(r, c)
    print("anomalies :", ano)
    donnees = {"auto": not ano, "anomalies": ano, "titre": c["titre"], "caption": c["caption"], "tags": c["tags"], "verif": c["verif"], "urls": urls,
               "kicker": KICKER, "source": "Banque d'Israël, Yahoo Finance"}
    notify.tell_make(f"SEMAINE|{jid}|" + base64.b64encode(json.dumps(donnees, ensure_ascii=False).encode()).decode())


if __name__ == "__main__":
    import urllib.parse  # noqa: F401 (utilisé par yahoo)
    main()

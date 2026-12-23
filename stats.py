"""Statistiques @bizhakesef lues directement dans l'API Instagram Graph (remplace Supermetrics).

Sortie : un JSON imprimé entre les balises STATS_JSON_DEBUT / STATS_JSON_FIN (lu dans le journal du workflow),
avec :
  - compte : abonnés, nombre de posts ;
  - audience : villes, pays, âge et sexe des abonnés (Instagram exige au moins 100 abonnés) ;
  - en_ligne : abonnés en ligne par heure (moyenne des derniers jours, heure d'Israël) ;
  - posts : pour chaque post des 30 derniers jours, portée, vues, likes, commentaires, enregistrements, partages,
    et pour les reels la durée moyenne de visionnage (secondes) ;
  - jours : portée, vues du profil et abonnés gagnés par jour sur 30 jours.
Variables : IG_ACCESS_TOKEN
"""
import datetime as dt, json, os, sys

import story  # graph() et identifiant du compte

IG = story.IG


def g(path, **q):
    try:
        return story.graph("GET", path, **q)
    except Exception as e:
        return {"erreur": str(e)}


def demographie(breakdown):
    d = g(f"{IG}/insights", metric="follower_demographics", period="lifetime", metric_type="total_value",
          breakdown=breakdown)
    if "erreur" in d:
        return d
    try:
        res = d["data"][0]["total_value"]["breakdowns"][0]["results"]
    except (KeyError, IndexError):
        return {}
    return dict(sorted(((r["dimension_values"][0], r["value"]) for r in res), key=lambda kv: -kv[1]))


def main():
    out = {"releve": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")}
    out["compte"] = g(IG, fields="followers_count,media_count,username")
    out["audience"] = {b: demographie(b) for b in ("city", "country", "age", "gender")}
    # Abonnés en ligne par heure : l'API donne les heures du Pacifique (America/Los_Angeles), pas UTC.
    # Moyenne des jours disponibles, convertie en heure d'Israël (creux attendu vers 3-5 h du matin)
    on = g(f"{IG}/insights", metric="online_followers", period="lifetime",
           since=int((dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)).timestamp()), until=int(dt.datetime.now(dt.timezone.utc).timestamp()))
    try:
        from zoneinfo import ZoneInfo
        cumul = {}
        for v in on["data"][0]["values"]:
            for h, n in (v.get("value") or {}).items():
                cumul.setdefault(int(h), []).append(n)
        maintenant = dt.datetime.now(dt.timezone.utc)
        decal = int((maintenant.astimezone(ZoneInfo("Asia/Jerusalem")).utcoffset()
                     - maintenant.astimezone(ZoneInfo("America/Los_Angeles")).utcoffset()).total_seconds() // 3600)
        out["en_ligne"] = {f"{(h + decal) % 24:02d}h": round(sum(l) / len(l)) for h, l in sorted(cumul.items())}
    except Exception as e:
        out["en_ligne"] = {"erreur": str(on.get("erreur") or e)}
    # Posts des 30 derniers jours
    limite = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(days=30)  # UTC sans fuseau, comme les dates lues plus bas
    posts = []
    for m in g(f"{IG}/media", fields="id,timestamp,media_product_type,caption", limit=60).get("data", []):
        ts = dt.datetime.strptime(m["timestamp"][:19], "%Y-%m-%dT%H:%M:%S")
        if ts < limite:
            continue
        reel = m.get("media_product_type") == "REELS"
        met = "reach,views,likes,comments,saved,shares" + (",ig_reels_avg_watch_time" if reel else "")
        ins = g(f"{m['id']}/insights", metric=met)
        p = {"id": m["id"], "date": m["timestamp"][:16], "type": m.get("media_product_type"), "titre": (m.get("caption") or "")[:70]}
        for x in ins.get("data", []):
            v = x["values"][0]["value"] if x.get("values") else x.get("total_value", {}).get("value")
            p[x["name"]] = round(v / 1000, 1) if x["name"] == "ig_reels_avg_watch_time" else v  # ms -> s
        if "erreur" in ins:
            p["erreur"] = ins["erreur"]
        if reel:  # taux de passage (part des spectateurs qui swipent tout de suite) : appel séparé, la métrique est récente
            sk = g(f"{m['id']}/insights", metric="reels_skip_rate")
            for x in sk.get("data", []):
                p["skip_rate"] = x["values"][0]["value"] if x.get("values") else x.get("total_value", {}).get("value")
        posts.append(p)
    out["posts"] = posts
    # Trial reels (montrés aux non-abonnés seulement) : absents de la liste des posts, lus un par un (TRIAL_IDS)
    trials = []
    for tid in [x for x in os.environ.get("TRIAL_IDS", "").replace('"', "").strip("[]").split(",") if x.strip()]:
        tid = tid.strip()
        m = g(tid, fields="id,timestamp,media_product_type,permalink,is_shared_to_feed")
        p = {"id": tid, **{k: m.get(k) for k in ("timestamp", "media_product_type", "permalink", "is_shared_to_feed", "erreur")}}
        for metric in ("reach,views,likes,comments,saved,shares,ig_reels_avg_watch_time", "reels_skip_rate"):
            ins = g(f"{tid}/insights", metric=metric)
            for x in ins.get("data", []):
                v = x["values"][0]["value"] if x.get("values") else x.get("total_value", {}).get("value")
                p[x["name"]] = round(v / 1000, 1) if x["name"] == "ig_reels_avg_watch_time" else v
            if "erreur" in ins:
                p.setdefault("erreurs", []).append(ins["erreur"])
        trials.append(p)
    if trials:
        out["trials"] = trials
    # Compte, jour par jour
    jours = {}
    debut, fin = int((dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=29)).timestamp()), int(dt.datetime.now(dt.timezone.utc).timestamp())
    for metric in ("reach", "follower_count"):
        d = g(f"{IG}/insights", metric=metric, period="day", since=debut, until=fin)
        for x in d.get("data", []):
            for v in x.get("values", []):
                jours.setdefault(v["end_time"][:10], {})[metric] = v["value"]
    for metric in ("profile_views", "accounts_engaged", "total_interactions"):
        d = g(f"{IG}/insights", metric=metric, period="day", metric_type="total_value", since=debut, until=fin)
        if "erreur" not in d:
            out.setdefault("total_30j", {})[metric] = (d.get("data") or [{}])[0].get("total_value", {}).get("value")
    out["jours"] = dict(sorted(jours.items()))
    if "--hebdo" in sys.argv:
        hebdo(out)
    print("STATS_JSON_DEBUT")
    print(json.dumps(out, ensure_ascii=False))
    print("STATS_JSON_FIN")


def hebdo(out):
    """Bilan de la semaine sur Telegram (dimanche matin) : 7 derniers jours comparés aux 7 précédents."""
    import statistics as st
    import photo_choice as PC
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Asia/Jerusalem")
    now = dt.datetime.now(dt.timezone.utc)
    def quand(p):
        return dt.datetime.strptime(p["date"][:16], "%Y-%m-%dT%H:%M").replace(tzinfo=dt.timezone.utc)
    sem = [p for p in out["posts"] if now - quand(p) <= dt.timedelta(days=7) and now - quand(p) >= dt.timedelta(hours=12)]
    prec = [p for p in out["posts"] if dt.timedelta(days=7) < now - quand(p) <= dt.timedelta(days=14)]
    def indic(ps):
        if not ps:
            return None
        r = [p.get("reach") or 0 for p in ps]
        tot = sum(r) or 1
        w = [p["ig_reels_avg_watch_time"] for p in ps if p.get("ig_reels_avg_watch_time")]
        sk = [p["skip_rate"] for p in ps if p.get("skip_rate") is not None]
        return {"n": len(ps), "mediane": round(st.median(r)), "partages": 100 * sum(p.get("shares") or 0 for p in ps) / tot,
                "enreg": 100 * sum(p.get("saved") or 0 for p in ps) / tot, "vision": st.median(w) if w else None,
                "skip": st.median(sk) if sk else None}
    a, b = indic(sem), indic(prec)
    if not a:
        PC.send_text("📈 Bilan de la semaine : aucun post publié ces 7 derniers jours.")
        return
    jours = out.get("jours", {})
    lim = (now - dt.timedelta(days=7)).strftime("%Y-%m-%d"), (now - dt.timedelta(days=14)).strftime("%Y-%m-%d")
    abo = sum(v.get("follower_count") or 0 for k, v in jours.items() if k > lim[0])
    abo_b = sum(v.get("follower_count") or 0 for k, v in jours.items() if lim[1] < k <= lim[0])
    def fl(x, n=1):
        return "—" if x is None else f"{x:.{n}f}".replace(".", ",")
    def comp(x, y, n=1, suffixe=""):
        return fl(x, n) + suffixe + ("" if not b or y is None else f" (semaine précédente : {fl(y, n)}{suffixe})")
    titre = lambda p: (p.get("titre") or "").split("\n")[0][:60]
    jour = lambda p: ["lun", "mar", "mer", "jeu", "ven", "sam", "dim"][quand(p).astimezone(tz).weekday()] + quand(p).astimezone(tz).strftime(" %H h %M")
    ligne = lambda p: (f"• {titre(p)}\n   {jour(p)} · portée {p.get('reach') or 0} · {p.get('shares') or 0} partages · "
                       f"{p.get('saved') or 0} enreg." + (f" · vu {fl(p['ig_reels_avg_watch_time'])} s" if p.get("ig_reels_avg_watch_time") else ""))
    tri = sorted(sem, key=lambda p: -(p.get("reach") or 0))
    abonnes = out.get("compte", {}).get("followers_count")
    t = [f"📈 Bilan de la semaine @bizhakesef ({len(sem)} posts)", "",
         f"Abonnés : {abonnes} ({abo:+d} cette semaine" + (f", {abo_b:+d} la précédente)" if b else ")"),
         f"Portée médiane par post : {comp(a['mediane'], b and b['mediane'], 0)}",
         f"Partages pour 100 personnes atteintes : {comp(a['partages'], b and b['partages'], 2)}",
         f"Enregistrements pour 100 personnes atteintes : {comp(a['enreg'], b and b['enreg'], 2)}",
         f"Durée de visionnage médiane des reels : {comp(a['vision'], b and b['vision'], 1, ' s')}"]
    if a["skip"] is not None:
        t.append(f"Taux de passage médian (swipe immédiat) : {comp(a['skip'], b and b['skip'], 0, ' %')}")
    t += ["", "🏆 Les meilleurs", *[ligne(p) for p in tri[:3]], "", "📉 Les plus faibles", *[ligne(p) for p in tri[-2:][::-1] if p not in tri[:3]]]
    # Repères (playbook) : ce qui fait circuler un post
    reperes = []
    if a["partages"] < 1:
        reperes.append("partages sous 1 pour 100 : les sujets « à envoyer à un proche » (argent, quotidien, histoires) restent la priorité")
    if a["vision"] is not None and a["vision"] < 6:
        reperes.append("visionnage médian sous 6 s : l'accroche des 3 premières secondes est le premier levier")
    if reperes:
        t += ["", "🔎 À surveiller : " + " ; ".join(reperes) + "."]
    PC.send_text("\n".join(t)[:4096])


if __name__ == "__main__":
    main()

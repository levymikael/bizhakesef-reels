"""Trial reel : publie un reel en « trial reel », montré d'abord à des non-abonnés seulement.

Deux usages (repository_dispatch « trial_reel ») :
- version à suspense d'un reel (bouton « 🧪 Publier en trial reel », payload {id, titre, caption}) : vidéo
  reel-<id>-trial chez Cloudinary, stratégie MANUAL (l'administrateur décide dans l'appli Instagram) ;
- test des trials (16 au 30/12/2026, relais Cloudflare à 18 h 45, payload {id, titre, caption, video, strategie}) :
  la vidéo du reel lui-même, stratégie SS_PERFORMANCE (Instagram le partage aux abonnés s'il marche bien)
  ou MANUAL les mercredis et jeudis (pour qu'aucun partage automatique ne tombe pendant Shabbat).
Chaque trial est inscrit au registre (trial_suivi.py) : sa story est publiée dès qu'il est partagé aux abonnés.
Variables : IG_ACCESS_TOKEN, TELEGRAM_BOT_TOKEN, ADMIN_CHAT_ID, CLOUDINARY_*, JOB (payload JSON)
"""
import json, os, time, urllib.request

import photo_choice as PC
from story import IG, graph

REGISTRE = "trials"  # plan-trials.json chez Cloudinary : {"trials": [{ig_id, id, titre, video, date, strategie, story}]}


def video_url(job_id):
    cloud, key, secret = (os.environ[k] for k in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET"))
    import base64
    req = urllib.request.Request(
        f"https://api.cloudinary.com/v1_1/{cloud}/resources/video/upload/bizhakesef/reels/reel-{job_id}-trial",
        headers={"Authorization": "Basic " + base64.b64encode(f"{key}:{secret}".encode()).decode()})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)["secure_url"]


def inscrire(entree):
    reg = PC.load_plan(REGISTRE) or {"trials": []}
    reg["trials"] = [t for t in reg["trials"] if t.get("ig_id") != entree["ig_id"]] + [entree]
    PC.save_plan(REGISTRE, reg)


def main():
    job = json.loads(os.environ["JOB"])
    jid, titre = job["id"], job.get("titre", "")
    test = bool(job.get("video"))
    strategie = job.get("strategie") or "MANUAL"
    plan = PC.load_plan(jid) or {}
    if (plan.get("trial") or {}).get("ig_id"):
        PC.send_text(f"ℹ️ « {titre} » est déjà publié en trial.")
        return
    try:
        url = job["video"] if test else video_url(jid)
        cid = graph("POST", f"{IG}/media", media_type="REELS", video_url=url, caption=job.get("caption", ""),
                    trial_params=json.dumps({"graduation_strategy": strategie}))["id"]
        for _ in range(50):  # Instagram traite la vidéo (souvent 20 à 60 s)
            st = graph("GET", cid, fields="status_code,status").get("status_code")
            if st == "FINISHED":
                break
            if st in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"traitement de la vidéo refusé par Instagram ({st})")
            time.sleep(6)
        else:
            raise RuntimeError("traitement de la vidéo trop long")
        mid = graph("POST", f"{IG}/media_publish", creation_id=cid)["id"]
        print("Trial reel publié :", mid)
        date = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        PC.save_plan(jid, {**plan, "trial": {"ig_id": mid, "date": date, "video": url, "format": job.get("format", ""),
                                             "strategie": strategie, "test": test}})
        inscrire({"ig_id": mid, "id": jid, "titre": titre, "video": url, "date": date, "strategie": strategie, "story": False})
        if strategie == "SS_PERFORMANCE":
            texte = (f"🧪 Trial publié (test des trials) : {titre}\n"
                     "Montré d'abord à des non-abonnés. S'il marche bien, Instagram le partagera à tes abonnés, "
                     "et sa story sera publiée automatiquement à ce moment-là.")
        else:
            texte = (f"🧪 Trial reel publié (montré à des non-abonnés seulement) : {titre}\n"
                     "Tu pourras le montrer à tes abonnés depuis l'appli Instagram (« Partager à tous ») ; "
                     "sa story sera alors publiée automatiquement dans les 2 heures, ou tout de suite avec le bouton.")
        # Bouton story : à toucher seulement après « Partager à tous » (sinon la story dévoile le trial aux abonnés)
        PC._tg("sendMessage", {"chat_id": os.environ["ADMIN_CHAT_ID"].strip(), "text": texte,
               "reply_markup": json.dumps({"inline_keyboard": [[{"text": "📲 Publier la story (après partage à tous)",
                                                                 "callback_data": f"TRS|{jid}"}]]})})
    except Exception as e:
        print("Échec trial reel :", e)
        PC.send_text(f"⚠️ Trial reel non publié ({titre}) : {e}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()

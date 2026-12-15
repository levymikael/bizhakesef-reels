"""Trial reel : publie la version à suspense d'un reel (vidéo reel-<id>-trial chez Cloudinary) en « trial reel ».

Un trial reel n'est montré qu'à des non-abonnés. Stratégie MANUAL : c'est l'administrateur qui décide ensuite, dans
l'application Instagram, de le montrer ou non aux abonnés. Déclenché par le bouton « 🧪 Publier en trial reel »
(repository_dispatch « trial_reel », payload {id, titre, caption}).
L'identifiant Instagram est noté dans le plan du reel (clé « trial ») pour la mesure du test des accroches à suspense.
Variables : IG_ACCESS_TOKEN, TELEGRAM_BOT_TOKEN, ADMIN_CHAT_ID, CLOUDINARY_*, JOB (payload JSON)
"""
import json, os, time, urllib.request

import photo_choice as PC
from story import IG, graph


def video_url(job_id):
    cloud, key, secret = (os.environ[k] for k in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET"))
    import base64
    req = urllib.request.Request(
        f"https://api.cloudinary.com/v1_1/{cloud}/resources/video/upload/bizhakesef/reels/reel-{job_id}-trial",
        headers={"Authorization": "Basic " + base64.b64encode(f"{key}:{secret}".encode()).decode()})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)["secure_url"]


def main():
    job = json.loads(os.environ["JOB"])
    jid, titre = job["id"], job.get("titre", "")
    plan = PC.load_plan(jid) or {}
    if (plan.get("trial") or {}).get("ig_id"):
        PC.send_text(f"ℹ️ La version trial de « {titre} » est déjà publiée.")
        return
    try:
        url = video_url(jid)
        cid = graph("POST", f"{IG}/media", media_type="REELS", video_url=url, caption=job.get("caption", ""),
                    trial_params=json.dumps({"graduation_strategy": "MANUAL"}))["id"]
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
        plan = PC.load_plan(jid) or {}
        PC.save_plan(jid, {**plan, "trial": {"ig_id": mid, "date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                             "video": url, "format": job.get("format", "")}})
        # Bouton story : à toucher seulement après « Partager à tous » dans l'appli (sinon la story dévoile le trial aux abonnés)
        PC._tg("sendMessage", {"chat_id": os.environ["ADMIN_CHAT_ID"].strip(),
               "text": f"🧪 Trial reel publié (montré à des non-abonnés seulement) : {titre}\n"
                       "Tu pourras le montrer à tes abonnés depuis l'appli Instagram si tu le souhaites. "
                       "Une fois que c'est fait, touche le bouton ci-dessous pour publier aussi sa story.",
               "reply_markup": json.dumps({"inline_keyboard": [[{"text": "📲 Publier la story (après partage à tous)",
                                                                 "callback_data": f"TRS|{jid}"}]]})})
    except Exception as e:
        print("Échec trial reel :", e)
        PC.send_text(f"⚠️ Trial reel non publié ({titre}) : {e}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()

"""Suivi des trial reels : publie la story d'un trial dès qu'il est partagé aux abonnés.

Le registre (plan-trials.json chez Cloudinary, tenu par trial.py) liste les trials. Toutes les 2 heures en journée,
chaque trial sans story est relu dans l'API Instagram : s'il est devenu visible des abonnés (is_shared_to_feed,
partage automatique d'Instagram ou « Partager à tous » dans l'appli), sa vidéo est republiée en story.
Rien entre le vendredi 14 h et la fin du samedi (heure d'Israël) : Shabbat.
Variables : IG_ACCESS_TOKEN, TELEGRAM_BOT_TOKEN, ADMIN_CHAT_ID, CLOUDINARY_*
"""
import datetime, zoneinfo

import photo_choice as PC
from story import graph, publier


def main():
    now = datetime.datetime.now(zoneinfo.ZoneInfo("Asia/Jerusalem"))
    if now.weekday() == 5 or (now.weekday() == 4 and now.hour >= 14):
        print("Shabbat : rien à faire")
        return
    reg = PC.load_plan("trials") or {"trials": []}
    change = False
    for t in reg["trials"]:
        if t.get("story"):
            continue
        try:
            m = graph("GET", t["ig_id"], fields="is_shared_to_feed")
        except Exception as e:
            print("lecture impossible", t["ig_id"], e)
            continue
        if not m.get("is_shared_to_feed"):
            print("toujours en trial :", t["titre"])
            continue
        try:
            publier(t["video"])
            t["story"] = True
            change = True
            auto = t.get("strategie") == "SS_PERFORMANCE"
            PC.send_text(f"📈 {'Instagram a partagé le trial' if auto else 'Le trial'} « {t['titre']} » "
                         f"{'à tes abonnés' if auto else 'est visible de tes abonnés'} : sa story est publiée.")
        except Exception as e:
            PC.send_text(f"⚠️ Le trial « {t['titre']} » est partagé à tes abonnés, mais pas sa story : {e}")
    if change:
        PC.save_plan("trials", reg)


if __name__ == "__main__":
    main()

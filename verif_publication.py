"""Contrôle après chaque créneau : un post est-il vraiment sorti sur Instagram ?

Le Worker Cloudflare lance ce script environ 1 h 15 après chaque créneau de publication (repository_dispatch
« verif_publication »). On ne se fie pas au statut écrit dans le Sheet : on lit les derniers posts du compte
directement chez Instagram. Si aucun post n'est paru depuis l'heure du créneau, alerte Telegram, avec le bouton
« Publier quand même » pour le post en tête de file.
Variables : IG_ACCESS_TOKEN, TELEGRAM_BOT_TOKEN, ADMIN_CHAT_ID,
JOB = {"depuis": "2026-12-02T10:30:00Z", "creneau": "12 h 30", "tete": {"id": ..., "titre": ...} | null, "en_file": 5}
"""
import datetime as dt, json, os

import photo_choice as PC
from story import graph, IG


def main():
    job = json.loads(os.environ["JOB"])
    depuis = dt.datetime.fromisoformat(job["depuis"].replace("Z", "+00:00")) - dt.timedelta(minutes=10)
    posts = graph("GET", f"{IG}/media", fields="timestamp,caption,permalink", limit=5).get("data", [])
    parus = [p for p in posts if dt.datetime.strptime(p["timestamp"], "%Y-%m-%dT%H:%M:%S%z") >= depuis]
    if parus:
        print("OK :", parus[0].get("permalink"), (parus[0].get("caption") or "")[:80])
        return
    tete, creneau = job.get("tete"), job.get("creneau", "")
    if not tete:
        PC.send_text(f"ℹ️ Créneau de {creneau} : rien n'est paru sur Instagram, la file était vide. "
                     "Approuve un post pour le prochain créneau (/attente).")
        return
    texte = (f"🚨 Créneau de {creneau} : AUCUN post n'est paru sur Instagram (vérifié sur le compte, pas dans le Sheet).\n"
             f"En tête de file : « {tete['titre']} » ({job.get('en_file', 1)} post(s) en file).\n"
             "Causes possibles : scénario Make en échec, ligne du Sheet mal remplie, refus d'Instagram.")
    kb = {"inline_keyboard": [[{"text": "⚡ Publier quand même", "callback_data": f"NOWF|{tete['id']}"}],
                              [{"text": "⏳ Laisser au prochain créneau", "callback_data": f"LAI|{tete['id']}"}]]}
    PC._tg("sendMessage", {"chat_id": os.environ["ADMIN_CHAT_ID"].strip(), "text": texte, "reply_markup": json.dumps(kb)})
    print("ALERTE envoyée")


if __name__ == "__main__":
    main()

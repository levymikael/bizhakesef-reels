"""Renvoie sur Telegram les photos de couverture déjà proposées pour un reel, sans nouvelle recherche.

Bouton « 📸 Revoir les photos » des rappels (repository_dispatch « revoir_photos », payload {id, titre}).
Variables : CLOUDINARY_*, TELEGRAM_BOT_TOKEN, ADMIN_CHAT_ID, JOB (payload JSON)
"""
import json, os

import photo_choice as PC


def main():
    job = json.loads(os.environ["JOB"])
    jid, titre = job["id"], job.get("titre", "")
    plan = PC.load_plan(jid) or {}
    m = plan.get("montage")
    lst = m["cands"][m["etape"]] if m else plan.get("photo_candidats", [])
    cands = []
    for n, c in enumerate(lst, 1):  # une image devenue inaccessible est sautée, les autres gardent leur numéro
        try:
            cands.append({**PC.telecharger(c), "num": n})
        except Exception as e:
            print("photo", n, "illisible :", e)
    if not cands:
        PC.send_text(f"🤷 Je ne retrouve pas les photos proposées pour « {titre} ». Touche « 🔁 Autres photos » dans « ⏳ En attente » ou envoie la tienne.")
        return
    question = f"🧩 Montage {m['etape'] + 1}/{len(m['acteurs'])} : quelle image pour {m['acteurs'][m['etape']]['nom']} ?" if m else None
    PC.send_choice(jid, titre, cands, question=question, sans_montage=bool(m))
    print(len(cands), "photos renvoyées")


if __name__ == "__main__":
    main()

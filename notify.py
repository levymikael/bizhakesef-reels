"""Après le montage : envoie la vidéo chez Cloudinary, puis prévient le scénario Make via son webhook Telegram.

Usage : python notify.py <id> <video.mp4>       (succès)
        python notify.py <id> --error "<message>" (échec)
Variables : CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET, MAKE_HOOK_URL, ADMIN_CHAT_ID
"""
import hashlib, json, os, sys, time, urllib.request, uuid


RELAIS = "https://bizhakesef-bot.levymikael.workers.dev/gh"


def post_json(url, payload):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode()


def upload_video(path, public_id):
    cloud, key, secret = (os.environ[k] for k in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET"))
    ts = str(int(time.time()))
    params = {"folder": "bizhakesef/reels", "public_id": public_id, "timestamp": ts}
    sig = hashlib.sha1(("&".join(f"{k}={params[k]}" for k in sorted(params)) + secret).encode()).hexdigest()
    boundary = uuid.uuid4().hex
    body = b""
    for k, v in {**params, "api_key": key, "signature": sig}.items():
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"reel.mp4\"\r\n"
             "Content-Type: video/mp4\r\n\r\n").encode() + open(path, "rb").read() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"https://api.cloudinary.com/v1_1/{cloud}/video/upload", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.load(r)["secure_url"]


def tell_make(text):
    chat = int(os.environ["ADMIN_CHAT_ID"])
    now = int(time.time())
    update = {"update_id": now, "message": {"message_id": 1, "date": now, "text": text,
                                            "from": {"id": chat, "is_bot": False, "first_name": "Reel"},
                                            "chat": {"id": chat, "type": "private"}}}
    # Passe par le relais Cloudflare (gratuit, sans crédit Make) ; Make en secours si le relais ne répond pas.
    # Authentification : SHA-256 de l'URL du webhook Make, que le relais connaît aussi.
    hook = os.environ["MAKE_HOOK_URL"]
    try:
        req = urllib.request.Request(RELAIS, data=json.dumps(update).encode(), headers={
            "Content-Type": "application/json", "User-Agent": "bizhakesef-github/1.0",
            "X-Relais": hashlib.sha256(hook.encode()).hexdigest()})
        with urllib.request.urlopen(req, timeout=90) as r:
            print("relais :", r.read().decode())
            return
    except Exception as e:
        print("relais indisponible, envoi direct à Make :", e)
    print(post_json(hook, update))


def est_variante():  # version à suspense (trial reel) : vidéo à part, sans toucher au Sheet ni à la file
    try:
        return bool(json.load(open("job.json", encoding="utf-8")).get("variante"))
    except Exception:
        return False


def signaler_alertes():
    """Défauts que le contrôle des nombres de render_reel.py n'a pas pu corriger (alertes.txt) : un message juste après
    l'aperçu, qui nomme le reel, pour vérifier avant de programmer."""
    try:
        alertes = [l for l in open("alertes.txt", encoding="utf-8").read().splitlines() if l.strip()]
    except OSError:
        return
    if not alertes:
        return
    try:
        import photo_choice as PC
        titre = json.load(open("job.json", encoding="utf-8")).get("titre", "")
        PC.send_text(f"⚠️ Reel « {titre} » : à vérifier avant de le programmer\n" + "\n".join("• " + a for a in alertes[:6]))
    except Exception as e:
        print("alertes non envoyées :", e)


def proposer_accroches(job_id):
    """Versions 2 et 3 de l'accroche (accroches.json, écrit par render_reel.py), sous l'aperçu : un bouton par version."""
    try:
        d = json.load(open("accroches.json", encoding="utf-8"))
    except OSError:
        return
    try:
        import accroches, photo_choice as PC
        vs = d["versions"]
        kb = {"inline_keyboard": [[{"text": f"🎯 Version {i}", "callback_data": f"RAC{i}|{job_id}"} for i in range(1, len(vs) + 1)]]}
        PC._tg("sendMessage", {"chat_id": os.environ["ADMIN_CHAT_ID"].strip(), "text": accroches.message(d.get("titre", ""), vs)[:4096],
                               "reply_markup": json.dumps(kb, ensure_ascii=False)})
    except Exception as e:
        print("accroches non envoyées :", e)


if __name__ == "__main__":
    job_id = sys.argv[1]
    trial = est_variante()
    if sys.argv[2] == "--error":
        tell_make(f"{'TRIALERR' if trial else 'REELERR'}|{job_id}|{sys.argv[3][:300]}")
    else:
        url = upload_video(sys.argv[2], f"reel-{job_id}" + ("-trial" if trial else ""))
        print("vidéo :", url)
        tell_make(f"{'TRIAL' if trial else 'REEL'}|{job_id}|{url}")
        signaler_alertes()
        if not trial:
            proposer_accroches(job_id)

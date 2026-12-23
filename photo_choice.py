"""Validation de la photo de couverture par l'administrateur, entre deux passages GitHub :
1. render_reel.py (mode « choix ») analyse le post, classe les photos candidates, enregistre le plan chez Cloudinary
   et envoie les photos sur Telegram avec un bouton par photo (« PH1|id », …, « PH0|id » = sans photo) ;
2. le clic relance render_reel.py avec « photo » = numéro choisi : le plan enregistré est repris tel quel.

Variables : CLOUDINARY_*, TELEGRAM_BOT_TOKEN, ADMIN_CHAT_ID
"""
import hashlib, io, json, os, time, urllib.parse, urllib.request, uuid


def _multipart(fields, files):
    boundary = uuid.uuid4().hex
    body = b""
    for k, v in fields.items():
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    for k, (fname, data, mime) in files.items():
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{fname}\"\r\n"
                 f"Content-Type: {mime}\r\n\r\n").encode() + data + b"\r\n"
    return body + f"--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"


def _cld():
    return tuple(os.environ[k] for k in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET"))


def save_plan(job_id, plan):
    """Enregistre le plan (scènes, entité, photos candidates) en fichier brut chez Cloudinary."""
    cloud, key, secret = _cld()
    params = {"public_id": f"bizhakesef/plans/plan-{job_id}.json", "timestamp": str(int(time.time())),
              "overwrite": "true", "invalidate": "true"}
    sig = hashlib.sha1(("&".join(f"{k}={params[k]}" for k in sorted(params)) + secret).encode()).hexdigest()
    body, ctype = _multipart({**params, "api_key": key, "signature": sig},
                             {"file": ("plan.json", json.dumps(plan, ensure_ascii=False).encode(), "application/json")})
    req = urllib.request.Request(f"https://api.cloudinary.com/v1_1/{cloud}/raw/upload", data=body,
                                 headers={"Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)["secure_url"]


def load_plan(job_id):
    """Relit le plan enregistré (version la plus récente, via l'API d'administration), ou None."""
    cloud, key, secret = _cld()
    pid = urllib.parse.quote(f"bizhakesef/plans/plan-{job_id}.json", safe="")
    req = urllib.request.Request(f"https://api.cloudinary.com/v1_1/{cloud}/resources/raw/upload/{pid}")
    import base64
    req.add_header("Authorization", "Basic " + base64.b64encode(f"{key}:{secret}".encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            url = json.load(r)["secure_url"]
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.load(r)
    except Exception:
        return None


def _flatten(data, mime):
    """Aperçu Telegram léger : logos PNG transparents posés sur fond blanc (sinon fond noir),
    et toute image réduite à 1280 px en JPEG (les grosses images faisaient expirer l'envoi de l'album)."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        if mime == "image/png":
            im = im.convert("RGBA")
            bg = Image.new("RGBA", (im.width + 120, im.height + 120), "white")
            bg.alpha_composite(im, (60, 60))
            im = bg
        im = im.convert("RGB")
        im.thumbnail((1280, 1280))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=85)
        return out.getvalue()
    except Exception:
        return data


def _tg(method, fields, files=None):
    url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN'].strip()}/{method}"
    body, ctype = _multipart(fields, files or {})
    for essai in range(3):  # Telegram renvoie parfois 502/504 ou ne répond pas : on réessaie
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body, headers={"Content-Type": ctype}), timeout=150) as r:
                return json.load(r)
        except Exception as e:
            code = getattr(e, "code", None)
            if essai == 2 or (code is not None and code < 500):
                raise
            time.sleep(8)


MAX_PHOTOS = 9  # boutons PH1 à PH9
UA = {"User-Agent": "BizhakesefReel/1.0 (https://github.com/levymikael/bizhakesef-reels)"}


def telecharger(c):
    # Certains sites (presse israélienne, Wikimedia parfois) refusent les serveurs GitHub (403) alors que l'image
    # s'ouvre normalement ailleurs : on réessaie avec un navigateur, puis via le proxy d'images public wsrv.nl.
    essais = [(c["url"], UA),
              (c["url"], {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130 Safari/537.36"}),
              ("https://wsrv.nl/?url=" + urllib.parse.quote(c["url"], safe="") + "&output=png", UA)]
    err = None
    for url, h in essais:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=40) as r:
                data = r.read()
            if len(data) > 500:
                return {**c, "data": data, "mime": "image/png" if data[1:4] == b"PNG" else "image/jpeg"}
        except Exception as e:
            err = e
            print("image refusée :", url[:90], e)
    raise err or RuntimeError("image vide : " + c["url"])


def send_choice(job_id, titre, cands, question=None, sans_montage=False, debut=0, passer=""):
    """Envoie les photos candidates (album numéroté) puis les boutons de choix.
    question : texte à la place de la question habituelle ; sans_montage : bouton « Pas de montage » (PH4) ;
    debut : nombre de photos déjà proposées avant celles-ci (la numérotation continue) ;
    passer : à partir de la 2e case d'un montage, le bouton PH4 devient « ⏭ Sans <acteur> » : les images déjà
    choisies sont gardées (reel HOT du 21/12/2026 : « Pas de montage » à la 3e case avait effacé la photo de Drahi)."""
    chat = os.environ["ADMIN_CHAT_ID"].strip()
    media, files = [], {}
    for i, c in enumerate(cands):
        files[f"p{i}"] = (f"p{i}.jpg", _flatten(c["data"], c["mime"]), "image/jpeg")
        media.append({"type": "photo", "media": f"attach://p{i}", "caption": f"{c.get('num') or debut + i + 1}" + (" (logo)" if c.get("logo") else "")
                      + (" (illustration IA)" if c.get("ia") else "") + (f" · « {titre} »" if i == 0 else "")})
    if len(media) == 1:
        _tg("sendPhoto", {"chat_id": chat, "caption": media[0]["caption"]}, {"photo": files["p0"]})
    else:
        try:
            _tg("sendMediaGroup", {"chat_id": chat, "media": json.dumps(media)}, files)
        except Exception as e:  # album refusé (504 de Telegram) : les photos une par une, plus légères à envoyer
            print("album refusé, envoi photo par photo :", e)
            for i, m in enumerate(media):
                _tg("sendPhoto", {"chat_id": chat, "caption": m["caption"]}, {"photo": files[f"p{i}"]})
    nums = [{"text": f"{n}", "callback_data": f"PH{n}|{job_id}"} for n in (c.get("num") or debut + i + 1 for i, c in enumerate(cands))]
    autres = [{"text": "🔁 Autres photos", "callback_data": f"PHX|{job_id}"}, {"text": "📷 Ma photo", "callback_data": f"RPHO|{job_id}"}]
    if sans_montage:
        autres.append({"text": f"⏭ Sans {passer}" if passer else "🖼 Pas de montage", "callback_data": f"PH4|{job_id}"})
    else:  # aucune photo ne plaît : couverture graphique aux couleurs du compte
        autres.append({"text": "🎨 Sans photo", "callback_data": f"PH0|{job_id}"})
    kb = {"inline_keyboard": [nums[:5]] + ([nums[5:]] if nums[5:] else []) + [autres]}
    texte = (f"{question}\nReel « {titre} »" if question else
             f"📸 Quelle photo en couverture du reel « {titre} » ?\nLe montage démarre dès ton choix (1 à 2 minutes).")
    _tg("sendMessage", {"chat_id": chat, "reply_markup": json.dumps(kb, ensure_ascii=False), "text": texte})


def send_text(text):
    _tg("sendMessage", {"chat_id": os.environ["ADMIN_CHAT_ID"].strip(), "text": text})

"""Récupère une photo envoyée au bot Telegram, l'héberge chez Cloudinary et renvoie son adresse au scénario Make.
(Make ne sait pas réutiliser le contenu d'un fichier téléchargé depuis Telegram.)

Usage : python fetch_photo.py job.json        job.json : {"file_id": "...", "unique": "...", "caption": "..."}
        PDF d'article : {"file_id", "unique", "caption", "pdf": true} -> texte transcrit par Gemini, hébergé en .txt, lien envoyé à Make
Variables : TELEGRAM_BOT_TOKEN, CLOUDINARY_*, MAKE_HOOK_URL, ADMIN_CHAT_ID
"""
import json, os, sys, urllib.parse, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from render_slides import upload_image
from notify import tell_make

job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
tok = os.environ["TELEGRAM_BOT_TOKEN"].strip()
with urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/getFile?" + urllib.parse.urlencode({"file_id": job["file_id"]}), timeout=30) as r:
    path = json.load(r)["result"]["file_path"]
with urllib.request.urlopen(f"https://api.telegram.org/file/bot{tok}/{path}", timeout=60) as r:
    data = r.read()

if job.get("pdf"):
    # PDF d'article (lien inaccessible, article payant…) : Gemini en transcrit le texte, hébergé en .txt chez Cloudinary
    # (Cloudinary refuse de servir les PDF sur l'offre gratuite), puis le lien du .txt part dans le circuit normal
    # d'un lien d'article : lecture, rédaction, slides, aperçu Telegram.
    import base64, hashlib, time, uuid
    import render_reel as R
    consigne = ("Ce PDF contient un article de presse. Transcris-le fidèlement en texte brut, dans sa langue d'origine, sans "
                "traduire, résumer ni commenter. Ligne 1 : « Média : » suivi du nom du journal ou du site (Ynet, Globes, The Marker…) "
                "s'il est visible, sinon « inconnu ». Ligne 2 : « Date : » et la date de publication si elle est visible. Puis le titre, "
                "le chapô et tout le corps de l'article, paragraphe par paragraphe, dans l'ordre de lecture. Ignore les menus, publicités, "
                "commentaires et articles liés. Si le PDF ne contient pas d'article, réponds seulement : PAS D'ARTICLE")
    if job.get("nom"):
        consigne += f" Indice pour le média : le fichier s'appelle « {job['nom']} » (le nom d'un site y figure souvent)."
    body = {"contents": [{"parts": [{"text": consigne},
                                    {"inlineData": {"mimeType": "application/pdf", "data": base64.b64encode(data).decode()}}]}]}
    d = R.first_ok([m for m in R.TEXT_MODELS if not m.startswith("gemma")], body)  # Gemini seul lit les PDF
    texte = "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"] if not p.get("thought")).strip()
    if len(texte) < 300 or texte.startswith("PAS D'ARTICLE"):
        raise SystemExit("Aucun article lisible dans ce PDF.")
    if job.get("caption"):
        texte = f"Note de l'administrateur : {job['caption']}\n\n" + texte
    cloud, key, secret = (os.environ[k].strip() for k in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET"))
    params = {"folder": "bizhakesef", "public_id": f"article-{job['unique']}.txt", "timestamp": str(int(time.time()))}
    sig = hashlib.sha1(("&".join(f"{k}={params[k]}" for k in sorted(params)) + secret).encode()).hexdigest()
    bd = uuid.uuid4().hex
    CRLF = "\r\n"
    morceaux = [f"--{bd}{CRLF}Content-Disposition: form-data; name=\"{k}\"{CRLF}{CRLF}{v}{CRLF}".encode()
                for k, v in {**params, "api_key": key, "signature": sig}.items()]
    morceaux.append(f"--{bd}{CRLF}Content-Disposition: form-data; name=\"file\"; filename=\"article.txt\"{CRLF}"
                    f"Content-Type: text/plain; charset=utf-8{CRLF}{CRLF}".encode() + texte.encode("utf-8") + CRLF.encode())
    corps = b"".join(morceaux) + f"--{bd}--{CRLF}".encode()
    req = urllib.request.Request(f"https://api.cloudinary.com/v1_1/{cloud}/raw/upload", data=corps,
                                 headers={"Content-Type": f"multipart/form-data; boundary={bd}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        lien = json.load(r)["secure_url"]
    print(len(texte), "caractères ->", lien)
    tell_make(lien)  # comme si l'administrateur avait envoyé ce lien au bot
    sys.exit()

Path("photo.jpg").write_bytes(data)
url = upload_image("photo.jpg", f"photo-{job['unique']}")
caption = (job.get("caption") or "").replace("|", "/")
tell_make(f"PHOTO|{job['unique']}|{url}|{caption}")
print(url)

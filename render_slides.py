"""Rend les slides d'un carrousel Bizhakesef (1080x1350) dans Chromium, les héberge chez Cloudinary
et renvoie leurs adresses au scénario Make. Remplace l'API HTML/CSS to Image (quota gratuit trop faible).

Usage : python render_slides.py job.json
job.json : {"id": "...", "source": "Globes", "date": "04/11/2026",
            "slides": [{"type": "cover", "kicker": "...", "titre": "...", "texte": "...", "chiffre": "...", "tendance": "..."}, ...]}
Variables : CLOUDINARY_*, MAKE_HOOK_URL, ADMIN_CHAT_ID ; PW_CHANNEL (« chrome » sur GitHub, « msedge » en local).
Option --local DOSSIER : écrit les images dans DOSSIER sans les envoyer (test).
"""
import hashlib, html, json, os, re, sys, time, urllib.request, uuid
from pathlib import Path

HERE = Path(__file__).parent
TEMPLATE = (HERE / "slides" / "slide.html").read_text(encoding="utf-8")
CSS = (HERE / "slides" / "slide.css").read_text(encoding="utf-8")


def page_html(values):
    body = re.sub(r"\{\{(\w+)\}\}", lambda m: html.escape(str(values.get(m.group(1), "") or ""), quote=True), TEMPLATE)
    return f'<!doctype html><html><head><meta charset="utf-8"><style>{CSS}</style></head><body>{body}</body></html>'


def serie(job):
    """Habillage propre à chaque série, reconnu au sur-titre de la couverture."""
    k = ((job.get("slides") or [{}])[0].get("kicker") or "").upper()
    return "portrait" if "PORTRAIT" in k else "savoir" if "SAVIEZ" in k else "bourse" if "SEMAINE EN CHIFFRES" in k else "actu"


def chiffre_court(c):
    """Ramène le chiffre clé à sa forme courte française : l'IA écrit parfois « NIS700million », « 78 milliards $ »
    ou « 130 magasins », trop longs pour tenir en très grand sur la slide."""
    c = (c or "").strip()
    if not c:
        return c
    t = re.sub(r"\bNIS\s*|\bshekels?\b|\bsh[ée]kels?\b", "₪", c, flags=re.I)
    t = re.sub(r"(?i)\b(milliards?|billions?|bn)\b", "Md", t)
    t = re.sub(r"(?i)\b(millions?|mn)\b", "M", t)
    t = re.sub(r"(?i)(\d)\s*(million|milliard|bn|mn)", lambda m: m.group(1) + ("Md" if m.group(2).lower() in ("milliard", "bn") else "M"), t)
    t = re.sub(r"(?i)\b(de|d')\s*(?=[$€₪]|dollars?|euros?)", "", t)
    t = re.sub(r"(?i)\bdollars?\b", "$", t); t = re.sub(r"(?i)\beuros?\b", "€", t)
    m = re.match(r"^([$€₪])\s*(.+)$", t)                 # « ₪700 M », « $1 Md » → « 700 M₪ », « 1 Md$ »
    if m and not re.search(r"[$€₪]", m.group(2)):
        t = m.group(2).strip() + m.group(1)
    t = re.sub(r"(\d)\s*(Md|M|k)?\s*([$€₪])", lambda m: f"{m.group(1)} {m.group(2) or ''}{m.group(3)}", t)
    t = re.sub(r"(\d)\s*(Md|M)\s*-\s*(\d+(?:[.,]\d+)?)\s*\2", r"\1-\3 \2", t)   # « 3M-10M » → « 3-10 M »
    t = re.sub(r"(\d)\s+(Md|M)\s+([$€₪])", r"\1 \2\3", t)
    t = re.sub(r"(\d)(Md|M)\s*([$€₪])", r"\1 \2\3", t)
    t = re.sub(r"(\d)\s*-\s*(\d[\d.,]*) (Md|M)\s*([$€₪])", r"\1-\2 \3\4", t)
    # un nom collé au nombre (« 130 magasins ») : le titre de la slide le dit déjà, on ne garde que le nombre
    t = re.sub(r"^([+\-−]?[\d.,  ]+)\s+[A-Za-zÀ-ÿ]{4,}.*$", r"\1", t)
    return re.sub(r"\s{2,}", " ", t).strip()


MAX_FAITS = 5  # carrousel d'actu : couverture, 5 faits au plus, « À retenir », fin = 8 slides


def nettoyer(job):
    """Garde-fous sur la sortie de l'IA, pour les carrousels d'actu :
    - retire les slides vides (une « À retenir » sans texte, un fait sans chiffre ni texte) ;
    - efface un titre qui ne fait que répéter le chiffre (« 239 » puis « 239 magasins ») ;
    - limite à MAX_FAITS slides de faits, les plus importants venant en premier."""
    if serie(job) != "actu":
        return [{**s, "chiffre": chiffre_court(s.get("chiffre"))} for s in job["slides"]]
    vide = lambda x: not (x or "").strip()
    norm = lambda x: re.sub(r"[\s  ]", "", (x or "").lower())
    out, faits, vus = [], 0, {""}
    for s in job["slides"]:
        s = dict(s)
        s["chiffre"] = chiffre_court(s.get("chiffre"))
        emo = (s.get("emoji") or "").strip()
        if emo in vus or s.get("type") == "cta" or "RETENIR" in (s.get("kicker") or "").upper():
            emo = ""  # un emoji ne sert qu'une fois, jamais sur « À retenir » ni sur la fin
        s["emoji"] = emo; vus.add(emo)
        if s.get("type") == "point":
            retenir = "RETENIR" in (s.get("kicker") or "").upper()
            if vide(s.get("texte")) and (retenir or vide(s.get("chiffre"))):
                continue
            if retenir and norm(s.get("titre")) in ("àretenir", "aretenir"):
                s["titre"] = ""
            if not vide(s.get("chiffre")) and norm(s.get("titre")).startswith(norm(s.get("chiffre"))):
                s["titre"] = ""
            if not retenir:
                faits += 1
                if faits > MAX_FAITS:
                    continue
        out.append(s)
    return out


def render_all(job, out_dir):
    from playwright.sync_api import sync_playwright
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    slides, files = job["slides"], []
    with sync_playwright() as pw:
        kw = {"channel": os.environ["PW_CHANNEL"]} if os.environ.get("PW_CHANNEL") else {}
        br = pw.chromium.launch(**kw)
        page = br.new_page(viewport={"width": 1080, "height": 1350}, device_scale_factor=1)
        for i, s in enumerate(slides):
            values = {**s, "num": i + 1, "total": job.get("total") or len(slides), "source": job.get("source", ""), "date": job.get("date", ""),
                      "serie": serie(job)}
            f = out_dir / f"slide-{i + 1}.html"
            f.write_text(page_html(values), encoding="utf-8")
            page.goto(f.resolve().as_uri(), wait_until="networkidle")
            page.evaluate("document.fonts.ready")
            page.wait_for_timeout(150)
            img = out_dir / f"slide-{i + 1}.jpg"
            page.screenshot(path=str(img), type="jpeg", quality=92, clip={"x": 0, "y": 0, "width": 1080, "height": 1350})
            files.append(img)
        br.close()
    return files


def upload_image(path, public_id):
    cloud, key, secret = (os.environ[k] for k in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET"))
    ts = str(int(time.time()))
    params = {"folder": "bizhakesef", "public_id": public_id, "timestamp": ts}
    sig = hashlib.sha1(("&".join(f"{k}={params[k]}" for k in sorted(params)) + secret).encode()).hexdigest()
    boundary = uuid.uuid4().hex
    body = b""
    for k, v in {**params, "api_key": key, "signature": sig}.items():
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"slide.jpg\"\r\n"
             "Content-Type: image/jpeg\r\n\r\n").encode() + Path(path).read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"https://api.cloudinary.com/v1_1/{cloud}/image/upload", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)["secure_url"]


def photo_telegram(file_id, public_id):
    """Photo envoyée au bot Telegram -> hébergée chez Cloudinary (le lien Telegram contient le jeton du bot)."""
    import io, urllib.parse
    tok = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/getFile?" + urllib.parse.urlencode({"file_id": file_id}), timeout=30) as r:
        path = json.load(r)["result"]["file_path"]
    with urllib.request.urlopen(f"https://api.telegram.org/file/bot{tok}/{path}", timeout=60) as r:
        data = r.read()
    f = Path(f"tg-{public_id}.jpg")
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        if im.mode in ("RGBA", "LA", "P", "PA") or "transparency" in im.info:  # PNG transparent : fond blanc (sinon noir, 14/12)
            im = im.convert("RGBA")
            fond = Image.new("RGBA", im.size, "white")
            fond.alpha_composite(im)
            im = fond
        im.convert("RGB").save(f, "JPEG", quality=92)
    except ImportError:
        f.write_bytes(data)
    return upload_image(f, public_id)


def modifier_couverture(job):
    """Retouche demandée sur Telegram : nouveau titre et/ou nouvelle photo de couverture ; seule la slide 1 est refaite.
    job : {"id", "urls": [slides actuelles], "edit": {"titre"?, "file_id"?, "sans_photo"?, "cover": secours}, "source", "date"}"""
    import base64
    sys.path.insert(0, str(HERE))
    import photo_choice as PC
    from notify import tell_make
    cle = f"slides-{job['id']}"
    base = PC.load_plan(cle) or {}
    e = job["edit"]
    cover = dict(base.get("cover") or e.get("cover") or {})
    cover["type"] = "cover"
    ts = str(int(time.time()))
    if e.get("titre"):
        cover["titre"] = e["titre"]
    if e.get("sans_photo"):
        cover["photo"] = cover["credit"] = ""
    if e.get("file_id"):
        cover["photo"] = photo_telegram(e["file_id"], f"couv-{job['id']}-{ts}")
        cover["credit"] = e.get("credit", "")  # légende de la photo sur Telegram, affichée après la source
    src, date = base.get("source", job.get("source", "")), base.get("date", job.get("date", ""))
    urls = job["urls"]
    vu = src + (f" · {cover['credit']}" if cover.get("credit") else "")
    f = render_all({"id": job["id"], "source": vu, "date": date, "slides": [cover], "total": len(urls)}, "slides_out")[0]
    urls = [upload_image(f, f"slide-{job['id']}-1-{ts}")] + urls[1:]  # nom neuf : pas d'ancienne image en cache
    PC.save_plan(cle, {"cover": cover, "source": src, "date": date})
    print("\n".join(urls))
    tell_make(f"SLIDES|{job['id']}|" + ",".join(urls) + "|" + base64.b64encode((cover.get("titre") or "").encode()).decode())


if __name__ == "__main__":
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    if job.get("edit"):
        modifier_couverture(job)
        sys.exit()
    if isinstance(job.get("slides"), str):  # Make peut transmettre le tableau sous forme de texte JSON
        job["slides"] = json.loads(job["slides"])
    job["slides"] = nettoyer(job)  # carrousels d'actu seulement (pas le bilan de la semaine, rendu par semaine.py)
    if "--local" in sys.argv:
        print([str(p) for p in render_all(job, sys.argv[sys.argv.index("--local") + 1])])
        sys.exit()
    files = render_all(job, "slides_out")
    urls = [upload_image(p, f"slide-{job['id']}-{i + 1}") for i, p in enumerate(files)]
    print("\n".join(urls))
    sys.path.insert(0, str(HERE))
    try:  # la couverture est gardée pour pouvoir la retoucher depuis Telegram (titre, photo)
        import photo_choice as PC
        PC.save_plan(f"slides-{job['id']}", {"cover": job["slides"][0], "source": job.get("source", ""), "date": job.get("date", "")})
    except Exception as e:
        print("couverture non enregistrée :", e, file=sys.stderr)
    from notify import tell_make
    tell_make(f"SLIDES|{job['id']}|" + ",".join(urls))

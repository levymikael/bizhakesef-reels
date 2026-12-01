"""Propositions de couvertures pour les stories à la une, générées par FLUX (Cloudflare Workers AI) et envoyées sur Telegram.
Déclenché à la main : repository_dispatch « couvertures ». Rien n'est publié sur Instagram."""
import base64, json, os, urllib.error, urllib.request, uuid
from concurrent.futures import ThreadPoolExecutor

ACC, TOK = os.environ["CLOUDFLARE_ACCOUNT_ID"].strip(), os.environ["CLOUDFLARE_API_TOKEN"].strip()
TG, CHAT = os.environ["TELEGRAM_BOT_TOKEN"].strip(), os.environ["ADMIN_CHAT_ID"].strip()
STYLE = ("single glossy 3D object, centered, occupying about 45% of the frame, lots of empty space around it, "
         "polished gold and deep royal blue materials, soft studio lighting, subtle reflection, "
         "plain smooth deep navy blue background with a soft blue radial glow behind the object, "
         "minimalist premium 3D icon render, no text, no letters, no words, no numbers")
VARIANTES = ["front view", "three-quarter view, slightly from above", "dramatic low angle, rim light"]
SUJETS = [
    ("Bizhakesef", "a thick golden coin standing upright with a simple abstract emblem"),
    ("Portraits (micro)", "a vintage golden studio microphone, like for an interview"),
    ("Portraits (buste)", "a golden classical bust sculpture of an anonymous person wearing a suit and tie, faceless smooth face"),
    ("Le saviez-vous", "a glowing golden light bulb with warm light inside"),
    ("La semaine", "four golden bars of a bar chart rising from left to right with a royal blue arrow going up"),
]


def gen(sujet, seed):
    r = urllib.request.Request(
        f"https://api.cloudflare.com/client/v4/accounts/{ACC}/ai/run/@cf/black-forest-labs/flux-1-schnell",
        json.dumps({"prompt": f"{sujet}, {VARIANTES[seed]}, {STYLE}", "steps": 8}).encode(),
        {"Authorization": f"Bearer {TOK}", "Content-Type": "application/json"})
    return base64.b64decode(json.load(urllib.request.urlopen(r, timeout=120))["result"]["image"])


def envoyer(images, legende):
    b = uuid.uuid4().hex
    media = [{"type": "photo", "media": f"attach://f{i}"} for i in range(len(images))]
    media[0]["caption"] = legende
    body = b""
    for k, v in {"chat_id": CHAT, "media": json.dumps(media, ensure_ascii=False)}.items():
        body += f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for i, img in enumerate(images):
        body += (f'--{b}\r\nContent-Disposition: form-data; name="f{i}"; filename="c{i}.jpg"\r\n'
                 f'Content-Type: image/jpeg\r\n\r\n').encode() + img + b"\r\n"
    body += f"--{b}--\r\n".encode()
    urllib.request.urlopen(urllib.request.Request(f"https://api.telegram.org/bot{TG}/sendMediaGroup", body,
                                                  {"Content-Type": f"multipart/form-data; boundary={b}"}), timeout=60)

if os.environ.get("SUJETS", "").strip() not in ("", "null"):  # sujets passés dans le déclenchement
    SUJETS = json.loads(os.environ["SUJETS"])

with ThreadPoolExecutor(4) as ex:
    for nom, sujet in SUJETS:
        res = []
        for f in [ex.submit(gen, sujet, s) for s in range(3)]:
            try:
                res.append(f.result())
            except urllib.error.HTTPError as e:
                print(nom, "échec :", e, e.read()[:300])
            except Exception as e:
                print(nom, "échec :", e)
        if res:
            envoyer(res, f"🎨 Couverture « {nom} » : {len(res)} propositions (rognées en rond sur Instagram).")
            print(nom, "envoyé", len(res))

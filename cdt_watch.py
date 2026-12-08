#!/usr/bin/env python3
"""Surveille les cahiers de texte Cahier de Prépa et envoie un mail si ça change."""
import hashlib, json, os, re, smtplib
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

BASE = "https://cahier-de-prepa.fr/pt*-loritz"
SUBJECTS = {
    "phys": "Physique-Chimie",
    # "math": "Mathématiques",   # à décommenter quand le cdt de maths sera activé
}
STATE = Path(__file__).with_name("state.json")
TZ = ZoneInfo("Europe/Paris")
DEBUG = os.getenv("DEBUG") == "1"
FORCE = os.getenv("FORCE") == "1"


def should_run(now):
    """Créneaux (heure de Paris) : dim. 13h-19h toutes les 15 min, heure pleine 7h-22h,
    ~6h55 et 23h30."""
    m = now.hour * 60 + now.minute
    if now.weekday() == 6 and 13 * 60 <= m < 19 * 60:
        return True
    if 7 <= now.hour <= 22 and now.minute < 15:
        return True
    if 6 * 60 + 55 <= m < 7 * 60:
        return True
    if 23 * 60 + 30 <= m < 23 * 60 + 45:
        return True
    return False


def login(session):
    r = session.post(
        f"{BASE}/ajax.php",
        data={
            "connexion": 1,
            "login": os.environ["CDP_LOGIN"],
            "motdepasse": os.environ["CDP_PASSWORD"],
            "autoconnexion": 0,
        },
        timeout=30,
    )
    r.raise_for_status()
    print("Réponse connexion :", r.text[:200].replace("\n", " "))


def fetch_entries(session, key):
    r = session.get(f"{BASE}/cdt?{key}", timeout=30)
    r.raise_for_status()
    if DEBUG:
        Path(f"debug_{key}.html").write_text(r.text, encoding="utf-8")
    soup = BeautifulSoup(r.text, "html.parser")
    if "Mauvais paramètre" in soup.get_text():
        raise RuntimeError(f"Page '{key}' : 'Mauvais paramètre d'accès' (cdt non activé ?)")
    entries = {}
    for i, art in enumerate(soup.find_all("article")):
        text = art.get_text("\n", strip=True)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n+", "\n", text)
        entries[art.get("id") or f"idx{i}"] = text
    return entries


def digest(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def send_mail(subject, body):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ["SMTP_USER"]
    msg["To"] = os.environ["MAIL_TO"]
    msg.set_content(body)
    host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    with smtplib.SMTP_SSL(host, 465, timeout=30) as smtp:
        smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(msg)


def main():
    now = datetime.now(TZ)
    if not (FORCE or should_run(now)):
        print(f"{now:%a %H:%M} : hors créneau, rien à faire.")
        return

    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (cdt-watch perso)"
    if os.getenv("CDP_LOGIN"):
        login(session)

    updates, started = [], []
    for key, name in SUBJECTS.items():
        entries = fetch_entries(session, key)
        old = state.get(key)
        if old and not entries:
            raise RuntimeError(f"{name} : page vide alors que l'état précédent contenait "
                               "des entrées (connexion expirée ?). État conservé.")
        new = {k: digest(t) for k, t in entries.items()}
        link = f"{BASE}/cdt?{key}"
        if old is None:
            started.append(f"{name} : {len(entries)} entrée(s) suivie(s).")
        else:
            for k, t in entries.items():
                if k not in old:
                    updates.append(f"[NOUVEAU] {name}\n{t[:1500]}\n{link}")
                elif old[k] != new[k]:
                    updates.append(f"[MODIFIÉ] {name}\n{t[:1500]}\n{link}")
        state[key] = new

    # Le mail part AVANT la sauvegarde de l'état : s'il échoue, on réessaie au prochain passage.
    if started:
        send_mail("Surveillance cahier de texte activée", "\n".join(started))
    if updates:
        send_mail(f"Cahier de texte : {len(updates)} mise(s) à jour",
                  "\n\n-----\n\n".join(updates))
    STATE.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"OK : {len(updates)} mise(s) à jour détectée(s).")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Surveille les cahiers de texte Cahier de Prépa et envoie un joli mail si ça change."""
import hashlib, html, json, os, re, smtplib
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

import agenda
import rendu

BASE = "https://cahier-de-prepa.fr/pt*-loritz"
SUBJECTS = {
    # clé : (nom, emoji, début du titre des événements dans Google Agenda)
    "phys": ("Physique-Chimie", "⚛️", "Physique"),
    # "math": ("Mathématiques", "📐", "Maths"),   # à décommenter quand le cdt de maths sera activé
}
MAX_FULL = 10  # nb max d'entrées par matière dans le mail "contenu actuel"
# Un bloc commençant par un de ces mots marque le début de la partie "À faire"
HOMEWORK_RE = re.compile(r"\W*(travail (à|a) faire|travail pour|à faire|a faire|devoirs?\b)", re.I)

STATE = Path(__file__).with_name("state.json")
TZ = ZoneInfo("Europe/Paris")
DEBUG = os.getenv("DEBUG") == "1"
FORCE = os.getenv("FORCE") == "1"
FULL = os.getenv("FULL") == "1"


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
        # Clé = titre (date + horaire), stable même si l'ordre des séances change
        key_id = art.get("id") or (text.split("\n")[0] if text else f"idx{i}")
        while key_id in entries:
            key_id += "+"
        entries[key_id] = (text, str(art))
    return entries


def digest(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def make_item(subject, emoji, keyword, link, tag, entry):
    """Découpe une entrée en titre / programme / à faire, en gardant la mise en forme."""
    text, article = entry
    title = text.split("\n")[0] if text else "(entrée vide)"
    root = rendu.parse_article(article, link)
    content, todo = rendu.split_homework(root, HOMEWORK_RE)
    return {"subject": subject, "emoji": emoji, "keyword": keyword, "link": link, "tag": tag,
            "title": title,
            "content": (rendu.to_html(content), rendu.to_text(content)),
            "todo": (rendu.to_html(todo), rendu.to_text(todo)),
            "calendar": rendu.to_calendar(content + todo)}


def card_html(item, body, accent):
    badge = ""
    if item["tag"]:
        col = "#2e7d32" if item["tag"] == "NOUVEAU" else "#ef6c00"
        badge = (f"<span style='background:{col};color:#fff;font-size:11px;"
                 f"padding:2px 6px;border-radius:4px;margin-right:6px'>{item['tag']}</span>")
    return (f"<div style='border-left:4px solid {accent};background:#f7f7f9;"
            f"padding:8px 12px;margin:8px 0;border-radius:4px'>"
            f"<div style='font-weight:bold'>{badge}{html.escape(item['title'])}</div>"
            f"<div style='margin-top:4px;font-size:14px'>{body}</div></div>")


def build_mail(items, intro):
    """Retourne (texte, html) : par matière, d'abord 'À faire' puis 'Au programme'."""
    h = [f"<div style='font-family:Arial,sans-serif;max-width:600px;color:#222'>"
         f"<p style='font-size:15px'>{html.escape(intro)}</p>"]
    t = [intro, ""]
    subjects = []
    for it in items:
        if it["subject"] not in subjects:
            subjects.append(it["subject"])
    for sub in subjects:
        its = [i for i in items if i["subject"] == sub]
        h.append(f"<h2 style='border-bottom:2px solid #ddd;padding-bottom:4px'>"
                 f"{its[0]['emoji']} {html.escape(sub)}</h2>")
        t.append(f"{its[0]['emoji']} {sub.upper()}")
        todos = [i for i in its if i["todo"][0]]
        progs = [i for i in its if i["content"][0]]
        if todos:
            h.append("<h3 style='margin-bottom:0'>📝 À faire</h3>")
            t.append("  📝 À faire")
            for i in todos:
                h.append(card_html(i, i["todo"][0], "#d32f2f"))
                t.append(f"   - {'[' + i['tag'] + '] ' if i['tag'] else ''}{i['title']}")
                t.extend(f"       {l}" for l in i["todo"][1])
        if progs:
            h.append("<h3 style='margin-bottom:0'>📖 Au programme</h3>")
            t.append("  📖 Au programme")
            for i in progs:
                h.append(card_html(i, i["content"][0], "#1976d2"))
                t.append(f"   - {'[' + i['tag'] + '] ' if i['tag'] else ''}{i['title']}")
                t.extend(f"       {l}" for l in i["content"][1])
        if not todos and not progs:
            for i in its:
                h.append(card_html(i, "", "#888"))
                t.append(f"   - {i['title']}")
        h.append(f"<p><a href='{its[0]['link']}'>Ouvrir le cahier de texte</a></p>")
        t.append(f"  {its[0]['link']}")
        t.append("")
    h.append("</div>")
    return "\n".join(t), "".join(h)


def send_mail(subject, text, html_body):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ["SMTP_USER"]
    msg["To"] = os.environ["MAIL_TO"]
    msg.set_content(text)
    msg.add_alternative(html_body, subtype="html")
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

    updates, dump, current, started = [], [], [], False
    for key, (name, emoji, keyword) in SUBJECTS.items():
        entries = fetch_entries(session, key)
        old = state.get(key)
        if old and not entries:
            raise RuntimeError(f"{name} : page vide alors que l'état précédent contenait "
                               "des entrées (connexion expirée ?). État conservé.")
        new = {k: digest(t) for k, (t, _) in entries.items()}
        known = set((old or {}).values())
        link = f"{BASE}/cdt?{key}"
        for n, (k, entry) in enumerate(entries.items()):
            tag = None
            if old is not None and new[k] not in known:
                tag = "MODIFIÉ" if k in old else "NOUVEAU"
            item = make_item(name, emoji, keyword, link, tag, entry)
            if n < MAX_FULL:
                dump.append(item)
            current.append(item)
            if tag:
                updates.append(item)
        if old is None:
            started = True
        state[key] = new

    # Agenda : une panne ne doit pas bloquer le mail, elle y est signalée.
    report = None
    if updates or FULL:
        try:
            todo_sync = [dict(i, tag=i["tag"] or "SYNC") for i in current] if FULL else current
            report = agenda.sync(todo_sync)
        except Exception as e:
            report = f"⚠️ Agenda non mis à jour : {e}"
        if report:
            print(report)
    suffix = f" {report}" if report else ""

    # Les mails partent AVANT la sauvegarde de l'état : si l'envoi échoue, on réessaie ensuite.
    if started or FULL:
        intro = ("Surveillance activée ! " if started else "") + \
                "Voici le contenu actuel de ton cahier de texte :"
        if not dump:
            intro += " (aucune entrée sur la page pour l'instant)"
        text, htm = build_mail(dump, intro + suffix)
        send_mail("📚 Cahier de texte : " + ("surveillance activée" if started else "contenu actuel"),
                  text, htm)
    if updates:
        text, htm = build_mail(updates, "Du nouveau sur ton cahier de texte :" + suffix)
        send_mail(f"📚 Cahier de texte : {len(updates)} mise(s) à jour", text, htm)

    STATE.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"OK : {len(updates)} mise(s) à jour détectée(s).")


if __name__ == "__main__":
    main()

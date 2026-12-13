#!/usr/bin/env python3
"""Surveille les cahiers de texte Cahier de Prépa et envoie un joli mail si ça change."""
import hashlib, html, json, os, re, smtplib, time
from datetime import date, datetime, timedelta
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
    # Agenda de Cahier de Prépa (cours, devoirs maison, colles...) : les profs de maths et de SII
    # y écrivent ; la matière de chaque événement est détectée dans fetch_agenda().
    "agenda": ("Agenda", "📅", None),
    # "math": ("Mathématiques", "📐", "Maths"),   # cdt de maths, à activer quand il existera
}
MAX_FULL = 20  # nb max d'entrées par matière dans le mail "contenu actuel"
# Repère de numérotation des semaines (&n=) : la semaine du 7/12/2026 est la n°15.
# À mettre à jour à la prochaine année scolaire.
WEEK_REF, WEEK_REF_N = date(2026, 12, 7), 15
# Un bloc commençant par un de ces mots marque le début de la partie "À faire"
HOMEWORK_RE = re.compile(r"\W*(travail (à|a) faire|travail pour|à faire|a faire|devoirs?\b)", re.I)

STATE = Path(__file__).with_name("state.json")
TZ = ZoneInfo("Europe/Paris")
DEBUG = os.getenv("DEBUG") == "1"
FULL = os.getenv("FULL") == "1"


class AccessError(RuntimeError):
    """Connexion à Cahier de Prépa impossible ou page inaccessible."""


def week_numbers(today):
    """Numéros de la semaine en cours et de la suivante."""
    monday = today - timedelta(days=today.weekday())
    n = WEEK_REF_N + (monday - WEEK_REF).days // 7
    return [n, n + 1]


RETRY_PAUSE, RETRY_WINDOW = 300, 1200  # nouvel essai toutes les 5 min, abandon après 20 min
_first_failure = None


def with_retries(action):
    """Panne du site (erreur 5xx, réseau) : on réessaie toutes les 5 min pendant 20 min,
    et ce n'est qu'après que l'alerte est envoyée."""
    global _first_failure
    while True:
        try:
            result = action()
            _first_failure = None
            return result
        except requests.RequestException as e:
            now = time.monotonic()
            _first_failure = _first_failure if _first_failure is not None else now
            if now - _first_failure + RETRY_PAUSE > RETRY_WINDOW:
                raise AccessError(f"site injoignable ou en panne depuis "
                                  f"{int((now - _first_failure) // 60)} min ({e})") from e
            print(f"Échec ({e}), nouvel essai dans {RETRY_PAUSE // 60} min.", flush=True)
            time.sleep(RETRY_PAUSE)


def login(session):
    def attempt():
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
        return r

    r = with_retries(attempt)
    print("Réponse connexion :", r.text[:200].replace("\n", " "))


def fetch_entries(session, key, weeks):
    entries = {}
    for week in weeks:
        def attempt():
            r = session.get(f"{BASE}/cdt?{key}&n={week}", timeout=30)
            r.raise_for_status()
            return r

        r = with_retries(attempt)
        if DEBUG:
            Path(f"debug_{key}_{week}.html").write_text(r.text, encoding="utf-8")
        soup = BeautifulSoup(r.text, "html.parser")
        page = soup.get_text()
        if "Veuillez entrer votre identifiant" in page:
            raise AccessError("le site affiche la page de connexion (identifiants refusés ?)")
        if "Mauvais paramètre" in page:
            raise AccessError(f"'Mauvais paramètre d'accès' (cdt '{key}', semaine {week})")
        for i, art in enumerate(soup.find_all("article")):
            text = art.get_text("\n", strip=True)
            text = re.sub(r"[ \t]+", " ", text)
            text = re.sub(r"\n+", "\n", text)
            if "Aucun résultat n'a été trouvé" in text:
                continue
            # Clé = titre (date + horaire), stable même si l'ordre des séances change
            key_id = art.get("id") or (text.split("\n")[0] if text else f"s{week}-{i}")
            while key_id in entries:
                key_id += "+"
            entries[key_id] = (text, str(art))
    return entries


MONTHS = {m: i + 1 for i, m in enumerate(
    "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split())}
DAYS = "Lundi Mardi Mercredi Jeudi Vendredi Samedi Dimanche".split()
# Matières de l'agenda : (nom, emoji, mot-clé du titre des événements Google Agenda)
AGENDA_SUBJECTS = {
    "maths": ("Mathématiques", "📐", "Maths"),
    "sii": ("Sciences de l'ingénieur", "⚙️", "SII"),
}
AGENDA_DETECT = [("sii", re.compile(r"ing[ée]nieur|industrielles?|\bSII\b|\bSI\b", re.I)),
                 ("maths", re.compile(r"math", re.I))]
AGENDA_DEFAULT = "maths"  # événement sans matière reconnaissable (ex. « Devoir maison »)
SKIP_AGENDA = re.compile(r"vacances|férié", re.I)
WORK_AGENDA = re.compile(r"devoir|\bdm\b|à rendre|exercice|préparez|travail", re.I)


def agenda_subject(kind_text, body_text):
    """Matière d'un événement : d'abord son titre, puis son contenu, sinon la matière par défaut."""
    for text in (kind_text, body_text):
        for subject, regex in AGENDA_DETECT:
            if regex.search(text):
                return subject
    return AGENDA_DEFAULT


def agenda_months(today):
    """Mois en cours et suivant, au format ?mois=AAMM de Cahier de Prépa."""
    nxt = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
    return [f"{d:%y%m}" for d in (today, nxt)]


def fetch_agenda(session, key, months):
    """Événements de l'agenda mis au même format que les séances du cahier de texte :
    titre 'Vendredi 18/12/2026 : Devoir maison', repérable par agenda.parse_slot()."""
    entries = {}
    for month in months:
        def attempt():
            r = session.get(f"{BASE}/agenda?mois={month}", timeout=30)
            r.raise_for_status()
            return r

        r = with_retries(attempt)
        if DEBUG:
            Path(f"debug_{key}_{month}.html").write_text(r.text, encoding="utf-8")
        soup = BeautifulSoup(r.text, "html.parser")
        if "Veuillez entrer votre identifiant" in soup.get_text():
            raise AccessError("le site affiche la page de connexion (identifiants refusés ?)")
        for art in soup.find_all("article"):
            when, kind = art.find("h3"), art.find("h4")
            m = re.search(r"^Le \w+ (\d{1,2})(?:er)? (\S+) (\d{4})",
                          when.get_text(" ", strip=True)) if when else None
            if not m or not kind or m[2] not in MONTHS:
                continue  # événement sur plusieurs jours ("Du ... au ...") ou illisible
            kind_text = kind.get_text(" ", strip=True)
            if SKIP_AGENDA.search(kind_text):
                continue
            body = "".join(str(x) for x in kind.find_next_siblings())
            day = date(int(m[3]), MONTHS[m[2]], int(m[1]))
            title = f"{DAYS[day.weekday()]} {day:%d/%m/%Y} : {kind_text}"
            marker = "<h5>Travail à faire</h5>" if WORK_AGENDA.search(kind_text + body) else ""
            html_art = f"<article><h3>{html.escape(title)}</h3>{marker}{body}</article>"
            text = BeautifulSoup(html_art, "html.parser").get_text("\n", strip=True)
            key_id = title
            while key_id in entries:
                key_id += "+"
            entries[key_id] = (text, html_art,
                               agenda_subject(kind_text, BeautifulSoup(body, "html.parser").get_text(" ")))
    return entries


def digest(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def make_item(subject, emoji, keyword, link, tag, entry):
    """Découpe une entrée en titre / programme / à faire, en gardant la mise en forme."""
    text, article = entry[0], entry[1]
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


BUTTON_COLOR = "#603284"  # violet de Loritz (violetP de monstyle.sty)


def button_html(link):
    label = "Ouvrir l'agenda" if link.endswith("/agenda") else "Ouvrir le cahier de texte"
    return (f"<p style='margin:16px 0'><a href='{link}' style='display:inline-block;"
            f"background:{BUTTON_COLOR};color:#ffffff;text-decoration:none;font-weight:bold;"
            f"font-size:15px;padding:11px 22px;border-radius:999px'>📅 {label}</a></p>")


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
        h.append(button_html(its[0]["link"]))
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


def alert_access(state, error):
    """Un seul mail d'alerte par panne (l'indicateur est effacé au premier succès)."""
    print(f"Accès impossible : {error}")
    if state.get("_alerte"):
        return
    msg = (f"Le bot n'arrive pas à lire ton cahier de texte : {error}. "
           "Aucune nouveauté ne sera détectée tant que ce n'est pas réglé.")
    send_mail("⚠️ Cahier de texte : connexion impossible", msg, f"<p>{html.escape(msg)}</p>")
    state["_alerte"] = True
    save_state(state)


def save_state(state):
    STATE.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")


def main():
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    weeks = week_numbers(datetime.now(TZ).date())
    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (cdt-watch perso)"
    if os.getenv("CDP_LOGIN"):
        try:
            login(session)
        except AccessError as e:
            alert_access(state, e)
            return

    updates, dump, current, started = [], [], [], False
    for key, (name, emoji, keyword) in SUBJECTS.items():
        try:
            if key == "agenda":
                entries = fetch_agenda(session, key, agenda_months(datetime.now(TZ).date()))
            else:
                entries = fetch_entries(session, key, weeks)
        except AccessError as e:
            alert_access(state, e)
            return
        old = state.get(key)
        if old is None and key == "agenda":
            old = {}  # première activation : ce que le prof a déjà écrit compte comme nouveau
        new = {k: digest(v[0]) for k, v in entries.items()}
        known = set((old or {}).values())
        link = f"{BASE}/agenda" if key == "agenda" else f"{BASE}/cdt?{key}"
        for n, (k, entry) in enumerate(entries.items()):
            tag = None
            if old is not None and new[k] not in known:
                tag = "MODIFIÉ" if k in old else "NOUVEAU"
            if key == "agenda":
                name, emoji, keyword = AGENDA_SUBJECTS[entry[2]]
            item = make_item(name, emoji, keyword, link, tag, entry)
            if n < MAX_FULL:
                dump.append(item)
            current.append(item)
            if tag:
                updates.append(item)
        if old is None:
            started = True
        # On garde l'historique : une page momentanément vide ne fait rien réannoncer
        state[key] = {**(old or {}), **new}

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

    state.pop("_alerte", None)
    save_state(state)
    print(f"OK : {len(updates)} mise(s) à jour détectée(s).")


if __name__ == "__main__":
    main()

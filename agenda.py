"""Recopie le cahier de texte dans la description des événements Google Agenda."""
import json, os, re
from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Paris")
MARKER = "📖 Cahier de texte"
API = "https://www.googleapis.com/calendar/v3/calendars"
TITLE_RE = re.compile(r"(\d{2}/\d{2}/\d{4})(?:\s+de\s+(\d{1,2})h(\d{2})?\s+à\s+(\d{1,2})h(\d{2})?)?")


def parse_slot(title):
    """'Lundi 07/12/2026 de 8h00 à 10h00 : Cours' -> (jour, début, fin)."""
    m = TITLE_RE.search(title)
    if not m:
        return None
    day = datetime.strptime(m[1], "%d/%m/%Y").replace(tzinfo=TZ)
    if m[2] is None:
        return day, None, None
    start = day.replace(hour=int(m[2]), minute=int(m[3] or 0))
    end = day.replace(hour=int(m[4]), minute=int(m[5] or 0))
    return day, start, end


def kind_of(title):
    """Nature de la séance d'après son titre : td, tp ou cours."""
    if re.search(r"travaux dirigés|\bTD\b", title, re.I):
        return "td"
    if re.search(r"travaux pratiques|\bTP\b", title, re.I):
        return "tp"
    return "cours"


def find_event(events, slot, keyword, title=""):
    """Événement de la matière (mot entier dans son titre : « Maths TD », « TD SII »...)."""
    word = re.compile(rf"\b{re.escape(keyword)}\b", re.I)
    cands = [e for e in events
             if word.search(e.get("summary", "")) and "dateTime" in e.get("start", {})]
    _, start, end = slot
    if start is None:
        # Sans horaire : la séance de même nature (TD, TP, cours), sinon la première du jour.
        kind = kind_of(title)

        def mismatch(e):
            summary = e.get("summary", "")
            own = "td" if re.search(r"\bTD\b", summary) else "tp" if re.search(r"\bTP\b", summary) else "cours"
            return own != kind

        return min(cands, key=lambda e: (mismatch(e), e["start"]["dateTime"]), default=None)

    def overlap(e):
        a = datetime.fromisoformat(e["start"]["dateTime"].replace("Z", "+00:00"))
        b = datetime.fromisoformat(e["end"]["dateTime"].replace("Z", "+00:00"))
        return (min(b, end) - max(a, start)).total_seconds()

    best = max(cands, key=overlap, default=None)
    return best if best and overlap(best) > 0 else None


def merge_description(old, block):
    """Garde ce qui précède le repère (salle, prof...) et remplace la suite."""
    base = (old or "").split(MARKER)[0]
    if "<" not in base:
        base = base.strip().replace("\n", "<br>")
    base = re.sub(r"(?:\s|<br\s*/?>|<b>)+$", "", base)
    return (base + "<br><br>" if base else "") + f"{MARKER}<br>{block}"


def sync(items):
    """items : tous les articles en cours. Ne modifie que les événements ayant du nouveau
    (champ tag non vide). Retourne une ligne de compte rendu, ou None si non configuré."""
    key, calendar = os.getenv("GOOGLE_SA_KEY"), os.getenv("CALENDAR_ID")
    if not key or not calendar:
        print("Agenda non configuré (secrets GOOGLE_SA_KEY / CALENDAR_ID absents).")
        return None

    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account

    creds = service_account.Credentials.from_service_account_info(
        json.loads(key), scopes=["https://www.googleapis.com/auth/calendar.events"])
    session = AuthorizedSession(creds)
    url = f"{API}/{quote(calendar)}/events"

    days, matched, missing = {}, {}, []
    for it in items:
        slot = parse_slot(it["title"])
        event = None
        if slot:
            day = slot[0]
            if day not in days:
                r = session.get(url, timeout=30, params={
                    "singleEvents": "true", "timeMin": day.isoformat(),
                    "timeMax": (day + timedelta(days=1)).isoformat()})
                r.raise_for_status()
                days[day] = r.json().get("items", [])
            event = find_event(days[day], slot, it["keyword"], it["title"])
        if event:
            matched.setdefault(event["id"], (event, []))[1].append(it)
        elif it["tag"]:
            missing.append(it["title"])

    done = 0
    for event_id, (event, its) in matched.items():
        if not any(i["tag"] for i in its):
            continue
        block = "<br>".join(i["calendar"] for i in its)
        desc = merge_description(event.get("description"), block)
        # singleEvents=true : seule l'occurrence de ce jour est modifiée, pas la série.
        r = session.patch(f"{url}/{event_id}", json={"description": desc}, timeout=30)
        r.raise_for_status()
        done += 1

    report = f"📅 Agenda : {done} événement(s) mis à jour."
    if missing:
        report += " Sans événement correspondant : " + " ; ".join(missing)
    return report

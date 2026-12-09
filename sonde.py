"""Sonde temporaire : articles de l'agenda."""
import re, requests
from bs4 import BeautifulSoup
import cdt_watch as w

s = requests.Session(); s.headers["User-Agent"] = "Mozilla/5.0 (cdt-watch perso)"
w.login(s)
def show(u):
    q = s.get(f"{w.BASE}/{u}", timeout=30)
    sp = BeautifulSoup(q.text, "html.parser")
    arts = [re.sub(r"\s+", " ", a.get_text(" ", strip=True))[:200] for a in sp.find_all("article")]
    nav = [(a.get("class"), a["href"]) for a in sp.select("p.topbarre a[href]")]
    print("PAGE", u, q.status_code, "articles:", arts, "nav:", nav)
    return sp
show("agenda?vue=semaine")
show("agenda?vue=mois")
show("agenda?mois=2612")
sp = show("agenda?vue=semaine&semaine=2")
for u in ("agenda?semaine=2612141", "agenda?vue=semaine&mois=2612"):
    show(u)

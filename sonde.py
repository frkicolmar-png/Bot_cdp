"""Affiche la structure de la page agenda (usage ponctuel, temporaire)."""
import os, re, requests
from bs4 import BeautifulSoup
import cdt_watch as w

s = requests.Session(); s.headers["User-Agent"] = "Mozilla/5.0 (cdt-watch perso)"
w.login(s)
r = s.get(f"{w.BASE}/agenda", timeout=30)
print("STATUT", r.status_code, "taille", len(r.text))
soup = BeautifulSoup(r.text, "html.parser")
for t in soup(["script", "style", "nav", "link", "meta"]): t.decompose()
main = soup.find("section") or soup.find("article") or soup.body
html = re.sub(r"\n\s*\n+", "\n", str(main))
print(html[:14000])
print("LIENS", [(a.get_text(strip=True)[:30], a["href"]) for a in soup.find_all("a", href=True)
                if any(k in a["href"] for k in ("agenda", "ics", "ical", "download"))][:15])

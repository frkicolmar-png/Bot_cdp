"""Sonde temporaire : détail des événements de l'agenda."""
import re, requests
from bs4 import BeautifulSoup
import cdt_watch as w

s = requests.Session(); s.headers["User-Agent"] = "Mozilla/5.0 (cdt-watch perso)"
w.login(s)
r = s.get(f"{w.BASE}/agenda", timeout=30)
soup = BeautifulSoup(r.text, "html.parser")
print("SCRIPTS", [t.get("src") for t in soup.find_all("script") if t.get("src")])
for t in soup.find_all("script"):
    if not t.get("src") and t.string and ("agenda" in t.string or "data-id" in t.string):
        print("INLINE", t.string[:1500])
for u in ("agenda?vue=semaine", "agenda?mois=2612"):
    q = s.get(f"{w.BASE}/{u}", timeout=30)
    sp = BeautifulSoup(q.text, "html.parser")
    for t in sp(["script", "style", "link", "meta"]): t.decompose()
    ev = [str(e)[:600] for e in sp.find_all(attrs={"data-id": True})]
    print("VUE", u, q.status_code, len(q.text), "evts:", ev[:6])
for i in (18, 19):
    for url, kw in ((f"{w.BASE}/ajax.php", {"params": {"agenda": 1, "id": i}}),
                    (f"{w.BASE}/agenda?id={i}", {}),
                    (f"{w.BASE}/ajax.php", {"data": {"action": "agenda", "id": i}, "method": "post"})):
        m = kw.pop("method", "get")
        q = s.request(m, url, timeout=30, **kw)
        print("DETAIL", i, m, url[-30:], kw, q.status_code, re.sub(r"\s+", " ", q.text)[:500])

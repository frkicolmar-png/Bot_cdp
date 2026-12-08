"""Mise en forme : HTML du cahier de texte nettoyé + conversion du LaTeX simple."""
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

# ---------- LaTeX simple ----------
SYMBOLS = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε",
    "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ", "iota": "ι", "kappa": "κ",
    "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π", "rho": "ρ", "sigma": "σ",
    "tau": "τ", "upsilon": "υ", "phi": "φ", "varphi": "φ", "chi": "χ", "psi": "ψ",
    "omega": "ω", "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ",
    "Pi": "Π", "Sigma": "Σ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    "times": "×", "cdot": "·", "pm": "±", "to": "→", "rightarrow": "→", "Rightarrow": "⇒",
    "leftrightarrow": "↔", "Leftrightarrow": "⇔", "approx": "≈", "simeq": "≃", "sim": "∼",
    "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "neq": "≠", "ll": "≪", "gg": "≫",
    "infty": "∞", "partial": "∂", "nabla": "∇", "propto": "∝", "circ": "°",
    "ln": "ln", "log": "log", "exp": "exp", "cos": "cos", "sin": "sin", "tan": "tan",
}
MATH_RE = re.compile(r"\$\$(.+?)\$\$|\$([^$\n]+?)\$|\\\((.+?)\\\)|\\\[(.+?)\\\]", re.S)


def _convert(expr):
    """Retourne une liste de (type, texte) ou None si l'expression est trop complexe."""
    s = re.sub(r"\\(?:mathrm|text|mathit|mathcal)\s*\{([^{}]*)\}", r"\1", expr)
    s = re.sub(r"\\[,;: !]", " ", s)
    unknown = []

    def symbol(m):
        if m.group(1) not in SYMBOLS:
            unknown.append(m.group(1))
            return m.group(0)
        char = SYMBOLS[m.group(1)]
        # comme en LaTeX, "\Delta U" donne "ΔU"
        return char if char.isalpha() and len(char) == 1 else char + m.group(2)

    s = re.sub(r"\\([A-Za-z]+)( *)", symbol, s)
    s = s.replace("^°", "°")
    if unknown or "\\" in s:
        return None
    parts, pos = [], 0
    for m in re.finditer(r"([_^])(?:\{([^{}]*)\}|(\S))", s):
        parts.append(("", s[pos:m.start()]))
        parts.append(("sub" if m.group(1) == "_" else "sup", m.group(2) or m.group(3)))
        pos = m.end()
    parts.append(("", s[pos:]))
    if any(c in t for _, t in parts for c in "{}_^"):
        return None
    return [(k, t) for k, t in parts if t]


def convert_math(soup):
    """Remplace en place le LaTeX simple ; laisse intact ce qui est trop complexe."""
    for node in list(soup.find_all(string=MATH_RE)):
        text, pos, new = str(node), 0, []
        for m in MATH_RE.finditer(text):
            parts = _convert(next(g for g in m.groups() if g is not None).strip())
            if parts is None:
                continue
            new.append(NavigableString(text[pos:m.start()]))
            for kind, chunk in parts:
                if kind:
                    tag = soup.new_tag(kind)
                    tag.string = chunk
                    new.append(tag)
                else:
                    new.append(NavigableString(chunk))
            pos = m.end()
        if new:
            new.append(NavigableString(text[pos:]))
            node.replace_with(*new)


# ---------- Nettoyage du HTML ----------
HEADING_SIZES = {"h1": 20, "h2": 18, "h3": 17, "h4": 16, "h5": 15, "h6": 14}
ALLOWED = set(HEADING_SIZES) | {
    "p", "div", "span", "br", "ul", "ol", "li", "strong", "b", "em", "i", "u", "s", "sub",
    "sup", "table", "thead", "tbody", "tr", "td", "th", "a", "hr", "pre", "code", "blockquote",
}
STYLES = {"color", "background-color", "font-size", "font-weight", "font-style",
          "text-decoration", "text-align"}


def _clean(root, base_url):
    for c in root.find_all(string=lambda s: isinstance(s, Comment)):
        c.extract()
    for tag in root.find_all(["script", "style", "button", "form", "input"]):
        tag.decompose()
    for tag in list(root.find_all(True)):
        if tag.name == "img":
            tag.replace_with(f"[image{' : ' + tag['alt'] if tag.get('alt') else ''}]")
            continue
        if tag.name not in ALLOWED:
            tag.unwrap()
            continue
        attrs = {}
        style = ";".join(d.strip() for d in tag.get("style", "").split(";")
                         if d.split(":")[0].strip().lower() in STYLES)
        if tag.name in HEADING_SIZES:
            style = f"font-size:{HEADING_SIZES[tag.name]}px;margin:10px 0 4px;{style}"
        elif tag.name == "p":
            style = f"margin:4px 0;{style}"
        elif tag.name in ("ul", "ol"):
            style = f"margin:4px 0;padding-left:22px;{style}"
        elif tag.name in ("td", "th"):
            style = f"border:1px solid #ccc;padding:3px 6px;{style}"
        elif tag.name == "table":
            style = f"border-collapse:collapse;{style}"
        if style:
            attrs["style"] = style
        if tag.name == "a" and tag.get("href"):
            url = urljoin(base_url, tag["href"])
            if url.startswith(("http://", "https://")):
                attrs["href"] = url
        for a in ("colspan", "rowspan"):
            if tag.get(a):
                attrs[a] = tag[a]
        tag.attrs = attrs


def parse_article(article_html, base_url):
    """Retourne l'article nettoyé, titre (première ligne) retiré."""
    soup = BeautifulSoup(article_html, "html.parser")
    root = soup.find("article") or soup
    _clean(root, base_url)
    first = next((s for s in root.find_all(string=True) if s.strip()), None)
    if first is not None:
        parent = first.parent
        first.extract()
        while parent is not root and not parent.get_text(strip=True):
            parent, empty = parent.parent, parent
            empty.decompose()
    convert_math(soup)
    return root


def split_homework(root, marker):
    """Sépare les blocs en (programme, à faire), sans toucher à leur structure."""
    while True:
        kids = [c for c in root.contents if isinstance(c, Tag) or c.strip()]
        if len(kids) == 1 and isinstance(kids[0], Tag) and kids[0].name == "div":
            root = kids[0]
        else:
            break
    for i, kid in enumerate(kids):
        text = kid.get_text(" ", strip=True) if isinstance(kid, Tag) else kid.strip()
        if marker.match(text):
            return kids[:i], kids[i:]
    return kids, []


def to_html(nodes):
    return "".join(str(n) for n in nodes).strip()


def to_text(nodes):
    text = to_html(nodes)
    text = re.sub(r"<li[^>]*>", "\n- ", text)
    text = re.sub(r"<(br|/p|/h\d|/div|/tr|/li|/ul|/ol)[^>]*>|<(p|h\d|div)[^>]*>", "\n", text)
    plain = BeautifulSoup(text, "html.parser").get_text()
    return [l.strip() for l in plain.split("\n") if l.strip()]


def to_calendar(nodes):
    """HTML réduit accepté par la description Google Agenda."""
    s = to_html(nodes)
    s = re.sub(r"<h\d[^>]*>(.*?)</h\d>", r"<b>\1</b><br>", s, flags=re.S)
    s = re.sub(r"</(p|div|tr)>", "<br>", s)
    s = re.sub(r"<(?!/?(?:b|strong|i|em|u|br|ul|ol|li|a)\b)[^>]*>", "", s)
    s = re.sub(r"<(ul|ol|li|b|strong|i|em|u) [^>]*>", r"<\1>", s)
    s = re.sub(r"\s*\n\s*", " ", s)
    s = re.sub(r"(?:<br\s*/?>\s*)+(?=<ul>|<ol>|$)", "", s)
    return s.strip()

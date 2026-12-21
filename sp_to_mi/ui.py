"""
Design system for the SP to MI UI: themes, CSS and small HTML components.

Light / dark follows Streamlit's theme (Settings menu, or .streamlit/config.toml).
The accent is chosen in the sidebar. Everything is local: no web fonts or external assets.
"""
import html

import streamlit as st

ACCENTS = {   # name: (accent, accent-2 for gradients)
    "Indigo": ("#6366F1", "#8B5CF6"),
    "Teal": ("#0D9488", "#0EA5E9"),
    "Copper": ("#C2410C", "#E0883F"),
    "Graphite": ("#475569", "#64748B"),
}

SURFACES = {
    "dark": dict(bg="#0B1020", surface="#111A2E", surface2="#172238", border="#243252", text="#E6EAF2",
                 muted="#8C98B5", shadow="0 1px 2px rgba(0,0,0,.4), 0 8px 24px rgba(0,0,0,.25)",
                 ok_bg="rgba(34,197,94,.14)", bad_bg="rgba(239,68,68,.14)", warn_bg="rgba(245,158,11,.14)",
                 info_bg="rgba(99,102,241,.14)", none_bg="rgba(148,163,184,.12)"),
    "light": dict(bg="#F5F6FA", surface="#FFFFFF", surface2="#F1F3F9", border="#E3E7F0", text="#0F172A",
                  muted="#5B6478", shadow="0 1px 2px rgba(15,23,42,.06), 0 8px 24px rgba(15,23,42,.06)",
                  ok_bg="#E8F7EE", bad_bg="#FDECEC", warn_bg="#FEF5E6", info_bg="#EEF0FE", none_bg="#F1F3F7"),
}
TONES = {"ok": "#22C55E", "bad": "#EF4444", "warn": "#F59E0B", "info": "#6366F1", "none": "#94A3B8"}

ICONS = {   # small inline SVGs (stroke icons), no external assets
    "shield": '<path d="M12 3l7 3v6c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6l7-3z"/><path d="M9 12l2 2 4-4"/>',
    "box": '<path d="M3 7l9-4 9 4-9 4-9-4z"/><path d="M3 7v10l9 4 9-4V7"/><path d="M12 11v10"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21c1.5-4 4.5-6 8-6s6.5 2 8 6"/>',
    "mail": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 7l9 6 9-6"/>',
    "archive": '<rect x="3" y="4" width="18" height="4" rx="1"/><path d="M5 8v11h14V8"/><path d="M10 12h4"/>',
    "check": '<circle cx="12" cy="12" r="9"/><path d="M8 12l3 3 5-6"/>',
    "alert": '<path d="M12 3l9 16H3l9-16z"/><path d="M12 10v4"/><path d="M12 17h.01"/>',
    "x": '<circle cx="12" cy="12" r="9"/><path d="M9 9l6 6M15 9l-6 6"/>',
    "branch": '<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="8" r="2"/><path d="M6 7v10"/><path d="M18 10c0 4-6 3-12 7"/>',
    "key": '<circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M16 7l3 3"/>',
    "spark": '<path d="M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5L18 18M6 18l2.5-2.5M15.5 8.5L18 6"/>',
}


def icon(name, size=18):
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
            f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">{ICONS[name]}</svg>')


def mode():
    try:
        return "dark" if st.context.theme.type == "dark" else "light"
    except Exception:  # noqa: BLE001
        return "dark"


def apply(accent_name="Indigo"):
    a1, a2 = ACCENTS.get(accent_name, ACCENTS["Indigo"])
    s = SURFACES[mode()]
    st.markdown(f"""<style>
:root {{
  --bg:{s['bg']}; --surface:{s['surface']}; --surface2:{s['surface2']}; --border:{s['border']};
  --text:{s['text']}; --muted:{s['muted']}; --accent:{a1}; --accent2:{a2}; --shadow:{s['shadow']};
  --ok:{TONES['ok']}; --bad:{TONES['bad']}; --warn:{TONES['warn']}; --info:{a1}; --none:{TONES['none']};
  --ok-bg:{s['ok_bg']}; --bad-bg:{s['bad_bg']}; --warn-bg:{s['warn_bg']}; --info-bg:{s['info_bg']}; --none-bg:{s['none_bg']};
}}
html, body, .stApp, [class*="css"] {{ font-family: "Inter","Segoe UI",system-ui,-apple-system,sans-serif; }}
.stApp {{ background: var(--bg); color: var(--text); }}
[data-testid="stHeader"] {{ background: transparent; }}
[data-testid="stToolbar"] {{ right: 1rem; }}
footer, [data-testid="stDecoration"] {{ display:none; }}
.block-container {{ padding-top: 1.2rem; padding-bottom: 4rem; max-width: 1360px; }}
section[data-testid="stSidebar"] {{ background: var(--surface); border-right: 1px solid var(--border); }}
section[data-testid="stSidebar"] .block-container {{ padding-top: 1rem; }}
h1, h2, h3, h4 {{ color: var(--text); letter-spacing: -0.01em; }}
p, label, .stMarkdown {{ color: var(--text); }}
[data-testid="stCaptionContainer"], .stCaption {{ color: var(--muted) !important; }}

/* inputs */
.stTextInput input, .stTextArea textarea, [data-baseweb="select"] > div {{
  border-radius: 10px !important; border-color: var(--border) !important; background: var(--surface2) !important; }}
.stTextInput input:focus {{ box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 25%, transparent) !important; }}
[data-baseweb="tag"] {{ background: color-mix(in srgb, var(--accent) 18%, transparent) !important; color: var(--text) !important;
  border-radius: 999px !important; }}

/* buttons */
.stButton > button, .stDownloadButton > button {{ border-radius: 10px; font-weight: 600; padding: .5rem 1rem;
  border: 1px solid var(--border); background: var(--surface); color: var(--text); transition: all .15s ease; }}
.stButton > button:hover, .stDownloadButton > button:hover {{ border-color: var(--accent); color: var(--accent); }}
.stButton > button[kind="primary"] {{ background: linear-gradient(135deg, var(--accent), var(--accent2)); color: #fff;
  border: 0; box-shadow: 0 6px 18px color-mix(in srgb, var(--accent) 35%, transparent); }}
.stButton > button[kind="primary"]:hover {{ color:#fff; filter: brightness(1.07); transform: translateY(-1px); }}
.stButton > button:disabled {{ background: var(--surface2) !important; color: var(--muted) !important;
  box-shadow: none !important; border: 1px dashed var(--border) !important; transform:none; }}

/* step navigation (tabs) */
.stTabs [role="tablist"] {{ gap: 6px; background: var(--surface); border: 1px solid var(--border);
  padding: 6px; border-radius: 14px; box-shadow: var(--shadow); width: fit-content; max-width: 100%; }}
.stTabs [role="tab"] {{ height: 40px; border-radius: 10px; padding: 0 18px; display:flex; align-items:center;
  color: var(--muted); cursor: pointer; transition: all .15s ease; }}
.stTabs [role="tab"] p {{ font-weight: 650; font-size: .9rem; margin: 0; white-space: pre; color: inherit; }}
.stTabs [role="tab"]:hover {{ color: var(--text); background: var(--surface2); }}
.stTabs [role="tab"][aria-selected="true"] {{ background: linear-gradient(135deg, var(--accent), var(--accent2)); color: #fff; }}
.stTabs .react-aria-SelectionIndicator, .stTabs [data-baseweb="tab-highlight"], .stTabs [data-baseweb="tab-border"] {{ display: none !important; }}
.stTabs [role="tabpanel"] {{ padding-top: 1.2rem; }}
/* data grids & expanders */
[data-testid="stDataFrame"], [data-testid="stDataEditor"] {{ border: 1px solid var(--border); border-radius: 12px; overflow: hidden; }}
[data-testid="stExpander"] {{ border: 1px solid var(--border); border-radius: 12px; background: var(--surface); }}
[data-testid="stAlert"] {{ border-radius: 12px; }}

/* components */
.sp-hero {{ display:flex; align-items:center; justify-content:space-between; gap:24px; padding:22px 26px; border-radius:18px;
  background: radial-gradient(1200px 300px at 0% 0%, color-mix(in srgb, var(--accent) 22%, transparent), transparent 60%),
              radial-gradient(800px 260px at 100% 0%, color-mix(in srgb, var(--accent2) 18%, transparent), transparent 60%),
              var(--surface);
  border:1px solid var(--border); box-shadow: var(--shadow); margin-bottom: 18px; }}
.sp-brand {{ display:flex; align-items:center; gap:14px; }}
.sp-logo {{ width:46px; height:46px; border-radius:12px; display:grid; place-items:center; color:#fff;
  background: linear-gradient(135deg, var(--accent), var(--accent2)); box-shadow: 0 8px 20px color-mix(in srgb, var(--accent) 40%, transparent); }}
.sp-title {{ font-size: 1.45rem; font-weight: 750; line-height:1.1; color: var(--text); }}
.sp-sub {{ color: var(--muted); font-size: .9rem; margin-top: 3px; }}
.sp-chips {{ display:flex; flex-wrap:wrap; gap:8px; justify-content:flex-end; }}
.sp-chip {{ display:inline-flex; align-items:center; gap:6px; padding:6px 10px; border-radius:999px; font-size:.78rem;
  font-weight:600; background: var(--surface2); border:1px solid var(--border); color: var(--text); white-space:nowrap; }}
.sp-dot {{ width:7px; height:7px; border-radius:50%; background: var(--none); }}
.sp-dot.ok {{ background: var(--ok); box-shadow: 0 0 0 3px var(--ok-bg); }}
.sp-dot.warn {{ background: var(--warn); box-shadow: 0 0 0 3px var(--warn-bg); }}
.sp-dot.bad {{ background: var(--bad); box-shadow: 0 0 0 3px var(--bad-bg); }}

.sp-section {{ margin: 6px 0 14px; }}
.sp-section h3 {{ margin:0; font-size:1.12rem; font-weight:700; }}
.sp-section p {{ margin:4px 0 0; color: var(--muted); font-size:.9rem; }}
.sp-eyebrow {{ text-transform:uppercase; letter-spacing:.08em; font-size:.7rem; font-weight:700; color: var(--accent); }}

.sp-kpis {{ display:grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap:14px; margin: 6px 0 18px; }}
.sp-kpi {{ position:relative; padding:16px 18px; border-radius:14px; background: var(--surface); border:1px solid var(--border);
  box-shadow: var(--shadow); overflow:hidden; }}
.sp-kpi::after {{ content:""; position:absolute; inset:0 0 auto 0; height:3px; background: var(--tone, var(--accent)); }}
.sp-kpi .lbl {{ display:flex; align-items:center; gap:8px; color: var(--muted); font-size:.8rem; font-weight:600; }}
.sp-kpi .lbl svg {{ color: var(--tone, var(--accent)); }}
.sp-kpi .val {{ font-size:1.9rem; font-weight:750; margin-top:6px; font-variant-numeric: tabular-nums; color: var(--text); }}
.sp-kpi .hint {{ color: var(--muted); font-size:.75rem; margin-top:2px; }}

.sp-callout {{ display:flex; gap:12px; align-items:flex-start; padding:14px 16px; border-radius:12px; margin: 4px 0 16px;
  border:1px solid var(--border); background: var(--surface); }}
.sp-callout .ic {{ color: var(--tone); margin-top:1px; }}
.sp-callout b {{ display:block; margin-bottom:2px; }}
.sp-callout span {{ color: var(--muted); font-size:.9rem; }}

.sp-badge {{ display:inline-flex; align-items:center; gap:6px; padding:3px 10px; border-radius:999px; font-size:.75rem;
  font-weight:650; white-space:nowrap; }}
.sp-badge.ok {{ background: var(--ok-bg); color: var(--ok); }}
.sp-badge.bad {{ background: var(--bad-bg); color: var(--bad); }}
.sp-badge.warn {{ background: var(--warn-bg); color: var(--warn); }}
.sp-badge.info {{ background: var(--info-bg); color: var(--accent); }}
.sp-badge.none {{ background: var(--none-bg); color: var(--muted); }}

.sp-table-wrap {{ border:1px solid var(--border); border-radius:14px; overflow:auto; background: var(--surface);
  box-shadow: var(--shadow); max-height: 620px; }}
table.sp-table {{ width:100%; border-collapse:separate; border-spacing:0; font-size:.86rem; margin:0 !important; }}
.stMarkdown table.sp-table th, .stMarkdown table.sp-table td {{ border-left:0; border-right:0; border-top:0; }}
table.sp-table td, table.sp-table th {{ line-height:1.4 !important; }}
table.sp-table td.nw {{ white-space:nowrap; }}
table.sp-table th {{ position:sticky; top:0; z-index:1; background: var(--surface2); color: var(--muted); text-align:left;
  font-weight:650; font-size:.74rem; text-transform:uppercase; letter-spacing:.05em; padding:10px 14px; border-bottom:1px solid var(--border); }}
table.sp-table td {{ padding:11px 14px; border-bottom:1px solid var(--border); color: var(--text); vertical-align:middle; }}
table.sp-table tr:last-child td {{ border-bottom:0; }}
table.sp-table tr:hover td {{ background: color-mix(in srgb, var(--accent) 6%, transparent); }}
table.sp-table td.muted {{ color: var(--muted); }}
table.sp-table .group td {{ background: var(--surface2); font-weight:700; font-size:.78rem; color: var(--muted);
  text-transform:uppercase; letter-spacing:.06em; padding:8px 14px; }}

.sp-progress {{ display:flex; align-items:center; gap:0; margin: -6px 0 16px; padding: 0 6px; }}
.sp-step {{ display:flex; align-items:center; gap:8px; color: var(--muted); font-size:.8rem; font-weight:600; white-space:nowrap; }}
.sp-step .n {{ width:22px; height:22px; border-radius:50%; display:grid; place-items:center; font-size:.72rem;
  border:1.5px solid var(--border); background: var(--surface); }}
.sp-step.done {{ color: var(--text); }}
.sp-step.done .n {{ background: linear-gradient(135deg, var(--accent), var(--accent2)); border-color: transparent; color:#fff; }}
.sp-line {{ flex:1; height:2px; margin: 0 10px; background: var(--border); border-radius:2px; min-width:24px; }}
.sp-line.done {{ background: linear-gradient(90deg, var(--accent), var(--accent2)); }}
.sp-side-h {{ font-size:.72rem; font-weight:700; letter-spacing:.08em; text-transform:uppercase; color: var(--muted); margin: 14px 0 4px; }}
.sp-empty {{ text-align:center; padding:42px 20px; border:1px dashed var(--border); border-radius:16px; color: var(--muted);
  background: var(--surface); }}
.sp-empty svg {{ color: var(--accent); margin-bottom:8px; }}
.sp-empty b {{ display:block; color: var(--text); font-size:1rem; margin-bottom:4px; }}
</style>""", unsafe_allow_html=True)


def e(x):
    return html.escape(str(x))


def hero(title, subtitle, chips):
    """chips: list of (label, tone) tone in ok/warn/bad/none."""
    c = "".join(f'<span class="sp-chip"><span class="sp-dot {t}"></span>{e(lbl)}</span>' for lbl, t in chips)
    st.markdown(f"""<div class="sp-hero"><div class="sp-brand"><div class="sp-logo">{icon('shield', 24)}</div>
<div><div class="sp-title">{e(title)}</div><div class="sp-sub">{e(subtitle)}</div></div></div>
<div class="sp-chips">{c}</div></div>""", unsafe_allow_html=True)


def progress(steps):
    """steps: list of (name, done). A compact progress track under the header."""
    parts = []
    for i, (name, done) in enumerate(steps):
        if i:
            parts.append(f'<div class="sp-line {"done" if done and steps[i - 1][1] else ""}"></div>')
        parts.append(f'<div class="sp-step {"done" if done else ""}"><span class="n">{"✓" if done else i + 1}</span>{e(name)}</div>')
    st.markdown(f'<div class="sp-progress">{"".join(parts)}</div>', unsafe_allow_html=True)


def section(title, text="", eyebrow=""):
    st.markdown(f'<div class="sp-section">{f"<div class=sp-eyebrow>{e(eyebrow)}</div>" if eyebrow else ""}'
                f'<h3>{e(title)}</h3>{f"<p>{e(text)}</p>" if text else ""}</div>', unsafe_allow_html=True)


def kpis(items):
    """items: list of (label, value, icon, tone, hint)."""
    cards = "".join(
        f'<div class="sp-kpi" style="--tone: var(--{tone})"><div class="lbl">{icon(ic, 16)}{e(lbl)}</div>'
        f'<div class="val">{e(val)}</div>{f"<div class=hint>{e(h)}</div>" if h else ""}</div>'
        for lbl, val, ic, tone, h in items)
    st.markdown(f'<div class="sp-kpis">{cards}</div>', unsafe_allow_html=True)


def callout(tone, title, text=""):
    ic = {"ok": "check", "bad": "x", "warn": "alert", "info": "spark"}[tone]
    st.markdown(f'<div class="sp-callout" style="--tone: var(--{tone}); border-color: color-mix(in srgb, var(--{tone}) 40%, var(--border))">'
                f'<div class="ic">{icon(ic, 20)}</div><div><b>{e(title)}</b><span>{e(text)}</span></div></div>',
                unsafe_allow_html=True)


def badge(text, tone):
    return f'<span class="sp-badge {tone}">{e(text)}</span>'


def table(rows, columns, badges=None, muted=(), group_by=None, nowrap=()):
    """rows: list of dicts. columns: list of (key, header). badges: {key: fn(value)->(text, tone)}."""
    badges = badges or {}
    head = "".join(f"<th>{e(h)}</th>" for _, h in columns)
    body, last = [], object()
    for r in rows:
        if group_by and r.get(group_by) != last:
            last = r.get(group_by)
            body.append(f'<tr class="group"><td colspan="{len(columns)}">{e(last)}</td></tr>')
        cells = []
        for k, _ in columns:
            v = r.get(k, "")
            if k in badges:
                t, tone = badges[k](v)
                cells.append(f'<td class="nw">{badge(t, tone)}</td>')
            else:
                cls = " ".join(c for c, on in (("muted", k in muted), ("nw", k in nowrap)) if on)
                cells.append(f'<td class="{cls}">{e(v)}</td>')
        body.append("<tr>" + "".join(cells) + "</tr>")
    st.markdown(f'<div class="sp-table-wrap"><table class="sp-table"><thead><tr>{head}</tr></thead>'
                f'<tbody>{"".join(body)}</tbody></table></div>', unsafe_allow_html=True)


def empty(title, text, ic="box"):
    st.markdown(f'<div class="sp-empty">{icon(ic, 28)}<b>{e(title)}</b>{e(text)}</div>', unsafe_allow_html=True)


def side_heading(text):
    st.sidebar.markdown(f'<div class="sp-side-h">{e(text)}</div>', unsafe_allow_html=True)

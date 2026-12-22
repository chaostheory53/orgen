"""The review board: one static HTML page per project (board.html), plans → steps → takes, with each
take's images or clip, cost, model, seed, QA, picks and comments. Opened from a file it is read-only;
`orgen board --serve` serves it with a token so picks and comments can be saved."""
from __future__ import annotations

import hashlib
import os
import secrets
from html import escape
from pathlib import Path
from urllib.parse import quote

from ..model import safe_id
from ..picks import Picks
from ..plan import Plan
from ..project import Project
from ..render import step_label
from ..provenance import Generation
from ..pricing.quote import usd

CSS = """
img.strip{height:12px;width:auto;display:block;margin:4px 0}
body{font:14px/1.45 system-ui,sans-serif;margin:0;background:#f6f5f2;color:#1d1d1b}
header{padding:16px 24px;background:#1d1d1b;color:#f6f5f2}header h1{margin:0;font-size:18px}
.note{padding:8px 24px;background:#fff6d6;border-bottom:1px solid #e9dca8}
section.plan{margin:16px 24px;padding:12px 16px;background:#fff;border:1px solid #ddd;border-radius:6px}
h2{font-size:15px;margin:0 0 4px}h3{font-size:14px;margin:14px 0 4px}.meta{color:#666;font-size:12px}
.prompt{white-space:pre-wrap;color:#333;margin:4px 0 8px}
.takes{display:flex;flex-wrap:wrap;gap:12px}.take{width:300px;border:1px solid #e3e3e3;border-radius:4px;padding:8px}
.take img,.take video{width:100%;height:auto;display:block;margin:4px 0;background:#eee}
.picked{outline:3px solid #d99a00}.star{color:#d99a00}.c{font-size:12px;color:#444;margin:2px 0}
button{font:inherit;font-size:12px;margin:2px 4px 2px 0}textarea{width:100%;font:inherit;font-size:12px}
"""

def project_stamp(project: Project) -> str:
    """A stamp that changes when plans, generations, picks or comments change: names, sizes and mtimes only
    (stat calls, never a read), so polling it stays cheap on a big project."""
    h = hashlib.sha256()
    files = [project.dir / "picks.json", project.dir / "comments.json", *sorted(project.plans_dir.glob("*.json")),
             *sorted(project.gens_dir.glob("*/gen.json"))]
    for f in files:
        try:
            st = f.stat()
        except OSError:
            continue
        h.update(f"{f.relative_to(project.dir)}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return h.hexdigest()[:32]


SCRIPT = """
const T=document.querySelector('meta[name="orgen-token"]').content;
const V=document.querySelector('meta[name="orgen-stamp"]').content;
setInterval(async()=>{if([...document.querySelectorAll('textarea')].some(t=>t.value||t===document.activeElement))return;
if([...document.querySelectorAll('video')].some(v=>!v.paused&&!v.ended))return;
try{const r=await fetch('/version',{cache:'no-store'});if(r.ok&&(await r.text())!==V)location.reload()}catch(e){}},3000);
async function post(path,body){const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json',
'X-Orgen-Token':T},body:JSON.stringify(body)});if(!r.ok){alert((await r.json()).error||r.status)}else{location.reload()}}
document.addEventListener('click',e=>{const b=e.target.closest('button[data-gen]');if(!b)return;
if(b.dataset.act==='comment'){const t=b.previousElementSibling.value;post('/api/comment',{gen_id:b.dataset.gen,text:t})}
else{post('/api/pick',{gen_id:b.dataset.gen,output:b.dataset.out||null,picked:b.dataset.act==='pick'})}});
"""


def _e(v) -> str:
    return escape("" if v is None else str(v), quote=True)


def _src(rel: str) -> str:
    return _e(quote(rel, safe="/"))


def _usd(v: float | None) -> str:
    return "?" if v is None else f"{usd(v)}"


def _gen(project: Project, gen_id: str | None) -> Generation | None:
    if not gen_id:
        return None
    try:
        f = project.gens_dir / safe_id(gen_id) / "gen.json"
    except ValueError:
        return None
    try:
        return Generation.model_validate_json(f.read_text()) if f.exists() else None
    except ValueError:
        return None


def _media(g: Generation, picked: list[str], served: bool) -> list[str]:
    out = []
    for k, rel in g.outputs.items():
        if k.startswith("image_"):
            cls = ' class="picked"' if k in picked else ""
            out.append(f'<a href="{_src(rel)}"><img loading="lazy"{cls} src="{_src(rel)}" alt="{_e(k)}"></a>')
            if served:
                act = "unpick" if k in picked else "pick"
                out.append(f'<button data-gen="{_e(g.id)}" data-out="{_e(k)}" data-act="{act}">{act} {_e(k)}</button>')
    if "clip" in g.outputs:
        poster = f' poster="{_src(g.outputs["sheet"])}"' if "sheet" in g.outputs else ""
        out.append(f'<video controls preload="none"{poster} src="{_src(g.outputs["clip"])}"></video>')
        if "sheet" in g.outputs:
            out.append(f'<a href="{_src(g.outputs["sheet"])}">contact sheet</a>')
    return out


def _qa(g: Generation, crit: dict) -> list[str]:
    from ..qa import continuity_text, critique_text, drift_text
    out = []
    for d in (drift_text(g.qa), continuity_text(g.qa)):
        if d:
            out.append(f'<div class="meta">{_e(d)}</div>')
    if "drift" in g.outputs:
        out.append(f'<img class="strip" src="{_src(g.outputs["drift"])}" alt="drift by moment">')
    c = crit.get(g.id)
    if c:
        out.append(f'<div class="meta">{_e(critique_text(c))}: {_e(c["notes"])}</div>')
    return out


def _take(project: Project, step, take, picks: dict, comments: dict, served: bool, crit: dict | None = None) -> str:
    g = _gen(project, take.gen_id)
    head = f'<div class="meta">take {take.n} · {_e(take.status)} · seed {_e(take.seed)}</div>'
    if g is None:
        return f'<div class="take">{head}</div>'
    picked = picks.get(g.id, {}).get("outputs", [])
    lines = [f'<div class="take"><b>take {take.n}</b> {"<span class=star>★ picked</span>" if picked else ""}',
             f'<div class="meta">{_e(g.status)} · {_e(g.model)}{" @ " + _e(g.provider) if g.provider else ""} · '
             f'seed {_e(g.seed)} · {_usd(g.cost_actual)} (est {_usd(g.cost_estimate)})</div>',
             f'<div class="meta">gen {_e(g.id)}</div>', *_media(g, picked, served)]
    lines += _qa(g, crit or {})
    lines += [f'<div class="c">“{_e(c.get("text"))}” <span class="meta">({_e(c.get("by"))})</span></div>'
              for c in comments.get(g.id, [])]
    if served:
        act = "unpick" if picked else "pick"
        lines.append(f'<button data-gen="{_e(g.id)}" data-act="{act}">{act} take</button>')
        lines.append(f'<textarea rows="2" maxlength="2000"></textarea><button data-gen="{_e(g.id)}" '
                     f'data-act="comment">comment</button>')
    lines.append("</div>")
    return "\n".join(lines)


def _plan(project: Project, plan: Plan, picks: dict, comments: dict, served: bool) -> str:
    out = [f'<section class="plan"><h2>plan {_e(plan.id)}</h2>',
           f'<div class="meta">{_e(plan.status)} · max {_usd(plan.max_usd)} · {_e(plan.created.isoformat())}</div>']
    from ..qa import critiques_by_parent
    from ..runner import pick_state
    gens = [g for s in plan.steps for t in s.takes if t.gen_id and (g := _gen(project, t.gen_id)) is not None]
    crit = critiques_by_parent(gens)
    for s in plan.steps:
        req = s.request
        if s.kind == "local":
            text = (f"provided ({sum(len(v) for v in req.inputs.values())} files, {req.origin})" if req.op == "provided"
                    else f"{req.op}: " + ("done" if s.bound.get("exported") else "not yet"))
            out.append(f"<h3>{_e(s.id)} · {_e(text)}</h3>")
            continue
        where = f" @ {s.endpoint.provider_name}" if s.endpoint is not None else ""
        state = pick_state(project, plan, s)
        state = {"✋ waiting: pick one image": "✋ waiting for a pick (one image)",
                 "✋ waiting: pick one take": "✋ waiting for a pick (one take)"}.get(state, state)
        out += [f"<h3>{_e(step_label(s))} · {_e(s.kind)} · {_e(req.model)}{_e(where)}</h3>",
                *([f'<div class="meta">{_e(state)}</div>'] if state else []),
                f'<div class="prompt">{_e(getattr(req, "prompt", ""))}</div>', '<div class="takes">']
        out += [_take(project, s, t, picks, comments, served, crit) for t in s.takes]
        out.append("</div>")
    out.append("</section>")
    return "\n".join(out)


def render_board(project: Project, *, token: str | None = None) -> str:
    served = token is not None
    stamp = project_stamp(project) if served else ""  # before any read: a change mid-render leaves it stale
    pk = Picks(project)
    picks, comments = pk.picks(), pk.comments()
    plans = sorted(project.plans(), key=lambda p: p.created, reverse=True)
    head = [f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{_e(project.config.name)} · orgen board</title>',
            f"<style>{CSS}</style>"]
    if served:
        head.append(f'<meta name="orgen-token" content="{_e(token)}">')
        head.append(f'<meta name="orgen-stamp" content="{stamp}">')
    body = [f"</head><body><header><h1>{_e(project.config.name)} · orgen board</h1></header>"]
    if not served:
        body.append('<div class="note">read-only: run <code>orgen board --serve</code> to pick and comment</div>')
    if not plans:
        body.append('<section class="plan">no plans yet</section>')
    body += [_plan(project, p, picks, comments, served) for p in plans]
    if served:
        body.append(f"<script>{SCRIPT}</script>")
    body.append("</body></html>")
    return "\n".join(head + body)


def write_board(project: Project) -> Path:
    path = project.dir / "board.html"
    tmp = path.with_name(f".board.{secrets.token_hex(4)}.tmp")
    tmp.write_text(render_board(project))
    os.replace(tmp, path)
    return path

"""Export a plan's picks (or every take) with a manifest: the files a person hands on, and where each came
from. Files are copied, never moved; an existing file is never overwritten."""
from __future__ import annotations

import csv
import json
import os
import secrets
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .media import probe, sha256_file
from .picks import Picks
from .plan import OUT, PICK, Plan, Step, is_placeholder, ph_target
from .project import Project
from .provenance import Generation, _secrets, media_keys
from .redact import redact_text, scrub

EXPORT_KINDS = ("image", "video", "speech", "music", "transcribe")
MATRIX_MAX = 500
COLUMNS = ("file", "group", "step", "take", "gen_id", "model", "provider", "seed", "cost", "cost_kind", "sha256",
           "source", "prompt", "qa", "picked")


@dataclass
class ExportResult:
    dir: Path
    files: list[Path] = field(default_factory=list)
    sequence: list[dict] = field(default_factory=list)
    matrix: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    assembled: list[dict] = field(default_factory=list)
    manifest: Path | None = None
    csv: Path | None = None


@dataclass
class _Item:
    src: Path
    name: str
    row: dict


def qa_summary(qa: dict) -> str:
    """A short line from gen.qa: numbers, raised flags and short words (paths left out)."""
    parts = []
    for k, v in (qa or {}).items():
        if isinstance(v, bool):
            if v:
                parts.append(k.replace("_", " "))
        elif isinstance(v, (int, float)):
            parts.append(f"{k} {v:.2f}")
        elif isinstance(v, str) and len(v) <= 40 and "/" not in v:
            parts.append(f"{k}: {v}")
    return "; ".join(parts)


class _Exporter:
    def __init__(self, project: Project, plan: Plan, swap: bool = True):
        self.project, self.plan = project, plan
        self.picks = Picks(project).picks()
        self.secrets = _secrets(project)
        self.steps = {s.id: s for s in plan.steps}
        self.counts: dict[str, int] = {}
        self.notes: list[str] = []
        self.redos = sorted((p for p in project.plans() if p.redo_of == plan.id), key=lambda p: p.created)
        self.redone = self._redone() if swap else {}

    def _redone(self) -> dict[str, tuple[Plan, Step]]:
        """Steps redone by later plans (`orgen redo`), the newest redo winning. A redo stands in as a whole, and
        only once every step in it has a usable take: a pick where it is picked from, a finished take where it
        is not. (A redone scene with its old clip, or a new script over the old voice, would not match.)"""
        out: dict[str, tuple[Plan, Step]] = {}
        for rp in self.redos:
            usable = True
            for st in rp.steps:
                if st.kind in ("local", "critique") or st.id not in self.steps:
                    continue
                done = [g for g in self.gens(st) if g.status == "completed" and g.plan_id == rp.id]
                if not ([g for g in done if self.picks.get(g.id)] if st.pick else done):
                    usable = False
            if not usable:
                self.notes.append(f"the redo {rp.id} is not used yet: not every step in it has its take")
                continue
            for st in rp.steps:
                if st.kind not in ("local", "critique") and st.id in self.steps:
                    out[st.id] = (rp, st)
        for sid, (rp, _) in out.items():
            self.notes.append(f"{sid}: from the redo {rp.id}")
        return out

    def source(self, sid: str) -> Step:
        """The step whose takes stand for `sid` in this export: its redo when there is one."""
        return self.redone[sid][1] if sid in self.redone else self.steps[sid]

    def gens(self, step: Step) -> list[Generation]:
        out = []
        for t in step.takes:
            if t.gen_id is None:
                continue
            f = self.project.gens_dir / t.gen_id / "gen.json"
            if f.exists():
                out.append(Generation.model_validate_json(f.read_text()))
        return out

    def name(self, label: str, src: Path) -> str:
        self.counts[label] = self.counts.get(label, 0) + 1
        return f"{label}-{self.counts[label]}{src.suffix.lower()}"

    def prompt(self, g: Generation, step: Step) -> str:
        text = g.request.get("prompt") or getattr(step.request, "prompt", "") or ""
        return scrub(redact_text(str(text)), self.secrets)

    def outputs(self, step: Step, only_picked: bool, group: str = "") -> list[_Item]:
        items = []
        if step.id in self.redone and self.steps.get(step.id) is step:
            step = self.source(step.id)
            if step.pick or any(self.picks.get(g.id) for g in self.gens(step)):
                only_picked = True  # a redo with takes to choose from stands in with its pick only
        for g in self.gens(step):
            if g.status != "completed":
                continue
            chosen = set(self.picks.get(g.id, {}).get("outputs", []))
            for key in media_keys(step.kind, g):
                rel = g.outputs[key]
                if only_picked and key not in chosen:
                    continue
                src = self.project.dir / rel
                if not src.is_file():
                    continue
                cost, kind = (g.cost_actual, "actual") if g.cost_actual is not None else (g.cost_estimate, "estimate")
                items.append(_Item(src=src, name=self.name(step.id, src), row={
                    "group": group, "step": step.id, "take": g.take, "gen_id": g.id, "model": g.model,
                    "provider": g.provider, "seed": g.seed, "cost": cost, "cost_kind": kind if cost is not None else "",
                    "source": rel, "prompt": self.prompt(g, step), "qa": qa_summary(g.qa), "picked": key in chosen,
                    "_continuity": (g.qa.get("continuity") or {}).get("score") if g.qa else None,
                    "_cell": step.cell}))
        return items

    def captions(self, step: Step, voices: list[_Item]) -> list[_Item]:
        """An SRT per voice-over of a step whose words came from a script: the script's captions timed over the
        voice's real length (R8)."""
        from .audio import audio_duration, caption_segments, srt_from_segments
        from .ops.text import load_script
        script = None
        try:
            if step.text_from and step.text_from in self.steps:
                for g in self.gens(self.source(step.text_from)):
                    if self.picks.get(g.id) and "script" in g.outputs:
                        f = self.project.dir / g.outputs["script"]
                        if not f.is_file() or sha256_file(f) != g.output_sha.get("script"):
                            self.notes.append(f"{step.id}: captions skipped (the script changed since it was made, "
                                              f"so they would not match the voice)")
                            return []
                        script = load_script(f)
            elif step.script_file:
                script = load_script(self.project.root / step.script_file)
        except ValueError:
            script = None
        if script is None or not script.captions:
            return []
        out = []
        for v in voices:
            try:
                secs = audio_duration(v.src)
            except Exception:  # noqa: BLE001 - unreadable audio: no timing to give
                self.notes.append(f"{step.id}: no captions ({v.src.name} has no readable length)")
                continue
            segs = None
            heard = self.transcript_of(v.src)
            if heard is not None:
                from .audio import timed_caption_segments
                segs = timed_caption_segments(script.captions, heard, secs)
                if segs is None:
                    self.notes.append(f"{step.id}: the transcript of {v.src.name} does not match its script: "
                                      f"captions timed evenly")
            tmp = self.project.dir / "exports" / ".captions" / f"captions-{Path(v.name).stem}.srt"
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(srt_from_segments(segs or caption_segments(script.captions, secs)))
            out.append(_Item(src=tmp, name=tmp.name, row={**v.row, "group": "captions", "cost": 0.0,
                                                          "cost_kind": "free", "source": "", "picked": True}))
        return out

    def transcript_of(self, audio: Path) -> dict | None:
        """The transcript a transcribe step of this plan made of exactly this audio file (its bound source),
        read from a finished take whose file is unchanged."""
        for st in [*self.plan.steps, *(s for rp in self.redos for s in rp.steps)]:
            if st.kind != "transcribe":
                continue
            bound = [Path(f).resolve() for f in (st.bound.get("refs") or {}).get(st.request.source, [])]
            if bound != [audio.resolve()]:
                continue
            for g in self.gens(st):
                f = self.project.dir / g.outputs.get("transcript", "")
                if g.status == "completed" and f.is_file() and sha256_file(f) == g.output_sha.get("transcript"):
                    try:
                        data = json.loads(f.read_text())
                    except ValueError:
                        return None
                    return data if isinstance(data, dict) else None
        return None

    def provided(self, path: str, group: str) -> _Item:
        src = self.project.resolve(path)
        root = self.project.root
        if root not in src.parents or not src.is_file():
            raise ValueError(f"{path}: not a file in the project")
        return _Item(src=src, name=src.name, row={
            "group": group, "step": "provided", "take": None, "gen_id": None, "model": None, "provider": None,
            "seed": None, "cost": 0.0, "cost_kind": "provided", "source": str(src.relative_to(root)), "prompt": "",
            "qa": "", "picked": True})

    def write(self, items: list[_Item], sequence: list[_Item] = (), spec=None, step_id: str = "export"
              ) -> ExportResult:
        wf = (self.plan.workflow or "plans").split("@", 1)[0]
        out = self.project.dir / "exports" / wf / self.plan.id
        before: list[str] = []
        try:  # what the last export of this plan listed: files it no longer lists are named, never deleted
            before = [f["file"] for f in json.loads((out / "manifest.json").read_text()).get("files", [])]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        out.mkdir(parents=True, exist_ok=True)
        res = ExportResult(dir=out)
        rows, placed = [], {}
        for it in items:
            dest = _place(out, it.name, it.src)
            placed[id(it)] = dest
            res.files.append(dest)
            rows.append({"file": dest.name, **it.row, "sha256": sha256_file(dest)})
        rows = [{c: r.get(c) for c in COLUMNS} for r in rows]
        res.sequence = _sequence([(it, placed[id(it)]) for it in sequence if id(it) in placed])
        doc = {"plan": self.plan.id, "workflow": self.plan.workflow,
               "exported": datetime.now(timezone.utc).isoformat(), "files": rows}
        if res.sequence:
            doc["sequence"] = res.sequence
            doc["film_seconds"] = round(sum(r["out"] - r["in"] for r in res.sequence), 3)
        groups: dict[str, list[tuple[dict, str]]] = {}
        for it in items:
            if it.row.get("_cell"):
                groups.setdefault(it.row["group"], []).append((it.row["_cell"], placed[id(it)].name))
        axes: list[str] = []
        if groups:
            res.matrix, axes, cut = matrix_rows(groups)
            if cut:
                self.notes.append(f"the matrix has more than {MATRIX_MAX} combinations: not expanded here "
                                  f"(groups: {', '.join(groups)})")
            else:
                doc["matrix"] = res.matrix
        if spec is not None:
            made = self.assemble(spec, items, placed, res, out, step_id)
            for it, dest, info in made:
                res.files.append(dest)
                rows.append({c: {**it.row, "file": dest.name, "sha256": sha256_file(dest)}.get(c) for c in COLUMNS})
                res.assembled.append({"file": dest.name, **info})
            if res.assembled:
                doc["assembled"] = res.assembled
                doc["files"] = rows
        gone = [f for f in before if f not in {r["file"] for r in rows} and (out / f).exists()]
        if gone:
            self.notes.append(f"no longer part of this export (left in the folder): {', '.join(gone[:12])}"
                              + (f" and {len(gone) - 12} more" if len(gone) > 12 else ""))
        res.notes = list(self.notes)
        if res.notes:
            doc["notes"] = res.notes
        res.manifest = out / "manifest.json"
        _atomic(res.manifest, json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
        res.csv = out / "manifest.csv"
        tmp = out / f".manifest.{secrets.token_hex(4)}.tmp"
        with tmp.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS)
            w.writeheader()
            w.writerows(rows)
        os.replace(tmp, res.csv)
        if res.matrix:
            cols = axes + list(groups)
            tmp = out / f".manifest-matrix.{secrets.token_hex(4)}.tmp"
            with tmp.open("w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=cols)
                w.writeheader()
                w.writerows({c: r.get(c, "") for c in cols} for r in res.matrix)
            os.replace(tmp, out / "manifest-matrix.csv")
        return res


    def assemble(self, spec, items: list[_Item], placed: dict, res: ExportResult, out: Path, step_id: str = "export"
                 ) -> list[tuple[_Item, Path, dict]]:
        """The finished videos of an export (R: free, ffmpeg): one per clip of the video group, joined to its voice,
        music and captions through the matrix; or, with `film`, one film of the clips in order."""
        from .assemble import join_clips, render
        by: dict[str, list[tuple[_Item, Path]]] = {}
        for it in items:
            if id(it) in placed:
                by.setdefault(it.row["group"], []).append((it, placed[id(it)]))
        by_name = {d.name: (it, d) for pairs in by.values() for it, d in pairs}
        videos = [(it, d) for it, d in by.get(spec.video, []) if d.suffix.lower() in (".mp4", ".mov", ".webm")]
        voices = by.get(spec.voice, []) if spec.voice else []
        musics = by.get(spec.music, []) if spec.music else []
        caps = {it.row.get("gen_id"): d for it, d in by.get("captions", [])} if spec.burn_captions else {}
        if not videos:
            self.notes.append(f"assemble: no clip in group {spec.video!r}, so nothing was put together")
            return []
        jobs: list[tuple[list[Path], Path | None, Path | None, Path | None, dict]] = []

        def first(cell_files: str | None) -> Path | None:
            name = (cell_files or "").split(" ")[0]
            return by_name[name][1] if name in by_name else None

        def captions_for(voice: Path | None) -> Path | None:
            if not spec.burn_captions:
                return None
            if voice is not None:
                it = next((i for i, d in voices if d == voice), None)
                return caps.get(it.row.get("gen_id")) if it else None
            return next(iter(caps.values())) if len(caps) == 1 else None

        one_music = musics[0][1] if len(musics) == 1 else None
        if len(voices) > 1 and (spec.film or not res.matrix):
            self.notes.append(f"assemble: {len(voices)} voices in {spec.voice!r}; the first, {voices[0][1].name}, "
                              f"is used")
        if len(musics) > 1 and (spec.film or not res.matrix):
            self.notes.append(f"assemble: {len(musics)} music files in {spec.music!r}; the first, "
                              f"{musics[0][1].name}, is used")
        if spec.film:
            clips = [Path(out / r["file"]) for r in res.sequence] or [d for _, d in videos]
            voice = voices[0][1] if voices else None
            jobs.append((clips, voice, musics[0][1] if musics else None, captions_for(voice), {"clips": len(clips)}))
        elif res.matrix and any(spec.video in r for r in res.matrix):
            axes = [a for a in res.matrix[0] if a not in by and a != "captions"]
            seen = set()
            for r in res.matrix:
                clip = first(r.get(spec.video))
                if clip is None:
                    continue
                voice = first(r.get(spec.voice)) if spec.voice else None
                music = first(r.get(spec.music)) if spec.music and r.get(spec.music) else one_music
                srt = first(r.get("captions")) if spec.burn_captions and r.get("captions") else captions_for(voice)
                key = (clip, voice, music, srt)
                if key in seen:
                    continue
                seen.add(key)
                jobs.append(([clip], voice, music, srt, {a: r.get(a, "") for a in axes}))
        else:
            voice = voices[0][1] if voices else None
            for _, clip in videos:
                jobs.append(([clip], voice, one_music, captions_for(voice), {}))
        made = []
        work = out / ".assemble"
        work.mkdir(exist_ok=True)
        for n, (clips, voice, music, srt, cell) in enumerate(jobs, 1):
            label = "film" if spec.film else f"ad-{n}" + "".join(f"-{_slug(v)}" for v in cell.values() if v)[:48]
            tmp = work / f"{secrets.token_hex(4)}.mp4"
            try:
                src = clips[0]
                if len(clips) > 1:
                    src = join_clips(clips, work / f"{secrets.token_hex(4)}-joined.mp4")
                info = render(tmp, src, voice=voice, music=music, srt=srt, music_db=spec.music_db, duck=spec.duck)
            except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as e:
                self.notes.append(f"assemble: {label} not made ({type(e).__name__}: {e})")
                continue
            dest = _place(out, f"{label}.mp4", tmp)
            tmp.unlink(missing_ok=True)
            info = {**cell, "clips" if len(clips) > 1 else "clip": [c.name for c in clips] if len(clips) > 1
                    else clips[0].name, "voice_file": voice.name if voice else None,
                    "music_file": music.name if music else None, "captions_file": srt.name if srt else None, **info}
            row = {"group": "assembled", "step": step_id, "take": None, "gen_id": None, "model": "ffmpeg",
                   "provider": "local", "seed": None, "cost": 0.0, "cost_kind": "free", "source": "", "prompt": "",
                   "qa": "", "picked": True}
            made.append((_Item(src=dest, name=dest.name, row=row), dest, info))
        shutil.rmtree(work, ignore_errors=True)
        return made


def _slug(v: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "-", str(v).lower()).strip("-")[:14].strip("-")


def matrix_rows(groups: dict[str, list[tuple[dict, str]]], cap: int = MATRIX_MAX
                ) -> tuple[list[dict], list[str], bool]:
    """One row per combination of the groups' cells, joined on the axes they share (no shared axis: every
    pairing), each with its axis values and the file of each group. Returns (rows, axes in order, cut), with
    no rows when there would be more than `cap` (R9)."""
    axes: list[str] = []
    for entries in groups.values():
        for cell, _ in entries:
            axes += [a for a in cell if a not in axes]
    rows: list[dict] = [{}]
    for name, entries in groups.items():
        by_cell: dict[tuple, list[str]] = {}
        for cell, f in entries:
            by_cell.setdefault(tuple(cell.items()), []).append(f)
        nxt = []
        for r in rows:
            for key, files in by_cell.items():
                cell = dict(key)
                if all(r.get(a, v) == v for a, v in cell.items()):
                    nxt.append({**r, **cell, name: " ".join(files)})
                    if len(nxt) > cap:
                        return [], axes, True
        rows = nxt
    rows = [{**{a: r.get(a, "") for a in axes}, **{g: r.get(g, "") for g in groups}} for r in rows]
    return rows, axes, False


def _sequence(items: list[tuple[_Item, Path]]) -> list[dict]:
    """The picked clips of a repeat step in order, each with in/out points and where it starts in the film."""
    out, start = [], 0.0
    for k, (it, dest) in enumerate(items, 1):
        try:
            dur = round(probe(dest).dur, 3)
        except Exception:  # noqa: BLE001 - an unreadable clip still keeps its place, with no length
            dur = 0.0
        row = {"order": k, "file": dest.name, "step": it.row["step"], "gen_id": it.row["gen_id"],
               "in": 0.0, "out": dur, "start": round(start, 3)}
        if it.row.get("_continuity") is not None:
            row["continuity"] = it.row["_continuity"]
        out.append(row)
        start += dur
    return out


def _copies(srcs: list[str]) -> bool:
    """Picks of copies 1…N of one repeat step (`orgen-pick:clips-1`, `-2`, …), in that order."""
    import re
    ids = [ph_target(s)[1] if is_placeholder(s) else "" for s in srcs]
    ms = [re.match(r"^(.+)-(\d+)$", i) for i in ids]
    return len(srcs) > 1 and all(ms) and len({m.group(1) for m in ms}) == 1 \
        and [int(m.group(2)) for m in ms] == list(range(1, len(ms) + 1))


def _atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def _place(out: Path, name: str, src: Path) -> Path:
    """The file in `out`: reused when the same bytes are already there, else copied to the first free name
    (`name`, `name-2`, …). Never overwrites."""
    sha = sha256_file(src)
    stem, suffix = Path(name).stem, Path(name).suffix
    for i in range(1, 1000):
        dest = out / (name if i == 1 else f"{stem}-{i}{suffix}")
        if dest.exists():
            if dest.is_file() and sha256_file(dest) == sha:
                return dest
            continue
        try:
            with src.open("rb") as fi, dest.open("xb") as fo:  # "x": fails if someone made `dest` meanwhile
                shutil.copyfileobj(fi, fo)
        except FileExistsError:
            continue
        return dest
    raise ValueError(f"too many files named like {name} in {out}")


def export_plan(project: Project, plan: Plan, *, only_picked: bool = True) -> ExportResult:
    """Every picked output of every generated step (all completed outputs with only_picked=False)."""
    ex = _Exporter(project, plan, swap=only_picked)  # --all: every take of this plan, redos left as they are
    items = [it for s in plan.steps if s.kind in EXPORT_KINDS for it in ex.outputs(s, only_picked)]
    if not items:
        raise ValueError("nothing picked to export: pick takes first (`orgen pick GEN`), or export every take "
                         "with --all" if only_picked else "nothing to export: no take has finished")
    return ex.write(items)


def run_export_step(project: Project, plan: Plan, step: Step) -> ExportResult:
    """A workflow's export step: its groups name outputs (`orgen-out:<step>`), picks (`orgen-pick:<step>`) or
    files the person provided."""
    ex = _Exporter(project, plan)
    items: list[_Item] = []
    sequence: list[_Item] = []
    for group, srcs in step.request.inputs.items():
        seq = _copies(srcs)
        for src in srcs:
            if src.startswith((OUT, PICK)):
                sid = ph_target(src)[1]
                if sid not in ex.steps:
                    raise ValueError(f"export: no step {sid} in this plan")
                got = ex.outputs(ex.steps[sid], only_picked=src.startswith(PICK), group=group)
                if src.startswith(PICK) and not got:
                    raise ValueError(f"export: {sid} has no pick yet")
                items += got
                if ex.steps[sid].kind == "speech":
                    caps = ex.captions(ex.source(sid), got)
                    items += caps
                    if not got and (ex.source(sid).text_from or ex.source(sid).script_file):
                        ex.notes.append(f"{sid}: no captions (the voice take did not complete)")
                if seq and ex.steps[sid].kind == "video":
                    sequence += [it for it in got if it.src.suffix.lower() == ".mp4"][:1]
            else:
                items.append(ex.provided(src, group))
    return ex.write(items, sequence, spec=step.request.assemble, step_id=step.id)

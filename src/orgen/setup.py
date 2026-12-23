"""`orgen setup`: an interactive walk through providers, hosting, budget and folders.

It writes only non-secret settings (orgen.json). Keys are never asked for or shown: it names the .env lines
to add in an editor, then checks them (placeholder check, and a free read-only call where one exists).
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, TextIO

import httpx

from .config import Settings, load_settings, placeholder_value
from .hosting import HOST_CHOICES
from .hosting.base import HostError
from .hosting.holder import HolderHost
from .project import LAYOUT, Budget, Project, ProjectConfig
from .redact import scrub

HOSTS = {
    "fal": "fal storage: uploads to fal's own CDN with FAL_KEY; nothing to deploy (90 MB a file)",
    "s3": "an S3-compatible bucket (AWS S3, Backblaze B2, MinIO, R2's S3 API) through presigned URLs",
    "holder": "the orgen-holder Cloudflare Worker you deploy from holder/ (25 MB a file, auto-expiring)",
    "r2": "a Cloudflare R2 bucket with a public base, through the cf CLI",
    "url": "your own https URL: files you already serve; orgen uploads nothing (no setup)",
    "none": "no hosting: give video and audio references as https URLs (images always go inline)",
}
# (name, secret, required, hint)
ENV = {
    "openrouter": [("OPENROUTER_API_KEY", True, True, "openrouter.ai/settings/keys")],
    "fal": [("FAL_KEY", True, True, "fal.ai/dashboard/keys")],
    "holder": [("ORGEN_HOLDER_URL", False, True, "https://… of your Worker (holder/README.md)"),
               ("ORGEN_HOLDER_TOKEN", True, True, "the token you set with `wrangler secret put`")],
    "r2": [("R2_BUCKET", False, True, "bucket name"), ("R2_PUBLIC_BASE", False, True, "https://… public base")],
    "s3": [("S3_ENDPOINT", False, False, "https://… (leave out for AWS)"), ("S3_BUCKET", False, True, "bucket"),
           ("S3_REGION", False, False, "e.g. us-east-1, auto for R2"),
           ("S3_ACCESS_KEY_ID", True, True, "a key limited to this bucket"),
           ("S3_SECRET_ACCESS_KEY", True, True, "its secret"),
           ("S3_PUBLIC_BASE", False, False, "https://… if the bucket is public; else presigned GET URLs")],
    "url": [("ORGEN_PUBLIC_BASE", False, True, "https://… where the project root is served")],
}
FIELD = {"OPENROUTER_API_KEY": "openrouter_key", "FAL_KEY": "fal_key", "ORGEN_HOLDER_URL": "holder_url",
         "ORGEN_HOLDER_TOKEN": "holder_token", "R2_BUCKET": "r2_bucket", "R2_PUBLIC_BASE": "r2_public_base",
         "S3_ENDPOINT": "s3_endpoint", "S3_BUCKET": "s3_bucket", "S3_REGION": "s3_region",
         "S3_ACCESS_KEY_ID": "s3_access_key_id", "S3_SECRET_ACCESS_KEY": "s3_secret_access_key",
         "S3_PUBLIC_BASE": "s3_public_base", "ORGEN_PUBLIC_BASE": "public_base"}

MANUAL = """orgen setup needs a terminal (it asks questions). By hand instead:
  1. orgen init            make the project (orgen.json, shots/, assets/, plans/, gens/, exports/)
  2. edit orgen.json       budget.project_usd, budget.session_usd (the 24 h cap), root (where references
                           live), hosting (fal, s3, holder, r2, url or none), providers
  3. open .env in an editor (git ignores it) and add the lines you need, never pasting keys in a chat:
       OPENROUTER_API_KEY=…            OpenRouter
       FAL_KEY=…                       fal (also fal storage hosting)
       S3_ENDPOINT= S3_BUCKET= S3_REGION= S3_ACCESS_KEY_ID= S3_SECRET_ACCESS_KEY= [S3_PUBLIC_BASE=]
       ORGEN_HOLDER_URL= ORGEN_HOLDER_TOKEN=     the holder Worker
       R2_BUCKET= R2_PUBLIC_BASE=                R2 through the cf CLI
       ORGEN_PUBLIC_BASE=                        your own https URL
  4. orgen doctor          checks names, placeholders and which hosting is used"""


class Stop(Exception):
    pass


class Wizard:
    def __init__(self, stdin: TextIO, out: TextIO, client: httpx.Client,
                 settings_for: Callable[[Path], Settings] = load_settings):
        self.stdin, self.out, self.client, self.settings_for = stdin, out, client, settings_for

    def say(self, *lines: str) -> None:
        for line in lines:
            print(line, file=self.out)

    def ask(self, prompt: str, default: str = "") -> str:
        self.out.write(f"{prompt}{f' [{default}]' if default else ''}: ")
        self.out.flush()
        line = self.stdin.readline()
        if not line:
            raise Stop()
        return line.strip() or default

    def yes(self, prompt: str, default: bool) -> bool:
        while True:
            a = self.ask(f"{prompt} ({'Y/n' if default else 'y/N'})").lower()
            if not a:
                return default
            if a in ("y", "yes", "n", "no"):
                return a[0] == "y"
            self.say("  answer y or n")

    def number(self, prompt: str, default: float | None) -> float | None:
        while True:
            a = self.ask(prompt + " (blank: " + ("none" if default is None else f"{default:g}") + ")")
            if not a:
                return default
            try:
                v = float(a)
                if v >= 0:
                    return v
            except ValueError:
                pass
            self.say("  give a number of US dollars, 0 or more")

    def choose(self, prompt: str, options: dict[str, str], default: str) -> str:
        for k, v in options.items():
            self.say(f"  {k:7} {v}")
        while True:
            a = self.ask(prompt, default).lower()
            if a in options:
                return a
            self.say(f"  one of: {', '.join(options)}")

    # ---------- the walk ----------

    def run(self, d: Path) -> int:
        try:
            return self._run(d)
        except Stop:
            self.say("", "stopped: nothing more written")
            return 1

    def _run(self, d: Path) -> int:
        d = d.resolve()
        cfg_file = d / "orgen.json"
        old: ProjectConfig | None = None
        if cfg_file.exists():
            try:
                old = Project.open(d).config
            except (ValueError, TypeError) as e:
                self.say(f"✗ cannot read {cfg_file}: {str(e).splitlines()[0]}. Fix or move it, then run setup again.")
                return 1
            self.say(f"orgen.json exists in {d} (project {old.name!r}).")
            if not self.yes("Update it?", False):
                self.say("nothing changed")
                return 0
        name = self.ask("Project name", old.name if old else d.name)
        self.say("", "Providers (orgen quotes at each one's own prices):")
        had = set(old.providers) if old and old.providers else {"openrouter"}
        providers = [p for p, label in (("openrouter", "OpenRouter"), ("fal", "fal"))
                     if self.yes(f"Use {label}?", p in had)]
        self.say("", "Hosting: how local guide videos and audio reach the provider (uploaded only in an "
                 "approved run, deleted after it):")
        default_host = (old.hosting if old and old.hosting else None) or ("fal" if "fal" in providers else "none")
        hosting = self.choose("Hosting", HOSTS, default_host)
        self.say("")
        budget = old.budget if old else Budget()
        project_usd = self.number("Project budget in USD", budget.project_usd)
        session_usd = self.number("Spending cap for any 24 hours in USD", budget.session_usd)
        self.say("", "Folders: shots/, assets/, workflows/, plans/, gens/ and exports/ live in the project.")
        while True:
            root = self.ask("Where your reference files live, relative to the project", old.root if old else ".")
            if (d / root).resolve().is_relative_to(d):
                break
            self.say("  keep it inside the project folder")
        subs = [s.strip().strip("/") for s in self.ask("Subfolders of assets/ to make (comma-separated, e.g. "
                                                        "guides, products)").split(",") if s.strip()]
        subs = [s for s in subs if (d / "assets" / s).resolve().is_relative_to((d / "assets").resolve())]
        new = (old or ProjectConfig(name=name, budget=Budget())).model_copy(update={
            "name": name, "root": root, "hosting": hosting, "providers": providers,
            "budget": Budget(project_usd=project_usd, session_usd=session_usd if session_usd is not None else 3.0)})
        self.say("", f"Project {name!r} · providers {', '.join(providers) or 'none'} · hosting {hosting} · budget "
                 f"{'none' if project_usd is None else f'${project_usd:g}'} · 24 h cap ${new.budget.session_usd:g} · "
                 f"references in {root}" + (f" · assets/{', assets/'.join(subs)}" if subs else ""))
        if not self.yes(f"Write {cfg_file}?", True):
            self.say("nothing written")
            return 0
        self._write(d, new, subs)
        return self._env(d, providers, hosting)

    def _write(self, d: Path, cfg: ProjectConfig, subs: list[str]) -> None:
        if not (d / "orgen.json").exists():
            Project.init(d, cfg.name, cfg.budget.project_usd)
        (d / "orgen.json").write_text(cfg.model_dump_json(indent=1) + "\n")
        for sub in (*LAYOUT, "workflows", *(f"assets/{s}" for s in subs), cfg.root):
            (d / sub).mkdir(parents=True, exist_ok=True)
        gi = d / ".gitignore"
        lines = gi.read_text().splitlines() if gi.exists() else []
        if ".env" not in lines:
            gi.write_text("\n".join([*lines, ".env"]) + "\n")
        self.say(f"✓ wrote {d / 'orgen.json'}")

    # ---------- .env ----------

    def _needed(self, providers: list[str], hosting: str) -> list[tuple[str, bool, bool, str]]:
        groups = [*providers, hosting]
        out, seen = [], set()
        for g in groups:
            for item in ENV.get(g, []):
                if item[0] not in seen:
                    seen.add(item[0])
                    out.append(item)
        return out

    def _env(self, d: Path, providers: list[str], hosting: str) -> int:
        need = self._needed(providers, hosting)
        if not need:
            self.say("✓ nothing to add to .env")
            return 0
        self.say("", f"Open {d / '.env'} in an editor (git ignores it) and add these lines. Never paste a key "
                 "here or in a chat:")
        for name, _secret, required, hint in need:
            self.say(f"  {name}=…{'' if required else '   (optional)'}   # {hint}")
        if hosting == "r2":
            self.say("  (R2 also needs the cf CLI, signed in: `cf login`)")
        if self.ask("Press Enter once .env is saved (or type skip)").lower() == "skip":
            self.say("skipped the checks: `orgen doctor` runs them later")
            return 0
        return self._check(d, need, providers, hosting)

    def _check(self, d: Path, need, providers: list[str], hosting: str) -> int:
        s = self.settings_for(d)
        bad = 0
        for name, secret, required, _ in need:
            v = getattr(s, FIELD[name])
            raw = v.get_secret_value() if hasattr(v, "get_secret_value") else v
            if raw is None:
                if required:
                    self.say(f"✗ {name} is not set")
                    bad += 1
                continue
            if secret and placeholder_value(str(raw)):
                self.say(f"✗ {name} looks like a placeholder, not a real key: put the key itself in .env")
                bad += 1
            elif not secret and name.endswith(("_URL", "_BASE", "_ENDPOINT")) and not str(raw).startswith("https://"):
                self.say(f"✗ {name} must start with https://")
                bad += 1
            else:
                self.say(f"✓ {name} set")
        if bad:
            return 1
        secrets = s.secret_values()
        if "openrouter" in providers:
            bad += self._probe("OPENROUTER_API_KEY", "https://openrouter.ai/api/v1/key",
                               {"Authorization": f"Bearer {s.openrouter_key.get_secret_value()}"}, secrets)
        if "fal" in providers or hosting == "fal":
            bad += self._probe("FAL_KEY", "https://api.fal.ai/v1/models/pricing?endpoint_id=fal-ai/flux/dev",
                               {"Authorization": f"Key {s.fal_key.get_secret_value()}"}, secrets)
        if hosting == "holder":
            try:
                HolderHost(s.holder_url, s.holder_token.get_secret_value(), self.client).stats()
                self.say("✓ the holder answers")
            except HostError as e:
                self.say(f"✗ {scrub(str(e), secrets)}")
                bad += 1
        if hosting in ("fal", "s3", "r2", "url"):
            self.say(f"· {HOSTS[hosting].split(':')[0]}: orgen makes no test upload (it may cost money); the first "
                     "upload happens in your first approved run with a local guide video")
        return 1 if bad else 0

    def _probe(self, name: str, url: str, headers: dict[str, str], secrets: list[str]) -> int:
        """A free, read-only call with the key: does the provider accept it?"""
        try:
            r = self.client.get(url, headers=headers, timeout=30)
        except httpx.HTTPError as e:
            self.say(f"! {name} not checked: {type(e).__name__}")
            return 0
        if r.status_code == 200:
            self.say(f"✓ {name} works")
            return 0
        self.say(f"✗ {name} was refused ({r.status_code})")
        return 1


def manual_steps() -> str:
    return MANUAL + "\n  hosting choices: " + ", ".join(HOST_CHOICES)

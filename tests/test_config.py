from orgen.config import load_settings
from orgen.paths import approval_key_path, cache_dir, global_ledger_path


def test_env_lookup_order(tmp_path, monkeypatch):
    proj = tmp_path / "repo" / "proj"
    proj.mkdir(parents=True)
    (tmp_path / "repo" / ".git").mkdir()
    (tmp_path / "repo" / ".env").write_text("OPENROUTER_API_KEY=from-repo\nORGEN_HOLDER_URL=https://h.example\n")
    (proj / ".env").write_text("OPENROUTER_API_KEY=from-proj\n")
    s = load_settings(proj)
    assert s.openrouter_key.get_secret_value() == "from-proj"  # nearest wins
    assert s.holder_url == "https://h.example"  # falls through to repo root


def test_process_env_beats_files(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=file\n")
    monkeypatch.setenv("OPENROUTER_API_KEY", "env")
    assert load_settings(tmp_path).openrouter_key.get_secret_value() == "env"


def test_settings_repr_hides_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-abcdef")
    assert "sk-or-v1-abcdef" not in repr(load_settings(tmp_path))


def test_lookup_stops_at_git_root_then_home_config(tmp_path, orgen_home):
    (tmp_path / ".env").write_text("R2_BUCKET=above-git-root\n")
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    cfg = orgen_home / ".config" / "orgen"
    cfg.mkdir(parents=True)
    (cfg / ".env").write_text("R2_BUCKET=home\nexport ORGEN_HOLDER_TOKEN='quoted'\n")
    s = load_settings(repo)
    assert s.r2_bucket == "home"
    assert s.holder_token.get_secret_value() == "quoted"


def test_load_settings_does_not_mutate_environ(tmp_path):
    import os
    (tmp_path / ".env").write_text("R2_PUBLIC_BASE=https://x.example\n")
    load_settings(tmp_path)
    assert "R2_PUBLIC_BASE" not in os.environ


def test_paths_under_orgen_home(orgen_home):
    from orgen import paths
    assert paths.orgen_home() == orgen_home
    assert approval_key_path() == orgen_home / ".config/orgen/approval.key"
    assert global_ledger_path() == orgen_home / ".local/share/orgen/ledger.jsonl"
    assert cache_dir() == orgen_home / ".cache/orgen"

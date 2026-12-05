from pathlib import Path

from honcho.environ import parse_procfile

PROCFILE = Path(__file__).resolve().parents[3] / "Procfile.dev"


def test_procfile_starts_the_three_roles_and_the_web_app():
    processes = parse_procfile(PROCFILE.read_text()).processes
    assert processes == {
        **{role: f"uv run --directory server kahiye serve --role {role}" for role in ("api", "engine", "worker")},
        "web": "yarn --cwd web dev",
    }
